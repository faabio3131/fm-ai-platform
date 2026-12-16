"""Pagar.me V5 hosted checkout over Kordena canonical ledger and UoW."""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from application.finalizacao_pagamento import finalizar_pagamento_liquidado_em_transacao
from application.pagamento_divergencia import (
    eh_divergencia_valor,
    registrar_divergencia_em_transacao,
    registrar_liquidacao_tardia_em_transacao,
)
from core.dominio.dinheiro import Dinheiro
from core.pagamentos.erros import LiquidacaoTardiaPagamento
from core.pagamentos.modelos import (
    MetodoPagamento,
    StatusTransacao,
    TipoTransacao,
    TransacaoPagamento,
)
from core.pagamentos.modelos_orm import PagamentoORM
from core.pagamentos.pagarme import AdapterPagarMe, CheckoutPagarMe, ErroPagarMe
from core.pagamentos.servicos import (
    _confirmar_pagamento_validado,
    registrar_estorno,
)
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import Permissao
from infra.pagamentos.pagarme_runtime import PagarMeAdapterFactory
from infra.transacoes.uow import UnitOfWorkV1


class ErroCheckoutPagarMe(ValueError):
    pass


@dataclass(frozen=True)
class ResultadoCheckoutPagarMe:
    pagamento_id: str
    checkout_id: str
    pagamento_url: str
    status_provedor: str
    status_pagamento: str
    idempotente: bool


@dataclass(frozen=True)
class ResultadoEstornoPagarMe:
    pagamento_id: str
    charge_id: str
    valor_estornado: str
    valor_estornado_total: str
    status_pagamento: str
    idempotente: bool


def _ref(contexto: ContextoExecucao, payment_id: str) -> str:
    raw = f"pagarme\0{contexto.tenant_id}\0{contexto.unidade_id}\0{payment_id}"
    return "kd-" + hashlib.sha256(raw.encode()).hexdigest()[:36]


def _permissoes(
    contexto: ContextoExecucao,
    *,
    confirmar: bool = False,
    permissoes_exigidas: frozenset[Permissao] | None = None,
) -> None:
    # D4: atendente/cardápio chamam com contexto estreito próprio
    # (sem PDV_OPERAR); o PDV mantém a exigência histórica.
    required = {Permissao.PDV_OPERAR, Permissao.PAGAMENTO_REGISTRAR}
    if permissoes_exigidas is not None:
        required = set(permissoes_exigidas)
    if confirmar:
        required.add(Permissao.PAGAMENTO_CONFIRMAR)
    if not required.issubset(contexto.permissoes):
        raise PermissionError("seguranca.pdv_pagamento_permissao_exigida")


def _pagamento(uow: UnitOfWorkV1, contexto: ContextoExecucao, payment_id: str):
    payment = uow.pagamentos.buscar_pagamento(
        contexto.tenant_id, contexto.unidade_id, payment_id,
    )
    if payment is None:
        raise LookupError("pagamento_nao_encontrado")
    if payment.provedor != "pagarme" or payment.metodo not in {
        MetodoPagamento.PIX, MetodoPagamento.CARTAO_CREDITO,
    }:
        raise ErroCheckoutPagarMe("pagarme_metodo_ou_provedor_invalido")
    return payment


def _metodo(pagamento) -> str:
    return "pix" if pagamento.metodo is MetodoPagamento.PIX else "credit_card"


def _service(pagamento) -> str:
    return "pagamentos.pix" if pagamento.metodo is MetodoPagamento.PIX else "pagamentos.cartao"


def _vinculo(uow, contexto, payment_id):
    records = [
        item for item in uow.pagamentos.listar_transacoes(
            contexto.tenant_id, contexto.unidade_id, payment_id,
        ) if item.provedor == "pagarme" and item.tipo is TipoTransacao.INICIACAO
        and item.id_externo
    ]
    if len(records) > 1:
        raise ErroCheckoutPagarMe("pagarme_multiplas_iniciacoes")
    return records[0] if records else None


