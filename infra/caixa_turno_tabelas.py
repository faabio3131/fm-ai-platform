"""Tabelas do caixa do turno: abertura, sangria/suprimento e fechamento conferido."""

from __future__ import annotations

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    UniqueConstraint,
)

CAIXA_METADATA = MetaData()

CAIXA_TURNOS = Table(
    "fm_caixa_turnos_v1",
    CAIXA_METADATA,
    Column("id", String(64), primary_key=True),
    Column("tenant_id", String(64), primary_key=True),
    Column("unidade_id", String(64), primary_key=True),
    Column("status", String(16), nullable=False),
    # 'aberto' enquanto o turno está aberto; NULL depois. A unique abaixo
    # garante no máximo um turno aberto por tenant/unidade (NULLs não colidem).
    Column("chave_aberto", String(16), nullable=True),
    Column("fundo_troco", Numeric(14, 2), nullable=False),
    Column("aberto_em", DateTime(timezone=True), nullable=False),
    Column("aberto_por", String(64), nullable=False),
    Column("fechado_em", DateTime(timezone=True), nullable=True),
    Column("fechado_por", String(64), nullable=True),
    Column("dinheiro_vendas_fechamento", Numeric(14, 2), nullable=True),
    Column("esperado_fechamento", Numeric(14, 2), nullable=True),
    Column("contado_fechamento", Numeric(14, 2), nullable=True),
    Column("diferenca_fechamento", Numeric(14, 2), nullable=True),
    Column("observacao_fechamento", String(500), nullable=True),
    Column("idempotency_key_abertura", String(128), nullable=False),
    Column("versao", Integer, nullable=False),
    UniqueConstraint("tenant_id", "unidade_id", "chave_aberto", name="uq_caixa_turno_aberto"),
    UniqueConstraint(
        "tenant_id", "unidade_id", "idempotency_key_abertura", name="uq_caixa_turno_abertura_idem"
    ),
    CheckConstraint("status IN ('aberto', 'fechado')", name="ck_caixa_turno_status"),
    CheckConstraint("fundo_troco >= 0", name="ck_caixa_turno_fundo"),
    Index("ix_caixa_turno_escopo_abertura", "tenant_id", "unidade_id", "aberto_em"),
)

CAIXA_MOVIMENTOS = Table(
    "fm_caixa_movimentos_v1",
    CAIXA_METADATA,
    Column("id", String(64), primary_key=True),
    Column("tenant_id", String(64), primary_key=True),
    Column("unidade_id", String(64), primary_key=True),
    Column("turno_id", String(64), nullable=False),
    Column("tipo", String(16), nullable=False),
    Column("valor", Numeric(14, 2), nullable=False),
    Column("motivo", String(240), nullable=False),
    Column("usuario_id", String(64), nullable=False),
    Column("correlation_id", String(64), nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["turno_id", "tenant_id", "unidade_id"],
        [
            "fm_caixa_turnos_v1.id",
            "fm_caixa_turnos_v1.tenant_id",
            "fm_caixa_turnos_v1.unidade_id",
        ],
        ondelete="RESTRICT",
    ),
    UniqueConstraint("tenant_id", "unidade_id", "idempotency_key", name="uq_caixa_movimento_idem"),
    CheckConstraint("tipo IN ('sangria', 'suprimento')", name="ck_caixa_movimento_tipo"),
    CheckConstraint("valor > 0", name="ck_caixa_movimento_valor"),
    Index("ix_caixa_movimento_turno", "tenant_id", "unidade_id", "turno_id"),
)
