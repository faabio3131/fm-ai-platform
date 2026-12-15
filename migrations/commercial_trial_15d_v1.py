"""Migration 0077 — trial de 15 dias (decisão do proprietário, 15/12/2026).

O site anuncia 15 dias grátis; a política vigente no banco era
``KORDENA_TRIAL_30D_V1`` (30 dias, semeada pela 0055). Insere a nova
política ``KORDENA_TRIAL_15D_V1`` ativa com vigência a partir de
15/12/2026 — ``politica_efetiva`` escolhe a ativa com maior
``effective_from`` já vencido, então novos trials nascem com 15 dias.

Trials existentes não são tocados: ``duration_days``/``ends_at`` já
gravados em ``fm_commercial_trials_v1`` permanecem como contratados.
Idempotente: se a política já existe (instalação nova, semeada pela
0055 com as constantes atualizadas), nada faz.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import insert, select
from sqlalchemy.engine import Connection

from core.comercial.trial import TRIAL_DURATION_DAYS, TRIAL_POLICY_VERSION
from infra.comercial.trial_orm import FMCommercialTrialPolicyORM

_EFFECTIVE_FROM = datetime(2026, 12, 15, tzinfo=timezone.utc)


def upgrade_commercial_trial_15d_v1(connection: Connection) -> None:
    table = FMCommercialTrialPolicyORM.__table__
    existing = connection.execute(
        select(table.c.policy_version).where(
            table.c.policy_version == TRIAL_POLICY_VERSION
        )
    ).scalar_one_or_none()
    if existing is None:
        connection.execute(
            insert(table).values(
                policy_version=TRIAL_POLICY_VERSION,
                duration_days=TRIAL_DURATION_DAYS,
                active=True,
                effective_from=_EFFECTIVE_FROM,
                created_at=_EFFECTIVE_FROM,
            )
        )