def _out(payment, link: CheckoutPagarMe, repeat: bool) -> ResultadoCheckoutPagarMe:
    return ResultadoCheckoutPagarMe(
        payment.id, link.checkout_id, link.pagamento_url, link.status,
        payment.status.value, repeat,
    )


def iniciar_checkout_pagarme_pdv(
    *, contexto: ContextoExecucao, pagamento_id: str,
    session_factory: Callable[[], Session], adapter_factory: Any | None = None,
    permissoes_exigidas: frozenset[Permissao] | None = None,
) -> ResultadoCheckoutPagarMe:
    _permissoes(contexto, permissoes_exigidas=permissoes_exigidas)
    factory = adapter_factory or PagarMeAdapterFactory()
    reference = _ref(contexto, pagamento_id)
    with UnitOfWorkV1(session_factory) as uow:
        payment = _pagamento(uow, contexto, pagamento_id)
        if payment.saldo.valor <= 0:
            raise ErroCheckoutPagarMe("pagarme_sem_saldo")
        assert uow.session is not None
        adapter: AdapterPagarMe = factory.construir(
            session=uow.session, tenant_id=payment.tenant_id,
            unidade_id=payment.unidade_id, servico=_service(payment),
        )
        binding = _vinculo(uow, contexto, pagamento_id)
        if binding:
            if binding.id_externo != reference:
                raise ErroCheckoutPagarMe("pagarme_referencia_divergente")
            link = adapter.buscar_link(
                reference=reference, method=_metodo(payment),
                amount=payment.valor_previsto,
            )
            if link is None:
                raise ErroPagarMe("pagarme_link_ainda_sem_conciliacao")
            return _out(payment, link, True)
        now = datetime.now(timezone.utc)
        transaction = TransacaoPagamento(
            str(uuid4()), payment.id, payment.tenant_id, payment.unidade_id,
            TipoTransacao.INICIACAO, StatusTransacao.PENDENTE,
            Dinheiro(Decimal("0.00"), payment.moeda),
            payment.metodo, "pagarme", reference,
            f"pagarme:iniciar:{payment.id}", now, now,
            contexto.correlation_id, contexto.causation_id,
            (("status_provedor", "criacao_pendente"),),
        )
        uow.pagamentos.append_transacao(
            transaction, hashlib.sha256(
                f"{payment.id}:{reference}:{payment.valor_previsto.valor}".encode()
            ).hexdigest(),
        )
        # Persist the idempotent reference BEFORE a potentially ambiguous POST.
        uow.commit()
        amount, method = payment.valor_previsto, _metodo(payment)
    link = adapter.criar_link(reference=reference, method=method, amount=amount)
    return _out(payment, link, False)


