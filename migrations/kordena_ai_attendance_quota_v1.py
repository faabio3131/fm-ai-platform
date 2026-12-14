"""Tabelas aditivas da cota de atendimentos de IA do plano Kordena."""

from sqlalchemy.engine import Connection

from infra.kordena_uso_ia_tabelas import ALERTAS_USO_IA, ATENDIMENTOS_IA


def upgrade_kordena_ai_attendance_quota_v1(connection: Connection) -> None:
    ATENDIMENTOS_IA.create(bind=connection, checkfirst=True)
    ALERTAS_USO_IA.create(bind=connection, checkfirst=True)
