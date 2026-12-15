"""Adapter da Cakto para as assinaturas do Kordena na FM Commercial Platform.

A Cakto é o checkout onde o cliente paga o plano do Kordena. Este adapter só
implementa o contrato provider-neutral de billing (KCA-09/KCA-10): devolve o
link do checkout da oferta certa e traduz os webhooks da Cakto em eventos
canônicos. Quem decide estado de assinatura e entitlement continua sendo o
Subscription Engine; este módulo não ativa nada por conta própria.

Vínculo compra ↔ assinatura interna
-----------------------------------
A Cakto só cria a assinatura dela depois que o cliente paga, então não existe
um id externo para gravar no momento do checkout. O vínculo usa uma referência
determinística: ``cakto:<price_id>:<sha256(e-mail normalizado)>``. O checkout
interno registra essa referência para a assinatura pendente; todo webhook
seguinte (compra, renovação, atraso, cancelamento, reembolso) calcula a mesma
referência a partir do produto e do e-mail do comprador. Compra de outro
produto ou com outro e-mail não encontra vínculo e fica pendente/dead letter
para revisão administrativa, sem tocar na assinatura existente.
"""

from __future__ import annotations

import calendar
import hashlib
import hmac
import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode, urlsplit

from core.comercial.billing import (
    BillingCallContext,
    BillingConnectionTestResult,
    BillingCustomerReference,
    BillingCustomerRequest,
    BillingSubscriptionChangeRequest,
    BillingSubscriptionRequest,
    BillingTransaction,
    BillingTransactionNotFound,
    BillingValidationError,
    BillingWebhookInvalid,
    CheckoutRequest,
    CheckoutResult,
    ExternalPurchaseClaim,
    ProviderSubscriptionReference,
    WebhookVerificationResult,
)
from core.comercial.billing_events import (
    BillingCanonicalEventType,
    NormalizedBillingEvent,
)
from core.seguranca.segredos import SecretValue

PROVIDER_CODE = "CAKTO"
_SIGNATURE_TOLERANCE_SECONDS = 300
_OFFERS_ENV = "FM_KORDENA_CAKTO_OFFERS_JSON"


@dataclass(frozen=True, kw_only=True)
class OfertaCaktoKordena:
    """Uma oferta publicada na Cakto ligada a um preço do catálogo comercial."""

    cakto_product_id: str
    offer_code: str
    price_id: str
    plan_code: str
    period_months: int
    checkout_url: str

    def __post_init__(self) -> None:
        for field in ("cakto_product_id", "offer_code", "price_id", "plan_code"):
            value = str(getattr(self, field) or "").strip()
            if not value:
                raise BillingValidationError(f"cakto_oferta_{field}_obrigatorio")
            object.__setattr__(self, field, value)
        if self.period_months not in {1, 12}:
            raise BillingValidationError("cakto_oferta_periodo_invalido")
        url = str(self.checkout_url or "").strip()
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != "pay.cakto.com.br":
            raise BillingValidationError("cakto_oferta_checkout_url_invalida")
        object.__setattr__(self, "checkout_url", url)


