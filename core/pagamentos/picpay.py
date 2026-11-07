"""PicPay Pix API 1.5: token OAuth2, single charge, strict GET and webhook validation.

Official contracts:
https://developers-business.picpay.com/pix/docs/authentication
https://developers-business.picpay.com/pix/docs/api/charge-pix
https://developers-business.picpay.com/pix/docs/api/find-charge
https://developers-business.picpay.com/pix/docs/webhook

No transaction is settled from webhook contents, redirect or creation result.
"""
from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx

from core.dominio.dinheiro import Dinheiro

_HOSTS = {
    "sandbox": "https://ecommerce-api.svcp.ppay.me",
    "producao": "https://ecommerce-api.svcp.picpay.com",
}
_API = {"sandbox": "/sandbox/v1", "producao": "/v1"}
_STATES_PENDING = {"PRE_AUTHORIZED"}
_STATES_FAILURE = {"CANCELED", "DENIED", "ERROR", "CHARGEBACK"}
_STATES_PAID = {"PAID", "PARTIAL", "REFUNDED"}


class ErroPicPay(RuntimeError):
    """Sanitized contract and connection errors; never echo secrets/PII."""


@dataclass(frozen=True)
class ConfiguracaoPicPay:
    client_id: str
    client_secret: str
    webhook_token: str
    ambiente: str = "sandbox"
    timeout_seconds: float = 15.0

    def __post_init__(self) -> None:
        if (self.ambiente not in _HOSTS or not self.client_id.strip()
            or not self.client_secret.strip() or len(self.webhook_token) < 24
            or not 0 < self.timeout_seconds <= 60):
            raise ErroPicPay("picpay_configuracao_invalida")


@dataclass(frozen=True)
class PagadorPicPay:
    nome: str
    email: str
    documento: str

    def validar(self) -> None:
        doc = re.sub(r"\D", "", self.documento)
        # Published API 1.5 Pix charge documents accept CPF with 11 digits.
        if not 2 <= len(self.nome.strip()) <= 100 or not re.fullmatch(
            r"[^@\s]+@[^@\s]+\.[^@\s]+", self.email
        ) or len(doc) != 11:
            raise ErroPicPay("picpay_pagador_cpf_nome_email_invalidos")


@dataclass(frozen=True)
class CobrancaPicPay:
    id_externo: str
    status: str
    valor: Dinheiro
    estornado: Dinheiro
    pix_copia_cola: str | None
    pix_qr_base64: str | None


