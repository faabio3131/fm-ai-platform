"""Tabela aditiva do registro de aceite jurídico no primeiro acesso."""

from sqlalchemy.engine import Connection

from infra.comercial.aceite_juridico_tabelas import ACEITES_JURIDICOS


def upgrade_legal_acceptances_v1(connection: Connection) -> None:
    ACEITES_JURIDICOS.create(bind=connection, checkfirst=True)
