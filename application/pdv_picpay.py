"""PDV PicPay Pix V1.5: durable initiation, trusted PSP GET, canonical sale/stock."""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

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
from core.pagamentos.picpay import (
    AdapterPicPay,
    CobrancaPicPay,
    ErroPicPay,
    PagadorPicPay,
)
from core.pagamentos.servicos import _confirmar_pagamento_validado, registrar_estorno
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import Permissao
from infra.pagamentos.picpay_runtime import PicPayAdapterFactory
from infra.transacoes.uow import UnitOfWorkV1


class PixPicPayInvalido(ValueError):
    pass


@dataclass(frozen=True)
class ResultadoPicPay:
    pagamento_id: str
    order_id: str
    status_provedor: str
    status_pagamento: str
    pix_copia_cola: str | None
    qr_code_base64: str | None
    qr_code_url: str | None = None
    idempotente: bool = True


def _ref(contexto: ContextoExecucao, pagamento_id: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"kordena-picpay-v1\0{contexto.tenant_id}\0{contexto.unidade_id}\0{pagamento_id}"))


def _permissoes(
    contexto: ContextoExecucao,
    *,
    confirmar: bool = False,
    permissoes_exigidas: frozenset[Permissao] | None = None,
) -> None:
    # D4: atendente/cardápio chamam com contexto estreito próprio
    # (sem PDV_OPERAR); o PDV mantém a exigência histórica.
    needed = {Permissao.PDV_OPERAR, Permissao.PAGAMENTO_REGISTRAR}
    if permissoes_exigidas is not None:
        needed = set(permissoes_exigidas)
    if confirmar:
        needed.add(Permissao.PAGAMENTO_CONFIRMAR)
    if not needed.issubset(contexto.permissoes):
        raise PermissionError("seguranca.pdv_pagamento_permissao_exigida")


def _pagamento(uow: UnitOfWorkV1, contexto: ContextoExecucao, payment_id: str):
    pagamento = uow.pagamentos.buscar_pagamento(
        contexto.tenant_id, contexto.unidade_id, payment_id,
    )
    if pagamento is None:
        raise LookupError("pagamento_nao_encontrado")
    if pagamento.provedor != "picpay" or pagamento.metodo is not MetodoPagamento.PIX:
        raise PixPicPayInvalido("picpay_pagamento_nao_pix")
    return pagamento


def _vinculo(uow: UnitOfWorkV1, contexto: ContextoExecucao, payment_id: str):
    records = [
        record for record in uow.pagamentos.listar_transacoes(
            contexto.tenant_id, contexto.unidade_id, payment_id
        )
        if record.tipo is TipoTransacao.INICIACAO and record.provedor == "picpay"
        and record.id_externo
    ]
    if len(records) > 1:
        raise PixPicPayInvalido("picpay_multiplas_iniciacoes")
    return records[0] if records else None


def _output(payment, charge: CobrancaPicPay, *, repeat: bool) -> ResultadoPicPay:
    return ResultadoPicPay(
        pagamento_id=payment.id, order_id=charge.id_externo,
        status_provedor=charge.status, status_pagamento=payment.status.value,
        pix_copia_cola=charge.pix_copia_cola,
        qr_code_base64=charge.pix_qr_base64, idempotente=repeat,
    )


def iniciar_pix_picpay_pdv(
    *, contexto: ContextoExecucao, pagamento_id: str, pagador: PagadorPicPay,
    session_factory: Callable[[], Session], device_ip: str | None = None,
    adapter_factory: Any | None = None,
    permissoes_exigidas: frozenset[Permissao] | None = None,
) -> ResultadoPicPay:
    _permissoes(contexto, permissoes_exigidas=permissoes_exigidas)
    pagador.validar()
    factory = adapter_factory or PicPayAdapterFactory()
    reference = _ref(contexto, pagamento_id)
    with UnitOfWorkV1(session_factory) as uow:
        pagamento = _pagamento(uow, contexto, pagamento_id)
        if pagamento.saldo.valor <= 0:
            raise PixPicPayInvalido("picpay_pagamento_sem_saldo")
        assert uow.session is not None
        adapter: AdapterPicPay = factory.construir(
            session=uow.session, tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id, servico="pagamentos.pix",
        )
        previous = _vinculo(uow, contexto, pagamento_id)
        if previous is not None:
            if previous.id_externo != reference:
                raise PixPicPayInvalido("picpay_referencia_divergente")
            charge = adapter.consultar(reference=reference, amount=pagamento.valor_previsto)
            if charge is None:
                raise ErroPicPay("picpay_cobranca_ausente_aguardar_reconciliacao")
            return _output(pagamento, charge, repeat=True)
        now = datetime.now(timezone.utc)
        transaction = TransacaoPagamento(
            str(uuid4()), pagamento.id, pagamento.tenant_id, pagamento.unidade_id,
            TipoTransacao.INICIACAO, StatusTransacao.PENDENTE,
            Dinheiro(Decimal("0.00"), pagamento.moeda),
            pagamento.metodo, "picpay", reference,
            f"picpay:iniciar:{pagamento.id}", now, now,
            contexto.correlation_id, contexto.causation_id,
            (("status_provedor", "criacao_pendente"),),
        )
        uow.pagamentos.append_transacao(
            transaction, hashlib.sha256(
                f"{pagamento.id}:{reference}:{pagamento.valor_previsto.valor}".encode()
            ).hexdigest(),
        )
        # Durable binding before external POST: replay NEVER posts a second charge.
        uow.commit()
        amount = pagamento.valor_previsto

    charge = adapter.criar(
        reference=reference, amount=amount, pagador=pagador, device_ip=device_ip,
    )
    return _output(pagamento, charge, repeat=False)