# Ofertas publicadas em 13–14/12/2026 (Cakto produção + catálogo do Command).
# Fonte: kordena/ofertas-kordena-cakto-command-2026-12-14.md. Pode ser trocada
# sem deploy de código pela variável FM_KORDENA_CAKTO_OFFERS_JSON.
OFERTAS_KORDENA_CAKTO_2026_12: tuple[OfertaCaktoKordena, ...] = (
    OfertaCaktoKordena(
        cakto_product_id="3b002c2d-92f9-494f-853c-51e23c6c9936",
        offer_code="n8grt9w",
        price_id="14e0e20f-a038-47a9-ab2e-2a5815533245",
        plan_code="KORDENA_PLAN_A",
        period_months=1,
        checkout_url="https://pay.cakto.com.br/n8grt9w",
    ),
    OfertaCaktoKordena(
        cakto_product_id="aef6c450-679d-41d0-a200-5599fafc798d",
        offer_code="aqkvjvt",
        price_id="5f32fdf2-31bd-4207-bc0a-780ee188c065",
        plan_code="KORDENA_PLAN_A",
        period_months=12,
        checkout_url="https://pay.cakto.com.br/aqkvjvt",
    ),
    OfertaCaktoKordena(
        cakto_product_id="71ba6697-90b0-4326-82e2-1068c0f6c76b",
        offer_code="ghrmcu9_1459906",
        price_id="67ff191b-f249-4b15-a057-67c7bc6eef3b",
        plan_code="KORDENA_PLAN_B",
        period_months=1,
        checkout_url="https://pay.cakto.com.br/ghrmcu9_1459906",
    ),
    OfertaCaktoKordena(
        cakto_product_id="f6c01136-6f81-4e17-b7bc-b5f2de23b7d1",
        offer_code="357tmsj_1459915",
        price_id="fb63b7ca-7a15-463a-853e-90ffbcc1882d",
        plan_code="KORDENA_PLAN_B",
        period_months=12,
        checkout_url="https://pay.cakto.com.br/357tmsj_1459915",
    ),
    OfertaCaktoKordena(
        cakto_product_id="012fc52b-67d1-45db-93f9-b5be648d6322",
        offer_code="bg83u66",
        price_id="fc6007ee-8dc2-4cb1-b511-cc0af3a4a720",
        plan_code="KORDENA_PLAN_C",
        period_months=1,
        checkout_url="https://pay.cakto.com.br/bg83u66",
    ),
    OfertaCaktoKordena(
        cakto_product_id="07720a9f-32da-43f3-9472-76c7d80d256f",
        offer_code="rotbyva",
        price_id="efd7fae1-7c2d-4006-8226-10733783cc9a",
        plan_code="KORDENA_PLAN_C",
        period_months=12,
        checkout_url="https://pay.cakto.com.br/rotbyva",
    ),
    OfertaCaktoKordena(
        cakto_product_id="10ed5d0b-8792-49f4-8445-f9dcad432d2e",
        offer_code="sdzw7nd",
        price_id="479f83f4-3d50-4b50-9827-5d513acf5b01",
        plan_code="KORDENA_PLAN_D",
        period_months=1,
        checkout_url="https://pay.cakto.com.br/sdzw7nd",
    ),
    OfertaCaktoKordena(
        cakto_product_id="a969abdb-389e-4b53-8403-60409f4fa622",
        offer_code="34o3muy",
        price_id="7cc746ee-4a88-4202-bf18-97bf4d2e7df2",
        plan_code="KORDENA_PLAN_D",
        period_months=12,
        checkout_url="https://pay.cakto.com.br/34o3muy",
    ),
)


def carregar_ofertas_cakto(
    env: Mapping[str, str] | None = None,
) -> tuple[OfertaCaktoKordena, ...]:
    """Ofertas do ambiente; sem variável, usa as publicadas em 12/2026."""

    raw = (env if env is not None else os.environ).get(_OFFERS_ENV, "").strip()
    if not raw:
        return OFERTAS_KORDENA_CAKTO_2026_12
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BillingValidationError("cakto_ofertas_json_invalido") from exc
    if not isinstance(items, list) or not items:
        raise BillingValidationError("cakto_ofertas_json_invalido")
    return tuple(
        OfertaCaktoKordena(
            cakto_product_id=str(item.get("cakto_product_id") or ""),
            offer_code=str(item.get("offer_code") or ""),
            price_id=str(item.get("price_id") or ""),
            plan_code=str(item.get("plan_code") or ""),
            period_months=int(item.get("period_months") or 0),
            checkout_url=str(item.get("checkout_url") or ""),
        )
        for item in items
        if isinstance(item, Mapping)
    )


def _email_digest(email: str) -> str:
    normalized = email.strip().casefold()
    if "@" not in normalized or len(normalized) > 320:
        raise BillingValidationError("cakto_email_comprador_invalido")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def referencia_assinatura_cakto(*, price_id: str, email: str) -> str:
    """Referência externa estável que liga compras da Cakto à assinatura."""

    price = price_id.strip()
    if not price:
        raise BillingValidationError("cakto_price_id_obrigatorio")
    return f"cakto:{price}:{_email_digest(email)}"


def _webhook_secret(credential: SecretValue) -> str:
    raw = credential.reveal().strip()
    if not raw:
        raise BillingValidationError("cakto_webhook_secret_ausente")
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BillingValidationError("cakto_credencial_json_invalida") from exc
        raw = str(data.get("webhook_secret") or "").strip() if isinstance(data, Mapping) else ""
        if not raw:
            raise BillingValidationError("cakto_webhook_secret_ausente")
    return raw


def _parse_body(payload: bytes) -> Mapping[str, Any]:
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BillingWebhookInvalid("billing_webhook_payload_invalido") from exc
    if not isinstance(data, Mapping):
        raise BillingWebhookInvalid("billing_webhook_payload_invalido")
    return data


