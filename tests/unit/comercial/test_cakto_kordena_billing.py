from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from core.comercial.billing import (
    BillingCallContext,
    BillingValidationError,
    BillingWebhookInvalid,
    CheckoutRequest,
    WebhookVerificationResult,
)
from core.comercial.billing_events import BillingCanonicalEventType
from core.seguranca.segredos import SecretValue
from infra.comercial.cakto_kordena import (
    OFERTAS_KORDENA_CAKTO_2026_12,
    CaktoKordenaBillingProvider,
    carregar_ofertas_cakto,
    referencia_assinatura_cakto,
)

SECRET = "segredo-webhook-teste"
NOW_TS = 1_765_700_000  # 14/12/2025-ish, só precisa ser estável
CTX = BillingCallContext(idempotency_key="k", correlation_id="c", timeout_seconds=5.0)
ESSENCIAL_MENSAL = OFERTAS_KORDENA_CAKTO_2026_12[0]
REDE_ANUAL = OFERTAS_KORDENA_CAKTO_2026_12[7]


def _provider() -> CaktoKordenaBillingProvider:
    return CaktoKordenaBillingProvider(clock=lambda: float(NOW_TS))


def _cred(value: str = SECRET) -> SecretValue:
    return SecretValue(value)


def _body(
    event: str = "purchase_approved",
    *,
    product_id: str = ESSENCIAL_MENSAL.cakto_product_id,
    email: str = "Dono@Restaurante.com",
    order_id: str = "ordem-1",
    secret: str = SECRET,
    extra: dict | None = None,
    as_array: bool = False,
) -> bytes:
    order = {
        "id": order_id,
        "refId": "4852F91",
        "status": "paid",
        "amount": 199.0,
        "paymentMethod": "pix",
        "customer": {"name": "Dono", "email": email},
        "product": {"id": product_id},
        "offer": {"id": "x"},
        "subscription": {"status": "active"},
        "createdAt": "2026-12-14T15:00:00Z",
        "paidAt": "2026-12-14T15:01:00Z",
        "refundedAt": None,
        "canceledAt": None,
    }
    order.update(extra or {})
    return json.dumps(
        {"secret": secret, "event": event, "data": [order] if as_array else order}
    ).encode("utf-8")


