"""Contratos provider-neutral de billing da FM Commercial Platform — KCA-09."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, runtime_checkable

from core.comercial.billing_events import NormalizedBillingEvent
from core.comercial.erros import DadoComercialInvalido
from core.seguranca.segredos import SecretValue


def _required(value: str, field: str, *, max_length: int = 255) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise DadoComercialInvalido(f"billing_{field}_obrigatorio")
    if len(cleaned) > max_length:
        raise DadoComercialInvalido(f"billing_{field}_excede_limite")
    return cleaned


def _optional(
    value: str | None,
    field: str,
    *,
    max_length: int = 255,
) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise DadoComercialInvalido(f"billing_{field}_excede_limite")
    return cleaned


def _optional_amount(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    amount = Decimal(value).quantize(Decimal("0.01"))
    if amount <= 0:
        raise DadoComercialInvalido("billing_amount_invalido")
    return amount


def _optional_currency(value: str | None) -> str | None:
    cleaned = _optional(value, "currency", max_length=3)
    if cleaned is None:
        return None
    currency = cleaned.upper()
    if len(currency) != 3 or not currency.isalpha():
        raise DadoComercialInvalido("billing_currency_invalida")
    return currency


@dataclass(frozen=True, kw_only=True)
class BillingCallContext:
    idempotency_key: str
    correlation_id: str
    timeout_seconds: float = 10.0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "idempotency_key",
            _required(self.idempotency_key, "idempotency_key", max_length=192),
        )
        object.__setattr__(
            self,
            "correlation_id",
            _required(self.correlation_id, "correlation_id", max_length=128),
        )
        if self.timeout_seconds <= 0 or self.timeout_seconds > 120:
            raise DadoComercialInvalido("billing_timeout_invalido")


@dataclass(frozen=True, kw_only=True)
class BillingCustomerRequest:
    fm_customer_id: str
    product_account_id: str
    contact_email: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "fm_customer_id", _required(self.fm_customer_id, "fm_customer_id")
        )
        object.__setattr__(
            self,
            "product_account_id",
            _required(self.product_account_id, "product_account_id"),
        )
        object.__setattr__(
            self, "contact_email", _required(self.contact_email, "contact_email", max_length=320)
        )


@dataclass(frozen=True, kw_only=True)
class BillingCustomerReference:
    provider_code: str
    external_customer_ref: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "provider_code", _required(self.provider_code, "provider_code", max_length=64)
        )
        object.__setattr__(
            self,
            "external_customer_ref",
            _required(self.external_customer_ref, "external_customer_ref"),
        )


@dataclass(frozen=True, kw_only=True)
class CheckoutRequest:
    fm_customer_id: str
    product_account_id: str
    price_id: str
    success_url: str
    cancel_url: str
    subscription_id: str | None = None
    contact_email: str | None = None
    amount: Decimal | None = None
    currency: str | None = None
    billing_period: str | None = None
    description: str | None = None

    def __post_init__(self) -> None:
        for field in ("fm_customer_id", "product_account_id", "price_id"):
            object.__setattr__(self, field, _required(getattr(self, field), field))
        object.__setattr__(
            self, "success_url", _required(self.success_url, "success_url", max_length=2048)
        )
        object.__setattr__(
            self, "cancel_url", _required(self.cancel_url, "cancel_url", max_length=2048)
        )
        if self.subscription_id is not None:
            object.__setattr__(
                self,
                "subscription_id",
                _required(self.subscription_id, "subscription_id"),
            )
        object.__setattr__(
            self,
            "contact_email",
            _optional(self.contact_email, "contact_email", max_length=320),
        )
        object.__setattr__(self, "amount", _optional_amount(self.amount))
        object.__setattr__(self, "currency", _optional_currency(self.currency))
        object.__setattr__(
            self,
            "billing_period",
            _optional(self.billing_period, "billing_period", max_length=32),
        )
        object.__setattr__(
            self,
            "description",
            _optional(self.description, "description", max_length=255),
        )


@dataclass(frozen=True, kw_only=True)
class CheckoutResult:
    provider_code: str
    external_checkout_ref: str
    checkout_url: str
    external_subscription_ref: str | None = None
    external_customer_ref: str | None = None


@dataclass(frozen=True, kw_only=True)
class BillingSubscriptionRequest:
    fm_customer_id: str
    product_account_id: str
    external_customer_ref: str
    price_id: str
    contact_email: str | None = None
    amount: Decimal | None = None
    currency: str | None = None
    billing_period: str | None = None
    description: str | None = None

    def __post_init__(self) -> None:
        for field in (
            "fm_customer_id",
            "product_account_id",
            "external_customer_ref",
            "price_id",
        ):
            object.__setattr__(self, field, _required(getattr(self, field), field))
        object.__setattr__(
            self,
            "contact_email",
            _optional(self.contact_email, "contact_email", max_length=320),
        )
        object.__setattr__(self, "amount", _optional_amount(self.amount))
        object.__setattr__(self, "currency", _optional_currency(self.currency))
        object.__setattr__(
            self,
            "billing_period",
            _optional(self.billing_period, "billing_period", max_length=32),
        )
        object.__setattr__(
            self,
            "description",
            _optional(self.description, "description", max_length=255),
        )


@dataclass(frozen=True, kw_only=True)
class BillingSubscriptionChangeRequest:
    external_subscription_ref: str
    price_id: str
    amount: Decimal | None = None
    currency: str | None = None
    billing_period: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "external_subscription_ref",
            _required(self.external_subscription_ref, "external_subscription_ref"),
        )
        object.__setattr__(self, "price_id", _required(self.price_id, "price_id"))
        object.__setattr__(self, "amount", _optional_amount(self.amount))
        object.__setattr__(self, "currency", _optional_currency(self.currency))
        object.__setattr__(
            self,
            "billing_period",
            _optional(self.billing_period, "billing_period", max_length=32),
        )


@dataclass(frozen=True, kw_only=True)
class ProviderSubscriptionReference:
    provider_code: str
    external_subscription_ref: str
    external_customer_ref: str


@dataclass(frozen=True, kw_only=True)
class BillingTransaction:
    provider_code: str
    external_transaction_ref: str
    status: str
    amount: Decimal
    currency: str


@dataclass(frozen=True, kw_only=True)
class WebhookVerificationResult:
    valid: bool
    event_id: str | None
    event_type: str | None


@dataclass(frozen=True, kw_only=True)
class ExternalPurchaseClaim:
    """Compra paga direto no checkout do provider, sem conta interna prévia.

    Só providers que vendem por link próprio (o cliente paga antes de ter
    conta) expõem ``extract_purchase_claim``. A aplicação usa estes dados para
    criar ou localizar a conta e a assinatura pendente antes de aplicar o
    evento canônico de ativação.
    """

    provider_code: str
    buyer_email: str
    buyer_name: str | None
    buyer_phone: str | None
    plan_code: str
    price_id: str
    external_subscription_ref: str
    external_customer_ref: str | None


@runtime_checkable
class BillingPurchaseClaimProvider(Protocol):
    def extract_purchase_claim(
        self, *, payload: bytes
    ) -> ExternalPurchaseClaim | None: ...


@dataclass(frozen=True, kw_only=True)
class BillingConnectionTestResult:
    ok: bool
    provider_code: str
    detail_code: str


class BillingProviderError(RuntimeError):
    retryable = False

    def __init__(self, message: str = "billing_provider_error") -> None:
        super().__init__(message)


class BillingProviderUnavailable(BillingProviderError):
    retryable = True


class BillingTimeout(BillingProviderError):
    retryable = True


class BillingAuthenticationError(BillingProviderError):
    pass


class BillingValidationError(BillingProviderError):
    pass


class BillingRateLimited(BillingProviderError):
    retryable = True


class BillingConflict(BillingProviderError):
    pass


class BillingTransactionNotFound(BillingProviderError):
    pass


class BillingWebhookInvalid(BillingProviderError):
    pass


class BillingProvider(Protocol):
    @property
    def provider_code(self) -> str: ...

    def test_connection(
        self,
        *,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> BillingConnectionTestResult: ...

    def create_customer(
        self,
        *,
        request: BillingCustomerRequest,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> BillingCustomerReference: ...

    def create_checkout(
        self,
        *,
        request: CheckoutRequest,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> CheckoutResult: ...

    def create_subscription(
        self,
        *,
        request: BillingSubscriptionRequest,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> ProviderSubscriptionReference: ...

    def cancel_subscription(
        self,
        *,
        external_subscription_ref: str,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> ProviderSubscriptionReference: ...

    def change_subscription(
        self,
        *,
        request: BillingSubscriptionChangeRequest,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> ProviderSubscriptionReference: ...

    def fetch_transaction(
        self,
        *,
        external_transaction_ref: str,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> BillingTransaction: ...

    def verify_webhook(
        self,
        *,
        payload: bytes,
        headers: Mapping[str, str],
        context: BillingCallContext,
        credential: SecretValue,
    ) -> WebhookVerificationResult: ...

    def normalize_webhook(
        self,
        *,
        payload: bytes,
        verification: WebhookVerificationResult,
        context: BillingCallContext,
        credential: SecretValue,
    ) -> NormalizedBillingEvent: ...