class AdapterPicPay:
    nome = "picpay"

    def __init__(
        self, config: ConfiguracaoPicPay, *, client: httpx.Client | None = None,
    ) -> None:
        self.config = config
        self.client = client or httpx.Client()

    def _request(
        self, method: str, path: str, *,
        payload: dict[str, Any] | None = None,
        bearer: str | None = None,
        allow_missing: bool = False,
    ) -> dict[str, Any] | None:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if bearer is not None:
            headers["Authorization"] = "Bearer " + bearer
        try:
            response = self.client.request(
                method,
                _HOSTS[self.config.ambiente] + path,
                json=payload, headers=headers, timeout=self.config.timeout_seconds,
                follow_redirects=False,
            )
        except httpx.TimeoutException as exc:
            raise ErroPicPay("picpay_timeout_reconciliar_sem_repost") from exc
        except httpx.RequestError as exc:
            raise ErroPicPay("picpay_http_indisponivel") from exc
        if response.status_code == 404 and allow_missing:
            return None
        if response.status_code >= 400:
            raise ErroPicPay(f"picpay_http_{response.status_code}")
        try:
            data = response.json()
        except (ValueError, TypeError) as exc:
            raise ErroPicPay("picpay_payload_nao_json") from exc
        if not isinstance(data, dict):
            raise ErroPicPay("picpay_payload_invalido")
        return data

    def token(self) -> str:
        result = self._request("POST", "/oauth2/token", payload={
            "grant_type": "client_credentials",
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret,
        })
        token = result.get("access_token") if result else None
        if not isinstance(token, str) or len(token) < 8:
            raise ErroPicPay("picpay_access_token_ausente")
        return token

    @staticmethod
    def _cents(value: Dinheiro) -> int:
        if value.moeda != "BRL" or value.valor <= 0:
            raise ErroPicPay("picpay_valor_invalido")
        centavos = value.valor * Decimal(100)
        if centavos != centavos.to_integral_value() or centavos >= 2**31:
            raise ErroPicPay("picpay_centavos_invalidos")
        return int(centavos)

    @staticmethod
    def _ref(reference: str) -> str:
        try:
            canonical = str(UUID(reference))
        except (ValueError, AttributeError) as exc:
            raise ErroPicPay("picpay_referencia_invalida") from exc
        if reference != canonical:
            raise ErroPicPay("picpay_referencia_invalida")
        return reference

    def _parse(self, raw: dict[str, Any], *, reference: str, amount: Dinheiro) -> CobrancaPicPay:
        if raw.get("merchantChargeId") != reference:
            raise ErroPicPay("picpay_vinculo_divergente")
        if raw.get("originalAmount") != self._cents(amount):
            raise ErroPicPay("picpay_valor_divergente")
        charge = raw.get("id")
        if not isinstance(charge, str) or not charge.strip():
            raise ErroPicPay("picpay_charge_id_invalido")
        transactions = raw.get("transactions")
        if not isinstance(transactions, list) or len(transactions) != 1:
            raise ErroPicPay("picpay_transacoes_ambiguas")
        entry = transactions[0]
        if not isinstance(entry, dict) or entry.get("paymentType") != "PIX":
            raise ErroPicPay("picpay_transacao_nao_pix")
        if entry.get("originalAmount") != self._cents(amount):
            raise ErroPicPay("picpay_valor_transacao_divergente")
        refunded = raw.get("refundedAmount")
        if not isinstance(refunded, int) or not 0 <= refunded <= self._cents(amount):
            raise ErroPicPay("picpay_estorno_invalido")
        if entry.get("refundedAmount") != refunded:
            raise ErroPicPay("picpay_estorno_transacao_divergente")
        state = raw.get("chargeStatus")
        transaction_state = entry.get("transactionStatus")
        if state in _STATES_PENDING and transaction_state in {"PENDING", "PRE_AUTHORIZED"}:
            if refunded:
                raise ErroPicPay("picpay_estorno_sem_liquidacao")
            status = "pendente"
        elif state in _STATES_FAILURE and transaction_state in {
            "CANCELED", "DENIED", "ERROR", "EXPIRED", "CHARGEBACK"
        }:
            status = "cancelado"
        elif state in _STATES_PAID and transaction_state in {
            "PAID", "PARTIALLY_REFUNDED", "REFUNDED"
        }:
            status = "pago"
        else:
            raise ErroPicPay("picpay_estado_inconsistente")
        if state in _STATES_PAID and raw.get("amount") != self._cents(amount) - refunded:
            raise ErroPicPay("picpay_saldo_liquido_divergente")
        pix = entry.get("pix")
        copy = pix.get("qrCode") if isinstance(pix, dict) else None
        image = pix.get("qrCodeBase64") if isinstance(pix, dict) else None
        return CobrancaPicPay(
            id_externo=reference, status=status, valor=amount,
            estornado=Dinheiro(Decimal(refunded) / 100),
            pix_copia_cola=copy if isinstance(copy, str) else None,
            pix_qr_base64=image if isinstance(image, str) else None,
        )

    def consultar(self, *, reference: str, amount: Dinheiro, missing_ok: bool = False) -> CobrancaPicPay | None:
        reference = self._ref(reference)
        result = self._request(
            "GET", _API[self.config.ambiente] + "/charge/" + reference,
            bearer=self.token(), allow_missing=missing_ok,
        )
        if result is None:
            return None
        return self._parse(result, reference=reference, amount=amount)

    def criar(
        self, *, reference: str, amount: Dinheiro,
        pagador: PagadorPicPay, device_ip: str | None = None,
    ) -> CobrancaPicPay:
        reference = self._ref(reference)
        pagador.validar()
        # The application has already durably reserved this merchantChargeId.
        # A first GET for a non-existent charge can return 422 (not 404) in
        # the official API; do not block the first POST on such a lookup.
        # Replays use the durable payment binding and GET instead of POST.
        body: dict[str, Any] = {
            "paymentSource": "GATEWAY",
            "merchantChargeId": reference,
            "customer": {
                "name": pagador.nome.strip(), "email": pagador.email.strip(),
                "documentType": "CPF",
                "document": re.sub(r"\D", "", pagador.documento),
            },
            "transactions": [{"amount": self._cents(amount), "pix": {"expiration": 900}}],
        }
        if device_ip:
            body["deviceInformation"] = {"ip": device_ip}
        try:
            data = self._request(
                "POST", _API[self.config.ambiente] + "/charge/pix",
                bearer=self.token(), payload=body,
            )
        except ErroPicPay:
            # Unknown POST outcome => never POST twice. GET only for reconciliation.
            existing = self.consultar(reference=reference, amount=amount, missing_ok=True)
            if existing is not None:
                return existing
            raise
        assert data is not None
        return self._parse(data, reference=reference, amount=amount)

    def validar_webhook(
        self, *, header_authorization: str | None,
        event_type: str | None, body: dict[str, Any],
    ) -> str:
        if not header_authorization or not hmac.compare_digest(
            header_authorization, self.config.webhook_token
        ):
            raise ErroPicPay("picpay_webhook_nao_autenticado")
        if event_type != "TransactionUpdateMessage":
            raise ErroPicPay("picpay_webhook_tipo_invalido")
        if body.get("type") != "PAYMENT" or not isinstance(body.get("data"), dict):
            raise ErroPicPay("picpay_webhook_payload_invalido")
        reference = body["data"].get("merchantChargeId")
        if not isinstance(reference, str):
            raise ErroPicPay("picpay_webhook_referencia_ausente")
        return self._ref(reference)
