"""Migration 0076 — amplia provider_sequence do billing para BIGINT no PostgreSQL.

A Cakto gera ``provider_sequence = milissegundos_epoch * 10 + rank``
(~1,8e13, 14 dígitos), acima do limite de um INTEGER de 32 bits
(2.147.483.647). Em produção o webhook de compra aprovada falhou com
``NumericValueOutOfRange: integer out of range`` ao gravar a sequência.
O SQLite usa inteiros de 64 bits e mascarava o problema nos testes.

Amplia as três colunas que guardam essa sequência — inbox, ledger de
transações e cursor de ordenação — de INTEGER para BIGINT. Idempotente:
coluna já BIGINT (instalação nova, criada pelo ORM atualizado na 0058)
é ignorada.
"""

from __future__ import annotations

from sqlalchemy import BigInteger, inspect, text
from sqlalchemy.engine import Connection

_COLUNAS: tuple[tuple[str, str], ...] = (
    ("fm_billing_webhook_inbox_v1", "provider_sequence"),
    ("fm_billing_transactions_v1", "provider_sequence"),
    ("fm_billing_event_cursors_v1", "last_provider_sequence"),
)


def upgrade_commercial_billing_sequence_bigint_v1(
    connection: Connection,
) -> None:
    inspector = inspect(connection)
    tables = set(inspector.get_table_names())

    pendentes: list[tuple[str, str]] = []
    for table, column in _COLUNAS:
        if table not in tables:
            raise RuntimeError(f"schema billing sem tabela {table}")
        columns = {
            str(item["name"]): item for item in inspector.get_columns(table)
        }
        if column not in columns:
            raise RuntimeError(f"schema billing sem coluna {table}.{column}")
        if not isinstance(columns[column]["type"], BigInteger):
            pendentes.append((table, column))

    dialect = connection.dialect.name
    if dialect == "sqlite":
        return
    if dialect != "postgresql":
        raise RuntimeError(
            "migration 0076 suporta somente PostgreSQL no runtime comercial"
        )

    for table, column in pendentes:
        connection.execute(
            text(f"ALTER TABLE {table} ALTER COLUMN {column} TYPE BIGINT")
        )