def _parse_datetime(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _add_months(value: datetime, months: int) -> datetime:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return value.replace(year=year, month=month, day=min(value.day, last_day))


def _header(headers: Mapping[str, str], name: str) -> str:
    wanted = name.casefold()
    for key, value in headers.items():
        if str(key).casefold() == wanted:
            return str(value or "").strip()
    return ""


@dataclass(frozen=True)
class _RegraEvento:
    canonical: BillingCanonicalEventType
    rank: int
    timestamp_fields: tuple[str, ...]
    with_period: bool = False
    # Cancelamento pedido pelo cliente: o acesso segue até o fim do ciclo
    # pago (decisão do Fábio, 14/12/2026). Reembolso e chargeback cortam na hora.
    cancel_at_period_end: bool = False
    # Folga no fim do primeiro período para a renovação da Cakto chegar sem
    # bloquear o acesso por algumas horas. A renovação encadeia a partir do
    # fim vigente, então a folga não se acumula ciclo a ciclo.
    tolerance_days: int = 0


TOLERANCIA_RENOVACAO_DIAS = 1

# rank desempata eventos com o mesmo horário: a ordem de processamento usa
# provider_sequence = milissegundos * 10 + rank, então uma renovação nunca é
# descartada como "fora de ordem" por causa de uma compra aprovada no mesmo
# instante, e um reembolso sempre vence a compra que ele estorna.
_EVENTOS: dict[str, _RegraEvento] = {
    "purchase_approved": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_ACTIVE,
        1,
        ("paidAt", "createdAt"),
        with_period=True,
        tolerance_days=TOLERANCIA_RENOVACAO_DIAS,
    ),
    "subscription_renewed": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_RENEWED,
        2,
        ("paidAt", "createdAt"),
        with_period=True,
    ),
    "subscription_resumed": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_ACTIVE,
        3,
        ("paidAt", "createdAt"),
        with_period=True,
    ),
    "subscription_late_recovered": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_ACTIVE,
        3,
        ("paidAt", "createdAt"),
        with_period=True,
    ),
    "subscription_late": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_PAST_DUE,
        4,
        ("due_date", "createdAt"),
    ),
    "subscription_renewal_refused": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_PAST_DUE,
        4,
        ("createdAt",),
    ),
    "subscription_paused": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_SUSPENDED,
        5,
        ("createdAt",),
    ),
    "subscription_canceled": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_CANCELED,
        6,
        ("canceledAt", "createdAt"),
        cancel_at_period_end=True,
    ),
    "refund": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_CANCELED,
        7,
        ("refundedAt", "createdAt"),
    ),
    "chargeback": _RegraEvento(
        BillingCanonicalEventType.SUBSCRIPTION_CANCELED,
        7,
        ("chargedbackAt", "createdAt"),
    ),
}

EVENTOS_CAKTO_SUPORTADOS: tuple[str, ...] = tuple(sorted(_EVENTOS))


