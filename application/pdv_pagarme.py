"""Pagar.me V5 hosted checkout over Kordena canonical ledger and UoW."""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from application.finalizacao_pagamento import finalizar_pagamento_liquidado_em_transacao
from core.dominio.dinheiro import Dinheiro
from core.pagamentos.modelos import (
    MetodoPagamento,
    StatusTransacao,
    TipoTransacao,
    TransacaoPagamento,
)
from core.pagamentos.pagarme import AdapterPagarMe, CheckoutPagarMe, ErroPagarMe
from core.pagamentos.servicos import _confirmar_pagamento_validado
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


def _ref(contexto: ContextoExecucao, payment_id: str) -> str:
    raw = f"pagarme\0{contexto.tenant_id}\0{contexto.unidade_id}\0{payment_id}"
    return "kd-" + hashlib.sha256(raw.encode()).hexdigest()[:36]


def _permissoes(contexto: ContextoExecucao, *, confirmar: bool = False) -> None:
    required = {Permissao.PDV_OPERAR, Permissao.PAGAMENTO_REGISTRAR}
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
) -> ResultadoCheckoutPagarMe:
    _permissoes(contexto)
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
) -> ResultadoCheckoutPagarMe:
    _permissoes(contexto, confirmar=True)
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
        link = adapter.buscar_link(
            reference=link_ref, method=_metodo(payment), amount=payment.valor_previsto,
        )
        if link is None:
            raise ErroPagarMe("pagarme_link_nao_localizado")
        financial = adapter.consultar_pagamento(
            reference=link_ref, method=_metodo(payment),
            amount=payment.valor_previsto,
        )
        if financial.status == "pago" and payment.valor_pago.valor == 0:
            now = datetime.now(timezone.utc)
            trusted = ContextoExecucao.sistema(
                identidade="pagarme-get-reconciliation",
                motivo="GET autenticado de order+charge PagarMe V5",
                tenant_id=payment.tenant_id, unidade_id=payment.unidade_id,
                correlation_id=binding.correlation_id, solicitado_em=now,
            )
            confirmed = _confirmar_pagamento_validado(
                contexto=trusted, repositorio=uow.pagamentos,
                pagamento_id=payment.id, valor=financial.valor,
                metodo=payment.metodo, expected_version=payment.versao,
                idempotency_key=f"pagarme:get:{link_ref}:paid",
                timestamp=now, referencia_externa=link_ref,
                fonte_financeira_validada=True,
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
        return ResultadoCheckoutPagarMe(
            payment.id, link.checkout_id, link.pagamento_url,
            financial.status, payment.status.value, True,
        )