def verificar_checkout_pagarme_pdv(
    *, contexto: ContextoExecucao, pagamento_id: str,
    session_factory: Callable[[], Session], adapter_factory: Any | None = None,
    permissoes_exigidas: frozenset[Permissao] | None = None,
    retornar_divergencia: bool = False,
) -> ResultadoCheckoutPagarMe:
    # Fail-closed por padrão (contrato PDV): valor divergente registra o
    # alerta na Central e propaga o erro (503), nunca quita nem responde
    # sucesso. Só a atendente/cardápio pede retornar_divergencia=True
    # para tratar o status "divergente" sem confirmar o pedido.
    _permissoes(contexto, confirmar=True, permissoes_exigidas=permissoes_exigidas)
    factory = adapter_factory or PagarMeAdapterFactory()
    with UnitOfWorkV1(session_factory) as uow:
        payment = _pagamento(uow, contexto, pagamento_id)
        link_ref = _ref(contexto, pagamento_id)
        binding = _vinculo(uow, contexto, pagamento_id)
        if binding is None or binding.id_externo != link_ref:
            raise ErroCheckoutPagarMe("pagarme_sem_link_canonico")
        assert uow.session is not None
        adapter = factory.construir(
            session=uow.session, tenant_id=payment.tenant_id,
            unidade_id=payment.unidade_id, servico=_service(payment),
        )
        try:
            link = adapter.buscar_link(
                reference=link_ref, method=_metodo(payment), amount=payment.valor_previsto,
            )
            if link is None:
                raise ErroPagarMe("pagarme_link_nao_localizado")
            financial = adapter.consultar_pagamento(
                reference=link_ref, method=_metodo(payment),
                amount=payment.valor_previsto,
            )
        except ErroPagarMe as exc:
            if not eh_divergencia_valor(exc):
                raise
            uow.rollback()
            registrar_divergencia_em_transacao(
                uow=uow, tenant_id=payment.tenant_id,
                unidade_id=payment.unidade_id, pagamento_id=payment.id,
                provedor="pagarme", motivo=str(exc),
                referencia_externa=link_ref,
                correlation_id=binding.correlation_id,
            )
            if not retornar_divergencia:
                raise
            payment = _pagamento(uow, contexto, pagamento_id)
            return ResultadoCheckoutPagarMe(
                payment.id, "", "", "divergente",
                payment.status.value, True,
            )
        if financial.status == "pago" and payment.valor_pago.valor == 0:
            now = datetime.now(timezone.utc)
            trusted = ContextoExecucao.sistema(
                identidade="pagarme-get-reconciliation",
                motivo="GET autenticado de order+charge PagarMe V5",
                tenant_id=payment.tenant_id, unidade_id=payment.unidade_id,
                correlation_id=binding.correlation_id, solicitado_em=now,
            )
            try:
                confirmed = _confirmar_pagamento_validado(
                    contexto=trusted, repositorio=uow.pagamentos,
                    pagamento_id=payment.id, valor=financial.valor,
                    metodo=payment.metodo, expected_version=payment.versao,
                    idempotency_key=f"pagarme:get:{link_ref}:paid",
                    timestamp=now,
                    referencia_externa=financial.charge_id or link_ref,
                    fonte_financeira_validada=True,
                )
            except LiquidacaoTardiaPagamento:
                uow.rollback()
                registrar_liquidacao_tardia_em_transacao(
                    uow=uow, tenant_id=payment.tenant_id,
                    unidade_id=payment.unidade_id, pagamento_id=payment.id,
                    provedor="pagarme", valor_informado=financial.valor,
                    referencia_externa=financial.charge_id or link_ref,
                    correlation_id=binding.correlation_id,
                )
                payment = _pagamento(uow, contexto, pagamento_id)
                return ResultadoCheckoutPagarMe(
                    payment.id, link.checkout_id, "",
                    "liquidacao_tardia", payment.status.value, True,
                )
            if not confirmed.idempotente:
                uow.registrar_efeitos(
                    eventos=confirmed.eventos, auditorias=confirmed.auditorias,
                )
            finalizar_pagamento_liquidado_em_transacao(
                recursos=uow.recursos, pagamento=confirmed.pagamento, timestamp=now,
            )
            uow.commit()
            payment = confirmed.pagamento
        # Link expirado/cancelado sem liquidação: status verdadeiro,
        # para gerar cobrança nova em vez de reapresentar a morta.
        status = financial.status
        if status == "pendente" and link.status in {"expirado", "cancelado"}:
            status = link.status
        return ResultadoCheckoutPagarMe(
            payment.id, link.checkout_id, link.pagamento_url,
            status, payment.status.value, True,
        )


def _permissoes_estorno(contexto: ContextoExecucao) -> None:
    required = {Permissao.PDV_OPERAR, Permissao.PAGAMENTO_ESTORNAR}
    if not required.issubset(contexto.permissoes):
        raise PermissionError("seguranca.pdv_estorno_permissao_exigida")