def _reconciliar_em_transacao(
    *, uow: UnitOfWorkV1, contexto: ContextoExecucao,
    pagamento_id: str, adapter: AdapterPicPay,
) -> ResultadoPicPay:
    payment = _pagamento(uow, contexto, pagamento_id)
    link = _vinculo(uow, contexto, pagamento_id)
    if link is None or link.id_externo != _ref(contexto, pagamento_id):
        raise PixPicPayInvalido("picpay_sem_iniciacao_valida")
    charge = adapter.consultar(reference=link.id_externo, amount=payment.valor_previsto)
    if charge is None:
        raise ErroPicPay("picpay_cobranca_nao_encontrada")
    if charge.status == "pago":
        now = datetime.now(timezone.utc)
        trusted = ContextoExecucao.sistema(
            identidade="picpay-get-reconciliation",
            motivo="consulta autenticada de cobranca Pix PicPay v1",
            tenant_id=payment.tenant_id, unidade_id=payment.unidade_id,
            correlation_id=link.correlation_id, solicitado_em=now,
        )
        if payment.valor_pago.valor == 0:
            confirmed = _confirmar_pagamento_validado(
                contexto=trusted, repositorio=uow.pagamentos,
                pagamento_id=payment.id, valor=charge.valor,
                metodo=payment.metodo, expected_version=payment.versao,
                idempotency_key=f"picpay:get:{link.id_externo}:paid",
                timestamp=now, referencia_externa=link.id_externo,
                fonte_financeira_validada=True,
            )
            if not confirmed.idempotente:
                uow.registrar_efeitos(
                    eventos=confirmed.eventos, auditorias=confirmed.auditorias,
                )
            finalizar_pagamento_liquidado_em_transacao(
                recursos=uow.recursos, pagamento=confirmed.pagamento, timestamp=now,
            )
            payment = confirmed.pagamento
        refund_delta = charge.estornado - payment.valor_estornado
        if refund_delta.valor < 0:
            raise PixPicPayInvalido("picpay_estorno_regrediu")
        if refund_delta.valor > 0:
            refunded = registrar_estorno(
                contexto=trusted, repositorio=uow.pagamentos,
                pagamento_id=payment.id, valor=refund_delta,
                motivo="picpay_estorno_confirmado_get",
                idempotency_key=f"picpay:refund:{link.id_externo}:{charge.estornado.valor}",
                expected_version=payment.versao, timestamp=now,
            )
            if not refunded.idempotente:
                uow.registrar_efeitos(
                    eventos=refunded.eventos, auditorias=refunded.auditorias,
                )
            payment = refunded.pagamento
        uow.commit()
    return _output(payment, charge, repeat=True)