class CaktoKordenaBillingProvider:
    """BillingProvider da Cakto: checkout por link e webhooks assinados."""

    provider_code = PROVIDER_CODE

    def __init__(
        self,
        *,
        ofertas: tuple[OfertaCaktoKordena, ...] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        resolved = ofertas if ofertas is not None else carregar_ofertas_cakto()
        self._by_price: dict[str, OfertaCaktoKordena] = {}
        self._by_product: dict[str, OfertaCaktoKordena] = {}
        for oferta in resolved:
            if oferta.price_id in self._by_price or oferta.cakto_product_id in self._by_product:
                raise BillingValidationError("cakto_oferta_duplicada")
            self._by_price[oferta.price_id] = oferta
            self._by_product[oferta.cakto_product_id] = oferta
        self._clock = clock or time.time

    # --- operações que a Cakto não oferece por API neste fluxo -------------

    def test_connection(
        self,
        *,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> BillingConnectionTestResult:
        del context
        _webhook_secret(credential)
        return BillingConnectionTestResult(
            ok=bool(self._by_price),
            provider_code=self.provider_code,
            detail_code=(
                "cakto_webhook_secret_configurado"
                if self._by_price
                else "cakto_sem_ofertas"
            ),
        )

    def create_customer(
        self,
        *,
        request: BillingCustomerRequest,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> BillingCustomerReference:
        raise BillingValidationError("cakto_operacao_nao_suportada")

    def create_subscription(
        self,
        *,
        request: BillingSubscriptionRequest,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> ProviderSubscriptionReference:
        raise BillingValidationError("cakto_operacao_nao_suportada")

    def cancel_subscription(
        self,
        *,
        external_subscription_ref: str,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> ProviderSubscriptionReference:
        raise BillingValidationError("cakto_cancelamento_pelo_painel_cakto")

    def change_subscription(
        self,
        *,
        request: BillingSubscriptionChangeRequest,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> ProviderSubscriptionReference:
        raise BillingValidationError("cakto_troca_exige_nova_compra")

    def fetch_transaction(
        self,
        *,
        external_transaction_ref: str,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> BillingTransaction:
        raise BillingTransactionNotFound("cakto_consulta_nao_suportada")

    # --- checkout --------------------------------------------------------

    def oferta_por_price(self, price_id: str) -> OfertaCaktoKordena | None:
        return self._by_price.get(price_id.strip())

    def create_checkout(
        self,
        *,
        request: CheckoutRequest,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> CheckoutResult:
        del context, credential
        oferta = self._by_price.get(request.price_id)
        if oferta is None:
            raise BillingValidationError("cakto_oferta_nao_cadastrada_para_preco")
        if not request.contact_email:
            raise BillingValidationError("billing_contact_email_required")
        reference = referencia_assinatura_cakto(
            price_id=oferta.price_id,
            email=request.contact_email,
        )
        query: dict[str, str] = {"email": request.contact_email.strip()}
        if request.subscription_id:
            query["sck"] = request.subscription_id
        return CheckoutResult(
            provider_code=self.provider_code,
            external_checkout_ref=oferta.offer_code,
            checkout_url=f"{oferta.checkout_url}?{urlencode(query)}",
            external_subscription_ref=reference,
            external_customer_ref=f"cakto-email:{_email_digest(request.contact_email)}",
        )

    # --- webhooks --------------------------------------------------------

    @staticmethod
    def _order(envelope: Mapping[str, Any]) -> Mapping[str, Any]:
        data = envelope.get("data")
        if isinstance(data, list):
            # Webhook V2 entrega todas as ordens da cobrança; a principal vem
            # primeiro e é a única ligada a um produto do Kordena.
            data = next((item for item in data if isinstance(item, Mapping)), None)
        if not isinstance(data, Mapping):
            raise BillingWebhookInvalid("billing_webhook_resource_missing")
        return data

    def verify_webhook(
        self,
        *,
        payload: bytes,
        headers: Mapping[str, str],
        context: BillingCallContext,
        credential: SecretValue,
    ) -> WebhookVerificationResult:
        del context
        secret = _webhook_secret(credential)
        invalid = WebhookVerificationResult(valid=False, event_id=None, event_type=None)
        try:
            envelope = _parse_body(payload)
            order = self._order(envelope)
        except BillingWebhookInvalid:
            return invalid

        signature = _header(headers, "x-cakto-signature")
        timestamp = _header(headers, "x-cakto-timestamp")
        if signature:
            received = ""
            for part in signature.split(","):
                version, _, value = part.strip().partition("=")
                if version == "v1" and value:
                    received = value.strip()
                    break
            try:
                ts_value = int(timestamp)
            except ValueError:
                return invalid
            if not received or abs(self._clock() - ts_value) > _SIGNATURE_TOLERANCE_SECONDS:
                return invalid
            expected = hmac.new(
                secret.encode("utf-8"),
                timestamp.encode("utf-8") + b"." + payload,
                hashlib.sha256,
            ).hexdigest()
            valid = hmac.compare_digest(expected, received)
        else:
            body_secret = str(envelope.get("secret") or "")
            valid = bool(body_secret) and hmac.compare_digest(
                body_secret.encode("utf-8"),
                secret.encode("utf-8"),
            )
        event = str(envelope.get("event") or "").strip()
        order_id = str(order.get("id") or "").strip()
        if not valid or not event or not order_id:
            return invalid
        # A mesma ordem gera vários eventos (compra, reembolso...), então o id
        # do evento combina o tipo com o id da ordem.
        return WebhookVerificationResult(
            valid=True,
            event_id=f"{event}:{order_id}",
            event_type=event,
        )

    def normalize_webhook(
        self,
        *,
        payload: bytes,
        verification: WebhookVerificationResult,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> NormalizedBillingEvent:
        del context, credential
        if not verification.valid or not verification.event_id:
            raise BillingWebhookInvalid("billing_webhook_signature_invalid")
        envelope = _parse_body(payload)
        order = self._order(envelope)
        event = str(verification.event_type or envelope.get("event") or "").strip()
        regra = _EVENTOS.get(event)
        if regra is None:
            raise BillingWebhookInvalid("billing_webhook_event_type_unsupported")

        product = order.get("product")
        product_id = (
            str(product.get("id") or "").strip() if isinstance(product, Mapping) else ""
        )
        oferta = self._by_product.get(product_id)
        if oferta is None:
            raise BillingValidationError("cakto_produto_nao_cadastrado")
        customer = order.get("customer")
        email = (
            str(customer.get("email") or "").strip()
            if isinstance(customer, Mapping)
            else ""
        )
        if not email:
            raise BillingValidationError("cakto_email_comprador_ausente")

        occurred_at = None
        for field in regra.timestamp_fields:
            occurred_at = _parse_datetime(order.get(field))
            if occurred_at is not None:
                break
        if occurred_at is None:
            raise BillingValidationError("cakto_evento_sem_data")

        period_start = period_end = None
        if regra.with_period:
            period_start = occurred_at
            period_end = _add_months(occurred_at, oferta.period_months) + timedelta(
                days=regra.tolerance_days
            )

        amount = order.get("amount")
        try:
            amount_safe = str(Decimal(str(amount))) if amount is not None else None
        except InvalidOperation:
            amount_safe = None

        sequence = int(occurred_at.timestamp() * 1000) * 10 + regra.rank
        return NormalizedBillingEvent(
            provider_code=self.provider_code,
            external_event_id=verification.event_id,
            canonical_event_type=regra.canonical,
            occurred_at=occurred_at,
            provider_sequence=sequence,
            external_subscription_ref=referencia_assinatura_cakto(
                price_id=oferta.price_id,
                email=email,
            ),
            period_start=period_start,
            period_end=period_end,
            metadata_safe={
                "provider_event": event,
                "provider_status": str(order.get("status") or "")[:32],
                "cakto_ref_id": str(order.get("refId") or "")[:32],
                "cakto_offer_code": oferta.offer_code,
                "plan_code": oferta.plan_code,
                "price_id": oferta.price_id,
                "amount": amount_safe,
                "payment_method": str(order.get("paymentMethod") or "")[:32],
                "cancel_at_period_end": regra.cancel_at_period_end,
            },
        )

    def extract_purchase_claim(self, *, payload: bytes) -> ExternalPurchaseClaim | None:
        """Dados do comprador de uma compra aprovada feita direto na Cakto.

        Só a compra aprovada pode criar conta e assinatura; os demais eventos
        dependem de uma assinatura já vinculada.
        """

        envelope = _parse_body(payload)
        if str(envelope.get("event") or "").strip() != "purchase_approved":
            return None
        order = self._order(envelope)
        product = order.get("product")
        product_id = (
            str(product.get("id") or "").strip() if isinstance(product, Mapping) else ""
        )
        oferta = self._by_product.get(product_id)
        if oferta is None:
            raise BillingValidationError("cakto_produto_nao_cadastrado")
        customer = order.get("customer")
        if not isinstance(customer, Mapping):
            raise BillingValidationError("cakto_email_comprador_ausente")
        email = str(customer.get("email") or "").strip().casefold()
        if not email or "@" not in email:
            raise BillingValidationError("cakto_email_comprador_ausente")
        name = " ".join(str(customer.get("name") or "").split())[:255] or None
        phone = " ".join(str(customer.get("phone") or "").split())[:64] or None
        return ExternalPurchaseClaim(
            provider_code=self.provider_code,
            buyer_email=email,
            buyer_name=name,
            buyer_phone=phone,
            plan_code=oferta.plan_code,
            price_id=oferta.price_id,
            external_subscription_ref=referencia_assinatura_cakto(
                price_id=oferta.price_id,
                email=email,
            ),
            external_customer_ref=f"cakto-email:{_email_digest(email)}",
        )


__all__ = [
    "EVENTOS_CAKTO_SUPORTADOS",
    "OFERTAS_KORDENA_CAKTO_2026_12",
    "PROVIDER_CODE",
    "TOLERANCIA_RENOVACAO_DIAS",
    "CaktoKordenaBillingProvider",
    "OfertaCaktoKordena",
    "carregar_ofertas_cakto",
    "referencia_assinatura_cakto",
]
