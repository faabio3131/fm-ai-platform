"""Migration 0077: trial de 15 dias sem encurtar trials existentes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, insert, select
from sqlalchemy.orm import Session

from infra.comercial.trial_orm import (
    FMCommercialTrialORM,
    FMCommercialTrialPolicyORM,
    TrialBase,
)
from infra.comercial.trial_sqlalchemy import RepositorioTrialComercialSQLAlchemy
from migrations.commercial_trial_15d_v1 import upgrade_commercial_trial_15d_v1

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_STARTED = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def test_0077_nova_politica_15d_sem_tocar_trial_existente() -> None:
    engine = create_engine("sqlite:///:memory:")
    TrialBase.metadata.create_all(engine)
    policies = FMCommercialTrialPolicyORM.__table__
    trials = FMCommercialTrialORM.__table__
    with engine.begin() as connection:
        connection.execute(
            insert(policies).values(
                policy_version="KORDENA_TRIAL_30D_V1",
                duration_days=30,
                active=True,
                effective_from=_EPOCH,
                created_at=_EPOCH,
            )
        )
        connection.execute(
            insert(trials).values(
                trial_id="trial-existente",
                fm_customer_id="customer-1",
                product_account_id="account-1",
                tenant_id="tenant-1",
                plan_code="ESSENCIAL",
                plan_version_id="plan-version-1",
                status="active",
                policy_version="KORDENA_TRIAL_30D_V1",
                duration_days=30,
                started_at=_STARTED,
                ends_at=_STARTED + timedelta(days=30),
                version=2,
                correlation_id="corr-1",
                created_at=_STARTED,
                updated_at=_STARTED,
            )
        )
        upgrade_commercial_trial_15d_v1(connection)
        # Idempotente: segunda execução não duplica nem falha.
        upgrade_commercial_trial_15d_v1(connection)

    with Session(engine) as session:
        policy = RepositorioTrialComercialSQLAlchemy(session).politica_efetiva(
            instante=datetime(2026, 12, 16, tzinfo=timezone.utc)
        )
        assert policy is not None
        assert policy.policy_version == "KORDENA_TRIAL_15D_V1"
        assert policy.duration_days == 15

        existing = session.execute(
            select(trials).where(trials.c.trial_id == "trial-existente")
        ).mappings().one()
        assert existing["duration_days"] == 30
        assert existing["ends_at"].replace(tzinfo=timezone.utc) == (
            _STARTED + timedelta(days=30)
        )
