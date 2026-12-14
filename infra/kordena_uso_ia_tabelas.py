"""Contagem de atendimentos de IA do plano Kordena e marcos de alerta do mês.

Um atendimento é aberto quando um cliente (sender_hash) fala com o Atendente IA
e não tem atendimento aberto nas últimas 24 horas. O mês do atendimento é o mês
em que ele começou, no fuso de São Paulo.
"""

from __future__ import annotations

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
)

USO_IA_METADATA = MetaData()

ATENDIMENTOS_IA = Table(
    "fm_kordena_atendimentos_ia_v1",
    USO_IA_METADATA,
    Column("id", String(64), primary_key=True),
    Column("tenant_id", String(64), nullable=False),
    Column("unidade_id", String(64), nullable=False),
    Column("sender_hash", String(128), nullable=False),
    Column("periodo", String(7), nullable=False),
    Column("iniciado_em", DateTime(timezone=True), nullable=False),
    Column("mensagem_id", String(255), nullable=False),
    UniqueConstraint("tenant_id", "mensagem_id", name="uq_kordena_atendimento_ia_mensagem"),
    Index("ix_kordena_atendimento_ia_cliente", "tenant_id", "sender_hash", "iniciado_em"),
    Index("ix_kordena_atendimento_ia_periodo", "tenant_id", "periodo"),
)

ALERTAS_USO_IA = Table(
    "fm_kordena_alertas_uso_ia_v1",
    USO_IA_METADATA,
    Column("tenant_id", String(64), primary_key=True),
    Column("periodo", String(7), primary_key=True),
    Column("marco", String(8), primary_key=True),
    Column("limite", Integer, nullable=False),
    Column("em_uso", Integer, nullable=False),
    Column("emitido_em", DateTime(timezone=True), nullable=False),
    CheckConstraint("marco IN ('80','100')", name="ck_kordena_alerta_uso_ia_marco"),
)
