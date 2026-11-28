"""Tabela aditiva para entradas de estoque por NF-e (idempotência e auditoria)."""

from sqlalchemy.engine import Connection

from infra.estoque_nfe_entradas import ENTRADAS_NFE_ESTOQUE


def upgrade_stock_nfe_entries_v1(connection: Connection) -> None:
    ENTRADAS_NFE_ESTOQUE.create(bind=connection, checkfirst=True)