def _signed_headers(body: bytes, *, ts: int = NOW_TS, secret: str = SECRET) -> dict[str, str]:
    digest = hmac.new(
        secret.encode(), str(ts).encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    return {"X-Cakto-Timestamp": str(ts), "X-Cakto-Signature": f"v1={digest}"}


def test_oito_ofertas_cobrem_quatro_planos_mensal_e_anual() -> None:
    ofertas = carregar_ofertas_cakto({})
    assert len(ofertas) == 8
    assert {o.plan_code for o in ofertas} == {
        "KORDENA_PLAN_A",
        "KORDENA_PLAN_B",
        "KORDENA_PLAN_C",
        "KORDENA_PLAN_D",
    }
    assert sorted(o.period_months for o in ofertas) == [1, 1, 1, 1, 12, 12, 12, 12]
    assert len({o.price_id for o in ofertas}) == 8
    assert len({o.cakto_product_id for o in ofertas}) == 8


def test_ofertas_podem_vir_do_ambiente_e_rejeitam_link_fora_da_cakto() -> None:
    env = {
        "FM_KORDENA_CAKTO_OFFERS_JSON": json.dumps(
            [
                {
                    "cakto_product_id": "p1",
                    "offer_code": "abc",
                    "price_id": "price-1",
                    "plan_code": "KORDENA_PLAN_A",
                    "period_months": 1,
                    "checkout_url": "https://pay.cakto.com.br/abc",
                }
            ]
        )
    }
    assert carregar_ofertas_cakto(env)[0].price_id == "price-1"
    env_ruim = {
        "FM_KORDENA_CAKTO_OFFERS_JSON": json.dumps(
            [
                {
                    "cakto_product_id": "p1",
                    "offer_code": "abc",
                    "price_id": "price-1",
                    "plan_code": "KORDENA_PLAN_A",
                    "period_months": 1,
                    "checkout_url": "https://evil.example/abc",
                }
            ]
        )
    }
    with pytest.raises(BillingValidationError):
        carregar_ofertas_cakto(env_ruim)


def test_checkout_aponta_para_oferta_do_preco_com_email_e_referencia() -> None:
    result = _provider().create_checkout(
        request=CheckoutRequest(
            fm_customer_id="cust",
            product_account_id="acc",
            price_id=ESSENCIAL_MENSAL.price_id,
            success_url="https://app/ok",
            cancel_url="https://app/cancel",
            subscription_id="sub-1",
            contact_email="dono@restaurante.com",
        ),
        context=CTX,
        credential=_cred(),
    )
    parts = urlsplit(result.checkout_url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == ESSENCIAL_MENSAL.checkout_url
    query = parse_qs(parts.query)
    assert query["email"] == ["dono@restaurante.com"]
    assert query["sck"] == ["sub-1"]
    assert result.external_subscription_ref == referencia_assinatura_cakto(
        price_id=ESSENCIAL_MENSAL.price_id, email="DONO@restaurante.com "
    )
    assert "dono@restaurante.com" not in result.external_subscription_ref


def test_checkout_de_preco_sem_oferta_falha_fechado() -> None:
    with pytest.raises(BillingValidationError):
        _provider().create_checkout(
            request=CheckoutRequest(
                fm_customer_id="cust",
                product_account_id="acc",
                price_id="preco-desconhecido",
                success_url="https://app/ok",
                cancel_url="https://app/cancel",
                contact_email="dono@restaurante.com",
            ),
            context=CTX,
            credential=_cred(),
        )


def test_assinatura_hmac_valida_e_id_do_evento_combina_tipo_e_ordem() -> None:
    body = _body()
    result = _provider().verify_webhook(
        payload=body, headers=_signed_headers(body), context=CTX, credential=_cred()
    )
    assert result.valid
    assert result.event_id == "purchase_approved:ordem-1"
    assert result.event_type == "purchase_approved"


@pytest.mark.parametrize(
    "headers_factory",
    [
        lambda body: _signed_headers(body, secret="outro"),
        lambda body: _signed_headers(body, ts=NOW_TS - 301),
        lambda body: {"X-Cakto-Timestamp": "abc", "X-Cakto-Signature": "v1=00"},
    ],
)
def test_assinatura_errada_ou_velha_e_rejeitada(headers_factory) -> None:
    body = _body()
    result = _provider().verify_webhook(
        payload=body, headers=headers_factory(body), context=CTX, credential=_cred()
    )
    assert not result.valid


def test_sem_header_aceita_so_segredo_do_corpo_igual() -> None:
    provider = _provider()
    ok = provider.verify_webhook(payload=_body(), headers={}, context=CTX, credential=_cred())
    ruim = provider.verify_webhook(
        payload=_body(secret="forjado"), headers={}, context=CTX, credential=_cred()
    )
    assert ok.valid and not ruim.valid


def test_credencial_json_com_webhook_secret_e_aceita() -> None:
    body = _body()
    result = _provider().verify_webhook(
        payload=body,
        headers=_signed_headers(body),
        context=CTX,
        credential=_cred(json.dumps({"webhook_secret": SECRET})),
    )
    assert result.valid


def _normalize(body: bytes):
    provider = _provider()
    verification = provider.verify_webhook(
        payload=body, headers=_signed_headers(body), context=CTX, credential=_cred()
    )
    return provider.normalize_webhook(
        payload=body, verification=verification, context=CTX, credential=_cred()
    )


def test_compra_aprovada_ativa_com_periodo_mensal_e_um_dia_de_folga() -> None:
    event = _normalize(_body())
    assert event.canonical_event_type == BillingCanonicalEventType.SUBSCRIPTION_ACTIVE
    assert event.period_start == datetime(2026, 12, 14, 15, 1, tzinfo=UTC)
    assert event.period_end == datetime(2027, 1, 15, 15, 1, tzinfo=UTC)
    assert event.external_subscription_ref == referencia_assinatura_cakto(
        price_id=ESSENCIAL_MENSAL.price_id, email="dono@restaurante.com"
    )
    assert event.metadata_safe["plan_code"] == "KORDENA_PLAN_A"
    assert "email" not in json.dumps(event.metadata_safe).casefold()


def test_compra_anual_ganha_doze_meses() -> None:
    event = _normalize(_body(product_id=REDE_ANUAL.cakto_product_id))
    assert event.period_end == datetime(2027, 12, 15, 15, 1, tzinfo=UTC)
    assert event.metadata_safe["plan_code"] == "KORDENA_PLAN_D"


def test_webhook_v2_com_lista_usa_a_ordem_principal() -> None:
    event = _normalize(_body(as_array=True))
    assert event.canonical_event_type == BillingCanonicalEventType.SUBSCRIPTION_ACTIVE


@pytest.mark.parametrize(
    ("cakto_event", "canonical", "extra"),
    [
        ("subscription_renewed", BillingCanonicalEventType.SUBSCRIPTION_RENEWED, {}),
        ("subscription_late", BillingCanonicalEventType.SUBSCRIPTION_PAST_DUE, {}),
        (
            "subscription_renewal_refused",
            BillingCanonicalEventType.SUBSCRIPTION_PAST_DUE,
            {},
        ),
        (
            "subscription_late_recovered",
            BillingCanonicalEventType.SUBSCRIPTION_ACTIVE,
            {},
        ),
        ("subscription_paused", BillingCanonicalEventType.SUBSCRIPTION_SUSPENDED, {}),
        ("subscription_resumed", BillingCanonicalEventType.SUBSCRIPTION_ACTIVE, {}),
        (
            "subscription_canceled",
            BillingCanonicalEventType.SUBSCRIPTION_CANCELED,
            {"canceledAt": "2026-12-20T10:00:00Z"},
        ),
        (
            "refund",
            BillingCanonicalEventType.SUBSCRIPTION_CANCELED,
            {"refundedAt": "2026-12-15T10:00:00Z"},
        ),
        ("chargeback", BillingCanonicalEventType.SUBSCRIPTION_CANCELED, {}),
    ],
)
def test_eventos_da_cakto_viram_eventos_canonicos(cakto_event, canonical, extra) -> None:
    event = _normalize(_body(cakto_event, extra=extra))
    assert event.canonical_event_type == canonical


def test_reembolso_no_mesmo_instante_vence_a_compra_na_ordem() -> None:
    compra = _normalize(_body())
    reembolso = _normalize(_body("refund", extra={"refundedAt": "2026-12-14T15:01:00Z"}))
    renovacao = _normalize(_body("subscription_renewed"))
    assert reembolso.provider_sequence > compra.provider_sequence
    assert renovacao.provider_sequence > compra.provider_sequence


def test_evento_nao_suportado_e_produto_de_fora_falham() -> None:
    with pytest.raises(BillingWebhookInvalid):
        _normalize(_body("purchase_refused"))
    with pytest.raises(BillingValidationError):
        _normalize(_body(product_id="produto-de-outro-negocio"))


def test_normalizar_exige_verificacao_valida() -> None:
    with pytest.raises(BillingWebhookInvalid):
        _provider().normalize_webhook(
            payload=_body(),
            verification=WebhookVerificationResult(valid=False, event_id=None, event_type=None),
            context=CTX,
            credential=_cred(),
        )


def test_operacoes_de_api_nao_suportadas_falham_fechado() -> None:
    provider = _provider()
    with pytest.raises(BillingValidationError):
        provider.cancel_subscription(
            external_subscription_ref="x", context=CTX, credential=_cred()
        )
    result = provider.test_connection(context=CTX, credential=_cred())
    assert result.ok
    with pytest.raises(BillingValidationError):
        provider.test_connection(context=CTX, credential=_cred("  "))


def test_renovacao_nao_ganha_folga_extra() -> None:
    event = _normalize(_body("subscription_renewed"))
    assert event.period_end == datetime(2027, 1, 14, 15, 1, tzinfo=UTC)


def test_cancelamento_vale_no_fim_do_ciclo_e_reembolso_na_hora() -> None:
    cancel = _normalize(_body("subscription_canceled", extra={"canceledAt": "2026-12-20T10:00:00Z"}))
    refund = _normalize(_body("refund", extra={"refundedAt": "2026-12-15T10:00:00Z"}))
    chargeback = _normalize(_body("chargeback"))
    assert cancel.metadata_safe["cancel_at_period_end"] is True
    assert refund.metadata_safe["cancel_at_period_end"] is False
    assert chargeback.metadata_safe["cancel_at_period_end"] is False


def test_compra_aprovada_vira_pedido_de_conta_com_dados_do_comprador() -> None:
    body = _body(
        extra={"customer": {"name": " Cantina  Nova ", "email": " Novo@Cliente.com ", "phone": "11 99999-0000"}}
    )
    claim = _provider().extract_purchase_claim(payload=body)
    assert claim is not None
    assert claim.provider_code == "CAKTO"
    assert claim.buyer_email == "novo@cliente.com"
    assert claim.buyer_name == "Cantina Nova"
    assert claim.buyer_phone == "11 99999-0000"
    assert claim.plan_code == ESSENCIAL_MENSAL.plan_code
    assert claim.price_id == ESSENCIAL_MENSAL.price_id
    assert claim.external_subscription_ref == referencia_assinatura_cakto(
        price_id=ESSENCIAL_MENSAL.price_id, email="novo@cliente.com"
    )
    assert claim.external_customer_ref and "novo@cliente.com" not in claim.external_customer_ref


def test_so_compra_aprovada_abre_conta_e_sem_email_falha() -> None:
    provider = _provider()
    assert provider.extract_purchase_claim(payload=_body("subscription_renewed")) is None
    assert provider.extract_purchase_claim(payload=_body("refund")) is None
    with pytest.raises(BillingValidationError):
        provider.extract_purchase_claim(payload=_body(email=""))
    with pytest.raises(BillingValidationError):
        provider.extract_purchase_claim(payload=_body(product_id="produto-de-outro-negocio"))
