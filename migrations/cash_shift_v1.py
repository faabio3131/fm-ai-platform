"""Tabelas aditivas do caixa do turno (abertura, sangria/suprimento, fechamento)."""

from sqlalchemy.engine import Connection

from infra.caixa_turno_tabelas import CAIXA_MOVIMENTOS, CAIXA_TURNOS


def upgrade_cash_shift_v1(connection: Connection) -> None:
    CAIXA_TURNOS.create(bind=connection, checkfirst=True)
    CAIXA_MOVIMENTOS.create(bind=connection, checkfirst=True)
