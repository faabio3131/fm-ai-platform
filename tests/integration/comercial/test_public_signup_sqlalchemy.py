from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from application.public_signup import AplicacaoPublicSignupV1, SignupVerificationError
from core.comercial.legal import active_legal_acceptance_claims
from core.comercial.signup import EstadoSignup
from core.seguranca.segredos import ReferenceSecretStore
from infra.comercial.catalogo_orm import FMCommercialPlanORM, FMCommercialPlanVersionORM
from infra.comercial.modelos_orm import CommercialAuditORM
from infra.comercial.signup_orm import FMPublicSignupIntentORM
from migrations.runner import run_migrations

KEY = "obShALmcxtf1vGcUP3xIs6mVnxov9bHzsOSQ_r9SXI4="
PASSWORD = "Senha-Segura-KCA06-123"


def _factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    run_migrations(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    with factory() as session, session.begin():
        plan = session.scalar(
            select(FMCommercialPlanORM).where(
                FMCommercialPlanORM.plan_code == "KORDENA_PLAN_A"
            )
        )
        assert plan is not None
        plan.status = "configured"
        plan.version = 2
        plan.updated_at = now
        session.add(
            FMCommercialPlanVersionORM(
                plan_version_id="kca06-trial-plan-version",
                plan_id=plan.plan_id,
                version_number=1,
                display_name="Plano fixture KCA-06",
                description=None,
                trial_eligible=True,
                marketing_badge=None,
                metadata_json={},
                status="published",
                valid_from=now - timedelta(days=1),
                valid_until=None,
                change_reason="fixture signup",
                created_by="test",
                validated_by="test",
                published_by="test",
                created_at=now,
                validated_at=now,
                published_at=now,
            )
        )
    return factory


def _app(factory, **kwargs):
    return AplicacaoPublicSignupV1(
        factory,
        secret_store=ReferenceSecretStore(mapping={"signup": KEY}),
        credential_secret_reference="mapping:signup",
        **kwargs,
    )


def _create(app, email="novo@example.com"):
    return app.criar_intencao(
        owner_name="Responsável Teste",
        owner_email=email,
        owner_password=PASSWORD,
        primary_contact_phone="+5511999999999",
        establishment_name="Restaurante Teste",
        segment="restaurante",
        terms_accepted=True,
        legal_documents=active_legal_acceptance_claims(),
        consent_json={"marketing": False},
        correlation_id="corr-kca06",
    )


def test_signup_persiste_token_hash_e_credencial_cifrada() -> None:
    factory = _factory()
    app = _app(factory)
    created = _create(app)
    with factory() as session:
        row = session.get(FMPublicSignupIntentORM, created.signup.signup_id)
        assert row is not None
        assert row.credential_ciphertext
        assert PASSWORD not in row.credential_ciphertext
        assert created.verification_token not in row.verification_token_sha256
        assert len(row.verification_token_sha256) == 64


def test_signup_persiste_trilha_juridica_versionada_e_consentimento_separado() -> None:
    factory = _factory()
    app = _app(factory)
    created = _create(app, "legal-trail@example.com")
    with factory() as session:
        rows = list(
            session.scalars(
                select(CommercialAuditORM)
                .where(
                    CommercialAuditORM.aggregate_type == "public_signup",
                    CommercialAuditORM.aggregate_id == created.signup.signup_id,
                )
                .order_by(CommercialAuditORM.timestamp.asc())
            )
        )

    legal_rows = [row for row in rows if row.action.startswith("commercial.legal.")]
    assert {row.action for row in legal_rows} == {
        "commercial.legal.accepted",
        "commercial.legal.acknowledged",
        "commercial.legal.incorporated",
    }
    assert {
        row.metadata_safe["document_type"]: row.metadata_safe["document_version"]
        for row in legal_rows
    } == {
        "terms": "1.1",
        "privacy": "1.1",
        "dpa": "1.0",
        "refund": "1.0",
        "cookies": "1.0",
    }
    assert all(len(row.metadata_safe["document_sha256"]) == 64 for row in legal_rows)
    assert all(row.timestamp is not None for row in legal_rows)

    optional = next(
        row
        for row in rows
        if row.action == "commercial.signup.optional_consent.recorded"
    )
    assert optional.metadata_safe == {"marketing": False}


def test_verificacao_provisiona_e_remove_credencial_transitoria() -> None:
    factory = _factory()
    app = _app(factory)
    created = _create(app)
    ready = app.verificar_e_provisionar(
        signup_id=created.signup.signup_id,
        verification_token=created.verification_token,
    )
    assert ready.status == EstadoSignup.READY
    assert ready.provisioning_id
    assert ready.credential_ciphertext is None
    with pytest.raises(SignupVerificationError, match="already_used"):
        app.verificar_e_provisionar(
            signup_id=created.signup.signup_id,
            verification_token=created.verification_token,
        )


def test_token_expirado_falha_fechado() -> None:
    factory = _factory()
    app = _app(factory)
    created = _create(app)
    with factory() as session, session.begin():
        row = session.get(FMPublicSignupIntentORM, created.signup.signup_id)
        assert row is not None
        row.verification_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    with pytest.raises(SignupVerificationError, match="expired"):
        app.verificar_e_provisionar(
            signup_id=created.signup.signup_id,
            verification_token=created.verification_token,
        )


def test_reenvio_rotaciona_token() -> None:
    factory = _factory()
    app = _app(factory, resend_cooldown_seconds=0)
    created = _create(app)
    resent = app.reenviar_token(signup_id=created.signup.signup_id)
    assert resent.verification_token != created.verification_token
    with pytest.raises(SignupVerificationError):
        app.verificar_e_provisionar(
            signup_id=created.signup.signup_id,
            verification_token=created.verification_token,
        )