def estornar_checkout_pagarme_pdv(
    *, contexto: ContextoExecucao, pagamento_id: str, valor: Dinheiro,
    motivo: str, idempotency_key: str,
    session_factory: Callable[[], Session], adapter_factory: Any | None = None,
) -> ResultadoEstornoPagarMe:
    _permissoes_estorno(contexto)
    if not motivo.strip() or len(motivo.strip()) > 240:
        raise ErroCheckoutPagarMe("pagarme_motivo_estorno_invalido")
    if not idempotency_key or len(idempotency_key) < 8 or len(idempotency_key) > 128:
        raise ErroCheckoutPagarMe("pagarme_estorno_idempotency_key_invalida")
    factory = adapter_factory or PagarMeAdapterFactory()
    domain_key = f"pagarme:refund:{idempotency_key}"
    reference = _ref(contexto, pagamento_id)
    with UnitOfWorkV1(session_factory) as uow:
        assert uow.session is not None
        locked_payment = uow.session.execute(
            select(PagamentoORM).where(
                PagamentoORM.id == pagamento_id,
                PagamentoORM.tenant_id == contexto.tenant_id,
                PagamentoORM.unidade_id == contexto.unidade_id,
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if locked_payment is None:
            raise LookupError("pagamento_nao_encontrado")
        payment = _pagamento(uow, contexto, pagamento_id)
        if payment.valor_pago.valor <= 0:
            raise ErroCheckoutPagarMe("pagarme_pagamento_nao_liquidado")
        transactions = uow.pagamentos.listar_transacoes(
            contexto.tenant_id, contexto.unidade_id, pagamento_id,
        )
        if any(item.idempotency_key == domain_key for item in transactions):
            return ResultadoEstornoPagarMe(
                payment.id, "", "0.00", str(payment.valor_estornado.valor),
                payment.status.value, True,
            )
        confirmed_refunds = [
            item for item in transactions
            if item.tipo == TipoTransacao.ESTORNO
            and item.status == StatusTransacao.CONFIRMADA
            and item.provedor == "pagarme"
        ]
        last_refund_ledger = (
            confirmed_refunds[-1].valor if confirmed_refunds else None
        )
        binding = _vinculo(uow, contexto, pagamento_id)
        if binding is None or binding.id_externo != reference:
            raise ErroCheckoutPagarMe("pagarme_sem_link_canonico")
        assert uow.session is not None
        adapter: AdapterPagarMe = factory.construir(
            session=uow.session, tenant_id=payment.tenant_id,
            unidade_id=payment.unidade_id, servico=_service(payment),
        )
        financial = adapter.consultar_pagamento(
            reference=reference, method=_metodo(payment),
            amount=payment.valor_previsto,
        )
        if financial.status != "pago" or not financial.charge_id:
            raise ErroPagarMe("pagarme_cobranca_nao_liquidada")
        if payment.valor_pago != financial.valor:
            raise ErroCheckoutPagarMe("pagarme_valor_pago_divergente")
        provider_result = adapter.estornar_cobranca(
            charge_id=financial.charge_id, expected_order_code=reference,
            amount=valor, valor_ja_estornado=payment.valor_estornado,
            valor_ultimo_estorno_ledger=last_refund_ledger,
            idempotency_key=idempotency_key,
        )
        if provider_result.valor_estornado_total is not None:
            delta = provider_result.valor_estornado_total - payment.valor_estornado
        else:
            delta = provider_result.valor_ultimo_estorno
        if delta is None or delta != valor:
            raise ErroPagarMe("pagarme_estorno_sem_confirmacao_financeira")
        now = datetime.now(timezone.utc)
        trusted = ContextoExecucao.sistema(
            identidade="pagarme-refund-reconciliation",
            motivo="estorno confirmado por GET autenticado de charge Pagar.me V5",
            tenant_id=payment.tenant_id, unidade_id=payment.unidade_id,
            correlation_id=binding.correlation_id, solicitado_em=now,
        )
        result = registrar_estorno(
            contexto=trusted, repositorio=uow.pagamentos,
            pagamento_id=payment.id, valor=delta,
            motivo=f"pagarme:{motivo.strip()}",
            idempotency_key=domain_key, expected_version=payment.versao,
            timestamp=now,
        )
        if not result.idempotente:
            uow.registrar_efeitos(
                eventos=result.eventos, auditorias=result.auditorias,
            )
        uow.commit()
        return ResultadoEstornoPagarMe(
            payment.id, financial.charge_id, str(delta.valor),
            str(result.pagamento.valor_estornado.valor),
            result.pagamento.status.value, result.idempotente,
        )


def receber_webhook_pagarme(
    *, tenant_id: str, unidade_id: str, servico: str, token: str,
    payload: dict[str, Any], session_factory: Callable[[], Session],
    adapter_factory: Any | None = None,
) -> bool:
    service = {
        "pix": "pagamentos.pix",
        "cartao": "pagamentos.cartao",
    }.get(servico)
    if service is None:
        raise ErroPagarMe("pagarme_webhook_servico_invalido")
    event_type = payload.get("type")
    data = payload.get("data")
    event_id = payload.get("id")
    if not isinstance(event_type, str) or not isinstance(data, dict):
        raise ErroPagarMe("pagarme_webhook_payload_invalido")
    if not isinstance(event_id, str) or not event_id.startswith("hook_"):
        raise ErroPagarMe("pagarme_webhook_event_id_invalido")
    with UnitOfWorkV1(session_factory) as uow:
        assert uow.session is not None
        factory = adapter_factory or PagarMeAdapterFactory()
        adapter: AdapterPagarMe = factory.construir(
            session=uow.session, tenant_id=tenant_id,
            unidade_id=unidade_id, servico=service,
        )
        if not adapter.validar_webhook_token(token):
            raise ErroPagarMe("pagarme_webhook_token_invalido")

        if event_type == "order.paid":
            reference = data.get("code")
            if not isinstance(reference, str):
                raise ErroPagarMe("pagarme_webhook_order_code_ausente")
            binding = uow.pagamentos.buscar_transacao_externa(
                "pagarme", reference, TipoTransacao.INICIACAO,
            )
            if binding is None or (
                binding.tenant_id != tenant_id or binding.unidade_id != unidade_id
            ):
                return False
            trusted = ContextoExecucao.sistema(
                identidade="pagarme-webhook-paid-reconciliation",
                motivo="webhook order.paid aciona GET financeiro independente",
                tenant_id=tenant_id, unidade_id=unidade_id,
                correlation_id=binding.correlation_id,
                solicitado_em=datetime.now(timezone.utc),
            )
            payment = _pagamento(uow, trusted, binding.pagamento_id)
            if _service(payment) != service:
                raise ErroPagarMe("pagarme_webhook_servico_divergente")
            if payment.valor_pago.valor > 0:
                return True
            try:
                link = adapter.buscar_link(
                    reference=reference, method=_metodo(payment),
                    amount=payment.valor_previsto,
                )
                if link is None:
                    raise ErroPagarMe("pagarme_webhook_link_nao_localizado")
                financial = adapter.consultar_pagamento(
                    reference=reference, method=_metodo(payment),
                    amount=payment.valor_previsto,
                )
            except ErroPagarMe as exc:
                if not eh_divergencia_valor(exc):
                    raise
                uow.rollback()
                registrar_divergencia_em_transacao(
                    uow=uow, tenant_id=tenant_id, unidade_id=unidade_id,
                    pagamento_id=binding.pagamento_id, provedor="pagarme",
                    motivo=str(exc), referencia_externa=reference,
                    correlation_id=binding.correlation_id,
                )
                return True
            if financial.status != "pago" or not financial.charge_id:
                return False
            now = datetime.now(timezone.utc)
            try:
                confirmed = _confirmar_pagamento_validado(
                    contexto=trusted, repositorio=uow.pagamentos,
                    pagamento_id=payment.id, valor=financial.valor,
                    metodo=payment.metodo, expected_version=payment.versao,
                    idempotency_key=f"pagarme:get:{reference}:paid",
                    timestamp=now, referencia_externa=financial.charge_id,
                    fonte_financeira_validada=True,
                )
            except LiquidacaoTardiaPagamento:
                uow.rollback()
                registrar_liquidacao_tardia_em_transacao(
                    uow=uow, tenant_id=tenant_id,
                    unidade_id=unidade_id, pagamento_id=binding.pagamento_id,
                    provedor="pagarme", valor_informado=financial.valor,
                    referencia_externa=financial.charge_id,
                    correlation_id=binding.correlation_id,
                )
                return True
            if not confirmed.idempotente:
                uow.registrar_efeitos(
                    eventos=confirmed.eventos, auditorias=confirmed.auditorias,
                )
            finalizar_pagamento_liquidado_em_transacao(
                recursos=uow.recursos, pagamento=confirmed.pagamento,
                timestamp=now,
            )
            uow.commit()
            return True

        if event_type not in {"charge.refunded", "charge.partial_canceled"}:
            return False
        charge_id = data.get("id")
        if not isinstance(charge_id, str):
            raise ErroPagarMe("pagarme_webhook_charge_id_ausente")
        event_key = f"pagarme:webhook:{event_id}"
        binding = uow.pagamentos.buscar_transacao_externa(
            "pagarme", charge_id, TipoTransacao.CONFIRMACAO,
        )
        order = data.get("order")
        order_code = order.get("code") if isinstance(order, dict) else None
        if not isinstance(order_code, str):
            order_code = data.get("order_code")
        if not isinstance(order_code, str):
            candidate_code = data.get("code")
            order_code = (
                candidate_code if isinstance(candidate_code, str)
                and candidate_code.startswith("kd-") else None
            )
        if binding is None and isinstance(order_code, str):
            binding = uow.pagamentos.buscar_transacao_externa(
                "pagarme", order_code, TipoTransacao.INICIACAO,
            )
        if binding is None or (
            binding.tenant_id != tenant_id or binding.unidade_id != unidade_id
        ):
            return False
        trusted = ContextoExecucao.sistema(
            identidade="pagarme-webhook-refund-reconciliation",
            motivo=f"webhook {event_type} aciona GET charge independente",
            tenant_id=tenant_id, unidade_id=unidade_id,
            correlation_id=binding.correlation_id,
            solicitado_em=datetime.now(timezone.utc),
        )
        payment = _pagamento(uow, trusted, binding.pagamento_id)
        if _service(payment) != service:
            raise ErroPagarMe("pagarme_webhook_servico_divergente")
        transactions = uow.pagamentos.listar_transacoes(
            tenant_id, unidade_id, payment.id,
        )
        if any(item.idempotency_key == event_key for item in transactions):
            return True
        reference = _ref(trusted, payment.id)
        charge = adapter.consultar_cobranca(
            charge_id=charge_id, expected_order_code=reference,
        )
        if charge.valor_estornado_total is not None:
            if charge.valor_estornado_total.valor < payment.valor_estornado.valor:
                raise ErroPagarMe("pagarme_webhook_estorno_regressivo")
            delta = charge.valor_estornado_total - payment.valor_estornado
        else:
            delta = charge.valor_ultimo_estorno
        if delta is None:
            raise ErroPagarMe("pagarme_webhook_estorno_sem_valor_confiavel")
        if delta.valor == 0:
            return True
        if payment.valor_pago.valor <= 0:
            raise ErroPagarMe("pagarme_webhook_pagamento_ainda_nao_liquidado")
        if event_type == "charge.refunded" and charge.status != "refunded":
            raise ErroPagarMe("pagarme_webhook_estorno_integral_nao_confirmado")
        now = datetime.now(timezone.utc)
        result = registrar_estorno(
            contexto=trusted, repositorio=uow.pagamentos,
            pagamento_id=payment.id, valor=delta,
            motivo=f"pagarme:webhook:{event_type}",
            idempotency_key=event_key, expected_version=payment.versao,
            timestamp=now,
        )
        if not result.idempotente:
            uow.registrar_efeitos(
                eventos=result.eventos, auditorias=result.auditorias,
            )
        uow.commit()
        return True
