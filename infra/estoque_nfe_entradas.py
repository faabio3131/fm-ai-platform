"""Registro auditável das entradas de estoque por NF-e (uma por chave e unidade)."""

from __future__ import annotations

from sqlalchemy import Column, DateTime, MetaData, String, Table, Text

ENTRADAS_NFE_METADATA = MetaData()

ENTRADAS_NFE_ESTOQUE = Table(
    "fm_estoque_entradas_nfe_v1",
    ENTRADAS_NFE_METADATA,
    Column("tenant_id", String(64), primary_key=True),
    Column("unidade_id", String(64), primary_key=True),
    Column("chave_acesso", String(44), primary_key=True),
    Column("fornecedor_cnpj", String(14), nullable=False),
    Column("fornecedor_nome", String(256), nullable=False),
    Column("emitida_em", DateTime(timezone=True), nullable=False),
    Column("itens_json", Text, nullable=False),
    Column("usuario_id", String(64), nullable=False),
    Column("correlation_id", String(64), nullable=False),
    Column("criada_em", DateTime(timezone=True), nullable=False),
)
