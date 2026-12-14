"""Cota mensal de atendimentos do Atendente IA no plano Kordena.

Regra aprovada pelo dono do produto em 14/12/2026:

* 1 atendimento de IA = 1 cliente atendido em uma janela de 24 horas. Mensagens
  do mesmo cliente dentro de 24 horas do início contam uma vez só.
* O atendimento conta no mês (fuso de São Paulo) em que começou.
* Quando a cota do mês acaba, o Atendente não chama a IA: a conversa passa para
  uma pessoa da equipe (HANDOFF_HUMANO).
* O dono recebe alertas quando o uso chega a 80% e a 100% da cota do mês.

A cota vem da capability ``ai.attendances.monthly`` da projeção local de
entitlement. Contas sem conta comercial ou sem plano publicado seguem como hoje.
Plano publicado sem a capability, ou projeção ausente, falha fechado: a conversa
vai para uma pessoa e a IA não é chamada.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from application.commercial_plan_limits import (
    LimitePlanoExcedido,
    resolver_limite,
)
from infra.kordena_uso_ia_tabelas import ALERTAS_USO_IA, ATENDIMENTOS_IA

CAPABILITY_ATENDIMENTOS_IA = "ai.attendances.monthly"
JANELA_ATENDIMENTO = timedelta(hours=24)
FUSO_PERIODO = ZoneInfo("America/Sao_Paulo")
MARCOS_ALERTA: tuple[tuple[str, int], ...] = (("80", 80), ("100", 100))


@dataclass(frozen=True, kw_only=True)
class DecisaoCotaAtendimentoIA:
    liberado: bool
    motivo: str
    novo_atendimento: bool = False
    limite: int | None = None
    em_uso: int | None = None
    alertas_emitidos: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class UsoAtendimentoIAMes:
    periodo: str
    aplicado: bool
    limite: int | None
    em_uso: int
    alertas: tuple[str, ...]


def periodo_de(momento: datetime) -> str:
    if momento.tzinfo is None:
        raise ValueError("momento_sem_fuso")
    return momento.astimezone(FUSO_PERIODO).strftime("%Y-%m")


def _id_atendimento(tenant_id: str, mensagem_id: str) -> str:
    return hashlib.sha256(f"{tenant_id}:{mensagem_id}".encode()).hexdigest()[:64]


def _em_uso(session: Session, *, tenant_id: str, periodo: str) -> int:
    return int(
        session.execute(
            select(func.count())
            .select_from(ATENDIMENTOS_IA)
            .where(
                ATENDIMENTOS_IA.c.tenant_id == tenant_id,
                ATENDIMENTOS_IA.c.periodo == periodo,
            )
        ).scalar_one()
    )


def _alertas_existentes(session: Session, *, tenant_id: str, periodo: str) -> set[str]:
    return set(
        session.execute(
            select(ALERTAS_USO_IA.c.marco).where(
                ALERTAS_USO_IA.c.tenant_id == tenant_id,
                ALERTAS_USO_IA.c.periodo == periodo,
            )
        ).scalars()
    )


def _emitir_alertas(
    session: Session,
    *,
    tenant_id: str,
    periodo: str,
    limite: int,
    em_uso: int,
    agora: datetime,
) -> tuple[str, ...]:
    existentes = _alertas_existentes(session, tenant_id=tenant_id, periodo=periodo)
    emitidos: list[str] = []
    for marco, percentual in MARCOS_ALERTA:
        if marco in existentes:
            continue
        if em_uso < math.ceil(limite * percentual / 100):
            continue
        session.execute(
            insert(ALERTAS_USO_IA).values(
                tenant_id=tenant_id,
                periodo=periodo,
                marco=marco,
                limite=limite,
                em_uso=em_uso,
                emitido_em=agora,
            )
        )
        emitidos.append(marco)
    return tuple(emitidos)


def registrar_atendimento_ia(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    sender_hash: str,
    mensagem_id: str,
    agora: datetime,
) -> DecisaoCotaAtendimentoIA:
    """Decide se a IA pode atender e conta o atendimento quando ele começa.

    Não faz commit: quem chama controla a transação. A leitura da projeção usa
    bloqueio de linha, o que serializa a contagem por tenant em bancos reais.
    """

    try:
        resolvido = resolver_limite(
            session,
            tenant_id=tenant_id,
            capability_key=CAPABILITY_ATENDIMENTOS_IA,
        )
    except LimitePlanoExcedido as exc:
        return DecisaoCotaAtendimentoIA(liberado=False, motivo=exc.motivo)

    if not resolvido.aplicado:
        return DecisaoCotaAtendimentoIA(liberado=True, motivo=resolvido.motivo)

    periodo = periodo_de(agora)
    mesma_mensagem = session.execute(
        select(ATENDIMENTOS_IA.c.id).where(
            ATENDIMENTOS_IA.c.tenant_id == tenant_id,
            ATENDIMENTOS_IA.c.mensagem_id == mensagem_id,
        )
    ).first()
    aberto = session.execute(
        select(ATENDIMENTOS_IA.c.id).where(
            ATENDIMENTOS_IA.c.tenant_id == tenant_id,
            ATENDIMENTOS_IA.c.sender_hash == sender_hash,
            ATENDIMENTOS_IA.c.iniciado_em > agora - JANELA_ATENDIMENTO,
        )
    ).first()
    if mesma_mensagem is not None or aberto is not None:
        return DecisaoCotaAtendimentoIA(
            liberado=True,
            motivo="atendimento_ia_em_andamento",
            limite=resolvido.limite,
        )

    em_uso = _em_uso(session, tenant_id=tenant_id, periodo=periodo)
    limite = resolvido.limite
    if limite is not None and em_uso >= limite:
        alertas = _emitir_alertas(
            session,
            tenant_id=tenant_id,
            periodo=periodo,
            limite=limite,
            em_uso=em_uso,
            agora=agora,
        )
        return DecisaoCotaAtendimentoIA(
            liberado=False,
            motivo="cota_atendimentos_ia_esgotada",
            limite=limite,
            em_uso=em_uso,
            alertas_emitidos=alertas,
        )

    session.execute(
        insert(ATENDIMENTOS_IA).values(
            id=_id_atendimento(tenant_id, mensagem_id),
            tenant_id=tenant_id,
            unidade_id=unidade_id,
            sender_hash=sender_hash,
            periodo=periodo,
            iniciado_em=agora,
            mensagem_id=mensagem_id,
        )
    )
    em_uso += 1
    alertas: tuple[str, ...] = ()
    if limite is not None:
        alertas = _emitir_alertas(
            session,
            tenant_id=tenant_id,
            periodo=periodo,
            limite=limite,
            em_uso=em_uso,
            agora=agora,
        )
    return DecisaoCotaAtendimentoIA(
        liberado=True,
        motivo="atendimento_ia_iniciado",
        novo_atendimento=True,
        limite=limite,
        em_uso=em_uso,
        alertas_emitidos=alertas,
    )


def uso_atendimentos_ia_mes(
    session: Session, *, tenant_id: str, agora: datetime
) -> UsoAtendimentoIAMes:
    """Leitura para o painel do dono: cota, uso e alertas do mês corrente."""

    periodo = periodo_de(agora)
    em_uso = _em_uso(session, tenant_id=tenant_id, periodo=periodo)
    alertas = tuple(
        sorted(
            _alertas_existentes(session, tenant_id=tenant_id, periodo=periodo),
            key=int,
        )
    )
    try:
        resolvido = resolver_limite(
            session,
            tenant_id=tenant_id,
            capability_key=CAPABILITY_ATENDIMENTOS_IA,
            bloquear=False,
        )
    except LimitePlanoExcedido:
        return UsoAtendimentoIAMes(
            periodo=periodo, aplicado=True, limite=0, em_uso=em_uso, alertas=alertas
        )
    return UsoAtendimentoIAMes(
        periodo=periodo,
        aplicado=resolvido.aplicado,
        limite=resolvido.limite,
        em_uso=em_uso,
        alertas=alertas,
    )