def verificar_pix_picpay_pdv(
    *, contexto: ContextoExecucao, pagamento_id: str,
    session_factory: Callable[[], Session], adapter_factory: Any | None = None,
    permissoes_exigidas: frozenset[Permissao] | None = None,
    retornar_divergencia: bool = False,
) -> ResultadoPicPay:
    # Fail-closed por padrão (contrato PDV): valor divergente registra o
    # alerta na Central e propaga o erro (503), nunca liquida nem
    # responde sucesso. Só a atendente/cardápio pede
    # retornar_divergencia=True para tratar o status "divergente".
    _permissoes(contexto, confirmar=True, permissoes_exigidas=permissoes_exigidas)
    factory = adapter_factory or PicPayAdapterFactory()
    with UnitOfWorkV1(session_factory) as uow:
        payment = _pagamento(uow, contexto, pagamento_id)
        assert uow.session is not None
        adapter = factory.construir(
            session=uow.session, tenant_id=payment.tenant_id,
            unidade_id=payment.unidade_id, servico="pagamentos.pix",
        )
        try:
            return _reconciliar_em_transacao(
                uow=uow, contexto=contexto,
                pagamento_id=pagamento_id, adapter=adapter,
            )
        except LiquidacaoTardiaPagamento:
            uow.rollback()
            registrar_liquidacao_tardia_em_transacao(
                uow=uow,
                tenant_id=contexto.tenant_id,
                unidade_id=contexto.unidade_id,
                pagamento_id=pagamento_id,
                provedor="picpay",
                correlation_id=contexto.correlation_id,
            )
            payment = _pagamento(uow, contexto, pagamento_id)
            link = _vinculo(uow, contexto, pagamento_id)
            return ResultadoPicPay(
                pagamento_id=payment.id,
                order_id=link.id_externo if link else "",
                status_provedor="liquidacao_tardia",
                status_pagamento=payment.status.value,
                pix_copia_cola=None,
                qr_code_base64=None,
                idempotente=True,
            )
        except ErroPicPay as exc:
            if not eh_divergencia_valor(exc):
                raise
            uow.rollback()
            registrar_divergencia_em_transacao(
                uow=uow,
                tenant_id=contexto.tenant_id,
                unidade_id=contexto.unidade_id,
                pagamento_id=pagamento_id,
                provedor="picpay",
                motivo=str(exc),
                correlation_id=contexto.correlation_id,
            )
            if not retornar_divergencia:
                raise
            payment = _pagamento(uow, contexto, pagamento_id)
            link = _vinculo(uow, contexto, pagamento_id)
            return ResultadoPicPay(
                pagamento_id=payment.id,
                order_id=link.id_externo if link else "",
                status_provedor="divergente",
                status_pagamento=payment.status.value,
                pix_copia_cola=None,
                qr_code_base64=None,
                idempotente=True,
            )


def receber_webhook_picpay(
    *, payload: dict[str, Any], header_authorization: str | None,
    event_type: str | None, session_factory: Callable[[], Session],
    adapter_factory: Any | None = None,
) -> bool:
    # Lookup by canonical merchantChargeId, never tenant supplied by webhook.
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("merchantChargeId"), str):
        raise ErroPicPay("picpay_webhook_sem_referencia")
    reference = data["merchantChargeId"]
    with UnitOfWorkV1(session_factory) as uow:
        binding = uow.pagamentos.buscar_transacao_externa(
            "picpay", reference, TipoTransacao.INICIACAO,
        )
        if binding is None:
            return False
        assert uow.session is not None
        factory = adapter_factory or PicPayAdapterFactory()
        adapter = factory.construir(
            session=uow.session, tenant_id=binding.tenant_id,
            unidade_id=binding.unidade_id, servico="pagamentos.pix",
        )
        verified_reference = adapter.validar_webhook(
            header_authorization=header_authorization,
            event_type=event_type, body=payload,
        )
        trusted_ctx = ContextoExecucao.sistema(
            identidade="picpay-webhook-reconciliation",
            motivo="webhook autenticado aciona consulta de cobranca canonica",
            tenant_id=binding.tenant_id, unidade_id=binding.unidade_id,
            correlation_id=binding.correlation_id,
            solicitado_em=datetime.now(timezone.utc),
        )
        if verified_reference != binding.id_externo or verified_reference != _ref(
            trusted_ctx, binding.pagamento_id
        ):
            raise ErroPicPay("picpay_webhook_vinculo_divergente")
        try:
            _reconciliar_em_transacao(
                uow=uow, contexto=trusted_ctx,
                pagamento_id=binding.pagamento_id, adapter=adapter,
            )
        except LiquidacaoTardiaPagamento:
            uow.rollback()
            registrar_liquidacao_tardia_em_transacao(
                uow=uow,
                tenant_id=binding.tenant_id,
                unidade_id=binding.unidade_id,
                pagamento_id=binding.pagamento_id,
                provedor="picpay",
                referencia_externa=binding.id_externo,
                correlation_id=binding.correlation_id,
            )
            return True
        except ErroPicPay as exc:
            if not eh_divergencia_valor(exc):
                raise
            uow.rollback()
            registrar_divergencia_em_transacao(
                uow=uow,
                tenant_id=binding.tenant_id, unidade_id=binding.unidade_id,
                pagamento_id=binding.pagamento_id, provedor="picpay",
                motivo=str(exc), referencia_externa=binding.id_externo,
                correlation_id=binding.correlation_id,
            )
            return True
        return True
