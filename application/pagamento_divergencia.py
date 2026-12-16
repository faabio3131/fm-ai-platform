"""Divergência de valor do provedor: não confirma, alerta humano (D4).

Adapters Asaas/PicPay/Pagar.me recusam a cobrança com ``*_valor_divergente``
antes de qualquer confirmação. Sem registro, o webhook retornaria erro e o
provedor tentaria de novo para sempre, sem alerta na Central. Este helper
grava a divergência no ledger (idempotente) para conferência humana.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from core.dominio.dinheiro import Dinheiro
from core.pagamentos.erros import LiquidacaoTardiaPagamento
from core.pagamentos.servicos import registrar_divergencia_pagamento
from core.seguranca.contexto import ContextoExecucao
from infra.transacoes.uow import UnitOfWorkV1

SessionFactory = Callable[[], Session]


def eh_divergencia_valor(exc: Exception) -> bool:
    return "valor_divergente" in str(exc)


def eh_liquidacao_tardia(exc: Exception) -> bool:
    return isinstance(exc, LiquidacaoTardiaPagamento)


def registrar_divergencia_em_transacao(
    *,
    uow: UnitOfWorkV1,
    tenant_id: str,
    unidade_id: str,
    pagamento_id: str,
    provedor: str,
    motivo: str,
    referencia_externa: str | None = None,
    correlation_id: str | None = None,
    valor_informado: Dinheiro | None = None,
) -> bool:
    """Mesma gravação, na UoW do chamador (após rollback da consulta)."""
    agora = datetime.now(timezone.utc)
    contexto = ContextoExecucao.sistema(
        identidade=f"{provedor}-divergencia-valor",
        motivo="valor do provedor diverge da obrigação; conferência humana",
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        correlation_id=correlation_id or f"divergencia:{pagamento_id}",
        solicitado_em=agora,
    )
    pagamento = uow.pagamentos.buscar_pagamento(
        tenant_id, unidade_id, pagamento_id
    )
    if pagamento is None:
        return False
    resultado = registrar_divergencia_pagamento(
        contexto=contexto,
        repositorio=uow.pagamentos,
        pagamento_id=pagamento_id,
        valor_informado=valor_informado,
        motivo=motivo,
        idempotency_key=f"divergencia:{provedor}:{pagamento_id}:{motivo}",
        timestamp=agora,
        referencia_externa=referencia_externa,
    )
    if not resultado.idempotente:
        uow.registrar_efeitos(
            eventos=resultado.eventos, auditorias=resultado.auditorias
        )
    uow.commit()
    return True


def registrar_liquidacao_tardia_em_transacao(
    *,
    uow: UnitOfWorkV1,
    tenant_id: str,
    unidade_id: str,
    pagamento_id: str,
    provedor: str,
    valor_informado: Dinheiro | None = None,
    referencia_externa: str | None = None,
    correlation_id: str | None = None,
) -> bool:
    """Cobrança substituída liquidou tarde: alerta, nunca confirma.

    Grava no ledger (idempotente) o marcador que a Central lê como
    alerta alto de divergência, com a ação orientada de conferir e
    estornar no gateway. O pedido não é confirmado por este valor.
    """
    return registrar_divergencia_em_transacao(
        uow=uow,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        pagamento_id=pagamento_id,
        provedor=provedor,
        motivo=f"liquidacao_tardia_cobranca_substituida:{provedor}",
        referencia_externa=referencia_externa,
        correlation_id=correlation_id,
        valor_informado=valor_informado,
    )


def registrar_divergencia_valor(
    *,
    session_factory: SessionFactory,
    tenant_id: str,
    unidade_id: str,
    pagamento_id: str,
    provedor: str,
    motivo: str,
    referencia_externa: str | None = None,
    correlation_id: str | None = None,
) -> bool:
    """Grava alerta de divergência; retorna False se pagamento não existe."""
    agora = datetime.now(timezone.utc)
    contexto = ContextoExecucao.sistema(
        identidade=f"{provedor}-divergencia-valor",
        motivo="valor do provedor diverge da obrigação; conferência humana",
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        correlation_id=correlation_id or f"divergencia:{pagamento_id}",
        solicitado_em=agora,
    )
    with UnitOfWorkV1(session_factory) as uow:
        pagamento = uow.pagamentos.buscar_pagamento(
            tenant_id, unidade_id, pagamento_id
        )
        if pagamento is None:
            return False
        resultado = registrar_divergencia_pagamento(
            contexto=contexto,
            repositorio=uow.pagamentos,
            pagamento_id=pagamento_id,
            valor_informado=None,
            motivo=motivo,
            idempotency_key=f"divergencia:{provedor}:{pagamento_id}:{motivo}",
            timestamp=agora,
            referencia_externa=referencia_externa,
        )
        if not resultado.idempotente:
            uow.registrar_efeitos(
                eventos=resultado.eventos, auditorias=resultado.auditorias
            )
        uow.commit()
        return True
