"""Compra na Cakto → assinatura do Kordena, pelo pipeline KCA-10 real."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from application.commercial_billing import BillingProviderAdapterRegistryV1
from application.commercial_billing_events import AplicacaoBillingEventsV1
from application.commercial_entitlement import AplicacaoEntitlementComercialV1
from application.commercial_external_purchase import AplicacaoCompraExternaV1
from core.comercial.billing import BillingCallContext, CheckoutRequest
from core.comercial.billing_config import (
    BillingConnectionTestStatus,
    BillingEnvironment,
    BillingProviderAccountStatus,
)
from core.comercial.billing_events import BillingWebhookInboxStatus
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.segredos import ReferenceSecretStore, SecretValue
from infra.comercial.billing_config_orm import FMBillingProviderAccountORM
from infra.comercial.billing_events_orm import FMBillingSubscriptionBindingORM
from infra.comercial.billing_payload_crypto import BillingWebhookPayloadCipher
from infra.comercial.cakto_kordena import (
    OFERTAS_KORDENA_CAKTO_2026_12,
    CaktoKordenaBillingProvider,
)
from infra.comercial.catalogo_orm import (
    FMCommercialPlanORM,
    FMCommercialPlanVersionORM,
    FMCommercialPriceORM,
)
from infra.comercial.modelos_orm import (
    CommercialAuditORM,
    FMCustomerORM,
    FMProductAccountORM,
)
from infra.comercial.subscription_orm import FMCommercialSubscriptionORM
from migrations.runner import run_migrations

SECRET = "segredo-webhook-cakto"
ACCOUNT_ID = "cakto-producao"
SUB_ID = "assinatura-cakto-1"
EMAIL = "dono@restaurante.com"
ESSENCIAL = OFERTAS_KORDENA_CAKTO_2026_12[0]
PROFISSIONAL = OFERTAS_KORDENA_CAKTO_2026_12[2]
CREATED = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
PLAN_VERSION = "52027e5d-71c6-4f50-93d6-f7012230b8e4"


class _Dispatcher:
    def __init__(self, *, fail: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail = fail

    def send_purchase_access(self, *, email: str, token: str) -> None:
        if self.fail:
            raise RuntimeError("smtp_down")
        self.sent.append((email, token))


class _Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> float:
        return self.now.timestamp()


def _context() -> ContextoExecucao:
    return ContextoExecucao.sistema(
        identidade="cakto-test",
        motivo="Cakto integration test",
        tenant_id="fm-commercial-platform",
        unidade_id="billing",
        correlation_id="corr-cakto",
        solicitado_em=datetime.now(UTC),
    )


def _infra(*, dispatcher: _Dispatcher | None = None, direct: bool = False):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    run_migrations(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    clock = _Clock()
    provider = CaktoKordenaBillingProvider(clock=clock)
    registry = BillingProviderAdapterRegistryV1((provider,))
    store = ReferenceSecretStore(mapping={"cakto": SECRET})
    with factory() as session, session.begin():
        plan = session.scalar(
            select(FMCommercialPlanORM).where(
                FMCommercialPlanORM.plan_code == ESSENCIAL.plan_code
            )
        )
        assert plan is not None
        plan.status = "configured"
        plan.version = 2
        plan.updated_at = CREATED
        session.add(
            FMCommercialPlanVersionORM(
                plan_version_id=PLAN_VERSION,
                plan_id=plan.plan_id,
                version_number=1,
                display_name="Essencial",
                description=None,
                trial_eligible=True,
                marketing_badge=None,
                metadata_json={"test_only": True},
                status="published",
                valid_from=CREATED - timedelta(days=1),
                valid_until=None,
                change_reason="fixture cakto",
                created_by="test",
                validated_by="test",
                published_by="test",
                created_at=CREATED,
                validated_at=CREATED,
                published_at=CREATED,
            )
        )
        session.add(
            FMCommercialPriceORM(
                price_id=ESSENCIAL.price_id,
                plan_version_id=PLAN_VERSION,
                revision=1,
                currency="BRL",
                billing_period="MONTHLY",
                amount=Decimal("199.00"),
                change_policy="new_customers_only",
                status="published",
                valid_from=CREATED - timedelta(days=1),
                valid_until=None,
                change_reason="fixture cakto",
                created_by="test",
                validated_by="test",
                published_by="test",
                created_at=CREATED,
                validated_at=CREATED,
                published_at=CREATED,
            )
        )
    with factory() as session, session.begin():
        session.add(
            FMBillingProviderAccountORM(
                provider_account_id=ACCOUNT_ID,
                provider_code="CAKTO",
                display_name="Cakto",
                legal_entity_ref=None,
                environment=BillingEnvironment.PRODUCTION.value,
                status=BillingProviderAccountStatus.ACTIVE.value,
                credential_secret_reference="mapping:cakto",
                supported_payment_methods=["pix", "card"],
                supports_recurring=True,
                supports_webhooks=True,
                priority=10,
                last_tested_at=CREATED,
                last_test_status=BillingConnectionTestStatus.PASS.value,
                correlation_id="corr",
                created_by="test",
                updated_by="test",
                version=1,
                created_at=CREATED,
                updated_at=CREATED,
            )
        )
        session.add(
            FMCustomerORM(
                fm_customer_id="cliente-1",
                customer_code="CAKTO1",
                display_name="Restaurante",
                legal_name=None,
                status="active",
                account_class="paid",
                primary_contact_email=EMAIL,
                primary_contact_phone=None,
                created_by="test",
                updated_by="test",
                version=1,
                created_at=CREATED,
                updated_at=CREATED,
            )
        )
        session.add(
            FMProductAccountORM(
                product_account_id="conta-1",
                fm_customer_id="cliente-1",
                product_code="KORDENA",
                product_tenant_id="tenant-1",
                status="active",
                created_by="test",
                updated_by="test",
                version=1,
                created_at=CREATED,
                updated_at=CREATED,
                activated_at=CREATED,
                suspended_at=None,
                closed_at=None,
            )
        )
        session.add(
            FMCommercialSubscriptionORM(
                subscription_id=SUB_ID,
                fm_customer_id="cliente-1",
                product_account_id="conta-1",
                tenant_id="tenant-1",
                plan_code=ESSENCIAL.plan_code,
                plan_version_id=PLAN_VERSION,
                price_id=ESSENCIAL.price_id,
                currency="BRL",
                billing_period="monthly",
                contracted_amount=Decimal("199.00"),
                status="pending",
                current_period_start=None,
                current_period_end=None,
                cancel_at_period_end=False,
                canceled_at=None,
                activated_at=None,
                suspended_at=None,
                version=1,
                correlation_id="corr",
                created_at=CREATED,
                updated_at=CREATED,
            )
        )
    app = AplicacaoBillingEventsV1(
        factory,
        adapter_registry=registry,
        fallback_secret_store=store,
        payload_cipher=BillingWebhookPayloadCipher(
            master_key=Fernet.generate_key().decode("ascii")
        ),
        max_attempts=2,
        retry_base_seconds=1,
        external_purchase=(
            AplicacaoCompraExternaV1(factory, access_dispatcher=dispatcher)
            if direct
            else None
        ),
    )
    checkout = provider.create_checkout(
        request=CheckoutRequest(
            fm_customer_id="cliente-1",
            product_account_id="conta-1",
            price_id=ESSENCIAL.price_id,
            success_url="https://app/ok",
            cancel_url="https://app/cancel",
            subscription_id=SUB_ID,
            contact_email=EMAIL,
        ),
        context=BillingCallContext(
            idempotency_key="checkout", correlation_id="c", timeout_seconds=5.0
        ),
        credential=SecretValue(SECRET),
    )
    app.registrar_subscription_binding(
        contexto=_context(),
        provider_account_id=ACCOUNT_ID,
        subscription_id=SUB_ID,
        external_subscription_ref=checkout.external_subscription_ref or "",
        external_customer_ref=checkout.external_customer_ref,
    )
    return factory, app, clock


def _send(app, clock, event: str, *, when: datetime, order_id: str, **overrides):
    order = {
        "id": order_id,
        "refId": order_id.upper(),
        "status": "paid",
        "amount": 199.0,
        "paymentMethod": "pix",
        "customer": {"name": "Dono", "email": overrides.pop("email", "Dono@Restaurante.com")},
        "product": {"id": overrides.pop("product_id", ESSENCIAL.cakto_product_id)},
        "subscription": {"status": "active"},
        "createdAt": when.isoformat(),
        "paidAt": when.isoformat(),
    }
    order.update(overrides)
    body = json.dumps({"secret": SECRET, "event": event, "data": order}).encode()
    ts = str(int(clock()))
    signature = hmac.new(SECRET.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return app.receber_webhook(
        contexto=_context(),
        provider_account_id=ACCOUNT_ID,
        payload=body,
        headers={"x-cakto-timestamp": ts, "x-cakto-signature": f"v1={signature}"},
    )


def _subscription(factory) -> FMCommercialSubscriptionORM:
    with factory() as session:
        row = session.scalar(
            select(FMCommercialSubscriptionORM).where(
                FMCommercialSubscriptionORM.subscription_id == SUB_ID
            )
        )
        assert row is not None
        return row


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def test_compra_aprovada_ativa_a_assinatura_e_reenvio_nao_duplica() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=5)
    inbox = _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    assert inbox.status == BillingWebhookInboxStatus.PROCESSED.value, inbox.last_error_code
    sub = _subscription(factory)
    assert sub.status == "active"
    assert _aware(sub.current_period_end) > datetime.now(UTC) + timedelta(days=27)

    again = _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    assert again.status == BillingWebhookInboxStatus.PROCESSED.value
    assert _subscription(factory).version == sub.version


def test_renovacao_antecipada_estende_do_fim_do_periodo_atual() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=5)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    end_before = _aware(_subscription(factory).current_period_end)

    early = paid + timedelta(minutes=1)
    inbox = _send(app, clock, "subscription_renewed", when=early, order_id="ordem-2")
    assert inbox.status == BillingWebhookInboxStatus.PROCESSED.value, inbox.last_error_code
    sub = _subscription(factory)
    assert sub.status == "active"
    assert _aware(sub.current_period_start) == end_before
    assert _aware(sub.current_period_end) > end_before + timedelta(days=27)


def test_atraso_e_renovacao_paga_voltam_para_ativa() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=10)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    late = _send(
        app,
        clock,
        "subscription_late",
        when=paid + timedelta(minutes=1),
        order_id="ordem-2",
        due_date=(paid + timedelta(minutes=1)).isoformat(),
    )
    assert late.status == BillingWebhookInboxStatus.PROCESSED.value, late.last_error_code
    antes = _subscription(factory)
    assert antes.status == "past_due"

    renewed = _send(
        app,
        clock,
        "subscription_renewed",
        when=paid + timedelta(minutes=2),
        order_id="ordem-3",
    )
    assert renewed.status == BillingWebhookInboxStatus.PROCESSED.value, renewed.last_error_code
    depois = _subscription(factory)
    assert depois.status == "active"
    assert depois.version == antes.version + 1
    assert depois.current_period_end > antes.current_period_end


def test_renovacao_bloqueada_nao_reativa_assinatura() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=10)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    atraso = paid + timedelta(minutes=1)
    late = _send(
        app, clock, "subscription_late", when=atraso, order_id="ordem-2",
        due_date=atraso.isoformat(),
    )
    assert late.status == BillingWebhookInboxStatus.PROCESSED.value
    with factory.begin() as session:
        row = session.scalar(
            select(FMCommercialSubscriptionORM).where(
                FMCommercialSubscriptionORM.subscription_id == SUB_ID
            )
        )
        assert row is not None
        row.cancel_at_period_end = True

    antes = _subscription(factory)
    assert antes.status == "past_due"
    event = _send(
        app, clock, "subscription_renewed",
        when=paid + timedelta(minutes=2), order_id="ordem-3",
    )
    assert event.status != BillingWebhookInboxStatus.PROCESSED.value
    depois = _subscription(factory)
    assert depois.status == "past_due"
    assert depois.version == antes.version
    assert depois.current_period_end == antes.current_period_end


def test_reembolso_cancela_a_assinatura() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=5)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    refund = _send(
        app,
        clock,
        "refund",
        when=paid,
        order_id="ordem-1",
        refundedAt=(paid + timedelta(minutes=2)).isoformat(),
        status="refunded",
    )
    assert refund.status == BillingWebhookInboxStatus.PROCESSED.value, refund.last_error_code
    assert _subscription(factory).status == "canceled"


def test_cancelamento_na_cakto_mantem_acesso_ate_o_fim_do_ciclo() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=5)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    end_before = _aware(_subscription(factory).current_period_end)
    canceled = _send(
        app,
        clock,
        "subscription_canceled",
        when=paid,
        order_id="ordem-1",
        canceledAt=(paid + timedelta(minutes=3)).isoformat(),
    )
    assert canceled.status == BillingWebhookInboxStatus.PROCESSED.value, canceled.last_error_code
    sub = _subscription(factory)
    assert sub.status == "active"
    assert sub.cancel_at_period_end is True
    assert _aware(sub.current_period_end) == end_before

    entitlement = AplicacaoEntitlementComercialV1(factory)
    agora = entitlement.avaliar_local(tenant_id="tenant-1", product_account_id="conta-1")
    assert agora.allowed
    depois_do_ciclo = entitlement.avaliar_local(
        tenant_id="tenant-1",
        product_account_id="conta-1",
        agora=end_before + timedelta(minutes=10),
    )
    assert not depois_do_ciclo.allowed

    # Reembolso depois do cancelamento corta o acesso na hora.
    refund = _send(
        app,
        clock,
        "refund",
        when=paid,
        order_id="ordem-1",
        refundedAt=(paid + timedelta(minutes=4)).isoformat(),
        status="refunded",
    )
    assert refund.status == BillingWebhookInboxStatus.PROCESSED.value, refund.last_error_code
    assert _subscription(factory).status == "canceled"
    assert not entitlement.avaliar_local(
        tenant_id="tenant-1", product_account_id="conta-1"
    ).allowed


def test_primeiro_periodo_tem_um_dia_de_folga_para_a_renovacao() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=5)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    sub = _subscription(factory)
    days = (_aware(sub.current_period_end) - _aware(sub.current_period_start)).days
    assert days in {29, 30, 31, 32}
    assert _aware(sub.current_period_end) - _aware(sub.current_period_start) > timedelta(days=28, hours=23)


def test_sem_compra_direta_ligada_outro_plano_ou_email_vai_para_revisao() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=5)
    other_plan = _send(
        app,
        clock,
        "purchase_approved",
        when=paid,
        order_id="ordem-x",
        product_id=PROFISSIONAL.cakto_product_id,
    )
    other_email = _send(
        app,
        clock,
        "purchase_approved",
        when=paid,
        order_id="ordem-y",
        email="outra@pessoa.com",
    )
    for inbox in (other_plan, other_email):
        assert inbox.status in {
            BillingWebhookInboxStatus.FAILED_RETRYABLE.value,
            BillingWebhookInboxStatus.DEAD_LETTER.value,
        }
        assert "binding" in (inbox.last_error_code or "")
    assert _subscription(factory).status == "pending"


def test_assinatura_forjada_e_rejeitada_sem_efeito() -> None:
    factory, app, _clock = _infra()
    body = json.dumps(
        {
            "secret": "forjado",
            "event": "purchase_approved",
            "data": {
                "id": "ordem-f",
                "customer": {"email": EMAIL},
                "product": {"id": ESSENCIAL.cakto_product_id},
                "paidAt": datetime.now(UTC).isoformat(),
            },
        }
    ).encode()
    inbox = app.receber_webhook(
        contexto=_context(),
        provider_account_id=ACCOUNT_ID,
        payload=body,
        headers={},
    )
    assert inbox.status == BillingWebhookInboxStatus.REJECTED.value
    assert _subscription(factory).status == "pending"


NOVO_EMAIL = "novo@cliente.com"


def _binding_ref(factory, subscription_id: str) -> list[str]:
    with factory() as session:
        return list(
            session.scalars(
                select(FMBillingSubscriptionBindingORM.external_subscription_ref).where(
                    FMBillingSubscriptionBindingORM.subscription_id == subscription_id
                )
            ).all()
        )


def _subscription_by_email(factory, email: str) -> FMCommercialSubscriptionORM:
    with factory() as session:
        customer = session.scalar(
            select(FMCustomerORM).where(FMCustomerORM.primary_contact_email == email)
        )
        assert customer is not None, "conta não criada"
        row = session.scalar(
            select(FMCommercialSubscriptionORM).where(
                FMCommercialSubscriptionORM.fm_customer_id == customer.fm_customer_id
            )
        )
        assert row is not None
        return row


def _audits(factory, action: str) -> int:
    with factory() as session:
        return len(
            session.scalars(
                select(CommercialAuditORM).where(CommercialAuditORM.action == action)
            ).all()
        )


def test_compra_direta_sem_conta_cria_conta_ativa_e_manda_acesso_uma_vez() -> None:
    dispatcher = _Dispatcher()
    factory, app, clock = _infra(dispatcher=dispatcher, direct=True)
    paid = datetime.now(UTC) - timedelta(minutes=5)
    inbox = _send(
        app,
        clock,
        "purchase_approved",
        when=paid,
        order_id="ordem-nova",
        email="Novo@Cliente.com",
        customer={"name": "Cantina Nova", "email": "Novo@Cliente.com", "phone": "11999990000"},
    )
    assert inbox.status == BillingWebhookInboxStatus.PROCESSED.value, inbox.last_error_code
    sub = _subscription_by_email(factory, NOVO_EMAIL)
    assert sub.status == "active"
    assert sub.plan_code == ESSENCIAL.plan_code
    assert sub.price_id == ESSENCIAL.price_id
    assert _binding_ref(factory, sub.subscription_id)
    assert [email for email, _ in dispatcher.sent] == [NOVO_EMAIL]
    assert dispatcher.sent[0][1]

    again = _send(
        app,
        clock,
        "purchase_approved",
        when=paid,
        order_id="ordem-nova",
        email="Novo@Cliente.com",
        customer={"name": "Cantina Nova", "email": "Novo@Cliente.com", "phone": "11999990000"},
    )
    assert again.status == BillingWebhookInboxStatus.PROCESSED.value
    assert len(dispatcher.sent) == 1
    assert _subscription_by_email(factory, NOVO_EMAIL).version == sub.version
    # A compra existente do outro cliente segue intacta.
    assert _subscription(factory).status == "pending"


def test_compra_direta_renova_e_cancela_pela_mesma_assinatura() -> None:
    factory, app, clock = _infra(dispatcher=_Dispatcher(), direct=True)
    paid = datetime.now(UTC) - timedelta(minutes=10)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-nova", email=NOVO_EMAIL)
    first = _subscription_by_email(factory, NOVO_EMAIL)
    renewed = _send(
        app,
        clock,
        "subscription_renewed",
        when=paid + timedelta(minutes=1),
        order_id="ordem-renova",
        email=NOVO_EMAIL,
    )
    assert renewed.status == BillingWebhookInboxStatus.PROCESSED.value, renewed.last_error_code
    assert _aware(_subscription_by_email(factory, NOVO_EMAIL).current_period_end) > _aware(
        first.current_period_end
    )
    canceled = _send(
        app,
        clock,
        "subscription_canceled",
        when=paid,
        order_id="ordem-nova",
        email=NOVO_EMAIL,
        canceledAt=(paid + timedelta(minutes=2)).isoformat(),
    )
    assert canceled.status == BillingWebhookInboxStatus.PROCESSED.value, canceled.last_error_code
    sub = _subscription_by_email(factory, NOVO_EMAIL)
    assert sub.status == "active"
    assert sub.cancel_at_period_end is True


def test_segunda_compra_do_mesmo_email_com_plano_ativo_vai_para_revisao() -> None:
    dispatcher = _Dispatcher()
    factory, app, clock = _infra(dispatcher=dispatcher, direct=True)
    paid = datetime.now(UTC) - timedelta(minutes=5)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-nova", email=NOVO_EMAIL)
    before = _subscription_by_email(factory, NOVO_EMAIL)
    other = _send(
        app,
        clock,
        "purchase_approved",
        when=paid + timedelta(minutes=1),
        order_id="ordem-outra",
        email=NOVO_EMAIL,
        product_id=PROFISSIONAL.cakto_product_id,
    )
    assert other.status == BillingWebhookInboxStatus.DEAD_LETTER.value
    after = _subscription_by_email(factory, NOVO_EMAIL)
    assert after.version == before.version
    assert after.plan_code == ESSENCIAL.plan_code
    assert len(dispatcher.sent) == 1


def test_falha_no_email_nao_desfaz_a_compra() -> None:
    factory, app, clock = _infra(dispatcher=_Dispatcher(fail=True), direct=True)
    paid = datetime.now(UTC) - timedelta(minutes=5)
    inbox = _send(app, clock, "purchase_approved", when=paid, order_id="ordem-nova", email=NOVO_EMAIL)
    assert inbox.status == BillingWebhookInboxStatus.PROCESSED.value, inbox.last_error_code
    assert _subscription_by_email(factory, NOVO_EMAIL).status == "active"
    assert _audits(factory, "commercial.external_purchase.access_email_failed") == 1


def test_renovacao_sem_vinculo_nao_cria_conta() -> None:
    dispatcher = _Dispatcher()
    factory, app, clock = _infra(dispatcher=dispatcher, direct=True)
    inbox = _send(
        app,
        clock,
        "subscription_renewed",
        when=datetime.now(UTC) - timedelta(minutes=5),
        order_id="ordem-solta",
        email=NOVO_EMAIL,
    )
    assert inbox.status in {
        BillingWebhookInboxStatus.FAILED_RETRYABLE.value,
        BillingWebhookInboxStatus.DEAD_LETTER.value,
    }
    assert "binding" in (inbox.last_error_code or "")
    assert dispatcher.sent == []
    with factory() as session:
        assert (
            session.scalar(
                select(FMCustomerORM).where(FMCustomerORM.primary_contact_email == NOVO_EMAIL)
            )
            is None
        )


def _estado(factory) -> tuple[str, datetime, datetime, int]:
    sub = _subscription(factory)
    return (
        sub.status,
        _aware(sub.current_period_start),
        _aware(sub.current_period_end),
        sub.version,
    )


def test_renovacao_aceita_avanca_uma_vez_mesmo_com_reenvio() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=5)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    _, _, fim_antes, versao_antes = _estado(factory)

    renovada = paid + timedelta(minutes=1)
    primeira = _send(
        app, clock, "subscription_renewed", when=renovada, order_id="ordem-2"
    )
    assert primeira.status == BillingWebhookInboxStatus.PROCESSED.value, (
        primeira.last_error_code
    )
    depois = _estado(factory)
    assert depois[0] == "active"
    assert depois[1] == fim_antes
    assert depois[3] == versao_antes + 1

    reenvio = _send(
        app, clock, "subscription_renewed", when=renovada, order_id="ordem-2"
    )
    assert reenvio.status == BillingWebhookInboxStatus.PROCESSED.value
    assert _estado(factory) == depois
    assert _audits(factory, "commercial.subscription.renewed") == 1


def test_renovacao_rejeitada_depois_do_reembolso_nao_muda_nada() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=5)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    refund = _send(
        app,
        clock,
        "refund",
        when=paid,
        order_id="ordem-1",
        refundedAt=(paid + timedelta(minutes=1)).isoformat(),
        status="refunded",
    )
    assert refund.status == BillingWebhookInboxStatus.PROCESSED.value
    antes = _estado(factory)
    assert antes[0] == "canceled"

    renovada = _send(
        app,
        clock,
        "subscription_renewed",
        when=paid + timedelta(minutes=2),
        order_id="ordem-2",
    )
    assert renovada.status != BillingWebhookInboxStatus.PROCESSED.value
    assert _estado(factory) == antes
    assert _audits(factory, "commercial.subscription.renewed") == 0


def test_chargeback_corta_o_acesso_na_hora() -> None:
    factory, app, clock = _infra()
    paid = datetime.now(UTC) - timedelta(minutes=5)
    _send(app, clock, "purchase_approved", when=paid, order_id="ordem-1")
    entitlement = AplicacaoEntitlementComercialV1(factory)
    assert entitlement.avaliar_local(
        tenant_id="tenant-1", product_account_id="conta-1"
    ).allowed

    chargeback = _send(
        app,
        clock,
        "chargeback",
        when=paid,
        order_id="ordem-1",
        chargedbackAt=(paid + timedelta(minutes=2)).isoformat(),
        status="chargedback",
    )
    assert chargeback.status == BillingWebhookInboxStatus.PROCESSED.value, (
        chargeback.last_error_code
    )
    assert _subscription(factory).status == "canceled"
    assert not entitlement.avaliar_local(
        tenant_id="tenant-1", product_account_id="conta-1"
    ).allowed
