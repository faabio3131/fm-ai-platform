"""Pagar.me V5 hosted checkout, order correlation and verified status.

https://docs.pagar.me/reference/criar-link
https://docs.pagar.me/reference/obter-links
https://docs.pagar.me/reference/listar-pedidos
A payment link being "active" is NOT evidence of settlement.
"""
from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from core.dominio.dinheiro import Dinheiro

_HOSTS = {
    "sandbox": "https://sdx-api.pagar.me/core/v5",
    "producao": "https://api.pagar.me/core/v5",
}
_CODE = re.compile(r"^[a-zA-Z0-9-]{6,52}$")
_LINK = re.compile(r"^pl_[a-zA-Z0-9]{8,80}$")


class ErroPagarMe(RuntimeError):
    """Provider errors with no secrets or transaction payloads."""


@dataclass(frozen=True)
class ConfiguracaoPagarMe:
    api_key: str
    webhook_token: str
    ambiente: str = "sandbox"
    timeout_seconds: float = 15.0

    def __post_init__(self) -> None:
        if (self.ambiente not in _HOSTS or not self.api_key.strip()
            or len(self.webhook_token.strip()) < 32
            or not 0 < self.timeout_seconds <= 60):
            raise ErroPagarMe("pagarme_configuracao_invalida")
        if self.ambiente == "sandbox" and not self.api_key.startswith("sk_test"):
            raise ErroPagarMe("pagarme_chave_ambiente_incompativel")
        if self.ambiente == "producao" and not self.api_key.startswith("sk_"):
            raise ErroPagarMe("pagarme_chave_ambiente_incompativel")


@dataclass(frozen=True)
class CheckoutPagarMe:
    id_externo: str
    checkout_id: str
    pagamento_url: str
    status: str
    metodo: str
    valor: Dinheiro


@dataclass(frozen=True)
class LiquidacaoPagarMe:
    referencia: str
    status: str
    valor: Dinheiro
    charge_id: str | None = None


@dataclass(frozen=True)
class CobrancaPagarMe:
    id_externo: str
    order_code: str
    status: str
    valor: Dinheiro
    valor_pago: Dinheiro
    valor_estornado_total: Dinheiro | None
    valor_ultimo_estorno: Dinheiro | None


class AdapterPagarMe:
    nome = "pagarme"

    def __init__(self, config: ConfiguracaoPagarMe, *, client: httpx.Client | None = None):
        self.config = config
        self.client = client or httpx.Client()

    def _request(self, method: str, path: str, *,
                 params: dict[str, str | int] | None = None,
                 payload: dict[str, Any] | None = None,
                 headers_extra: dict[str, str] | None = None) -> dict[str, Any]:
        headers = {"Accept": "application/json", "User-Agent": "kordena-pagarme-v1"}
        if headers_extra:
            headers.update(headers_extra)
        try:
            response = self.client.request(
                method, _HOSTS[self.config.ambiente] + path,
                auth=(self.config.api_key, ""),
                headers=headers,
                json=payload, params=params,
                timeout=self.config.timeout_seconds,
                follow_redirects=False,
            )
        except httpx.TimeoutException as exc:
            raise ErroPagarMe("pagarme_timeout_reconciliar_nao_repost") from exc
        except httpx.RequestError as exc:
            raise ErroPagarMe("pagarme_http_indisponivel") from exc
        if response.status_code >= 400:
            raise ErroPagarMe(f"pagarme_http_{response.status_code}")
        try:
            data = response.json()
        except (ValueError, TypeError) as exc:
            raise ErroPagarMe("pagarme_resposta_nao_json") from exc
        if not isinstance(data, dict):
            raise ErroPagarMe("pagarme_resposta_invalida")
        return data

    @staticmethod
    def _cents(value: Dinheiro) -> int:
        cents = value.valor * 100
        if value.moeda != "BRL" or cents < 1 or cents != cents.to_integral_value():
            raise ErroPagarMe("pagarme_valor_invalido")
        return int(cents)

    @staticmethod
    def _validate_reference(reference: str) -> str:
        if not _CODE.fullmatch(reference):
            raise ErroPagarMe("pagarme_codigo_invalido")
        return reference

    @staticmethod
    def _method(method: str) -> str:
        if method not in {"pix", "credit_card"}:
            raise ErroPagarMe("pagarme_metodo_invalido")
        return method

    @staticmethod
    def _validate_url(url: object) -> str:
        if not isinstance(url, str):
            raise ErroPagarMe("pagarme_url_checkout_invalida")
        u = urlsplit(url)
        if u.scheme != "https" or u.hostname not in {
            "payment-link.pagar.me", "checkout.pagar.me"
        } or u.username or u.password or u.port not in (None, 443):
            raise ErroPagarMe("pagarme_url_checkout_nao_confiavel")
        return url

    def _link(self, raw: dict[str, Any], *, reference: str,
              amount: Dinheiro, method: str) -> CheckoutPagarMe:
        if raw.get("order_code") != reference:
            raise ErroPagarMe("pagarme_link_referencia_divergente")
        payment = raw.get("payment_settings")
        if not isinstance(payment, dict) or payment.get("accepted_payment_methods") != [method]:
            raise ErroPagarMe("pagarme_link_metodo_divergente")
        cart = raw.get("cart_settings")
        if not isinstance(cart, dict) or not isinstance(cart.get("items"), list) or len(cart["items"]) != 1:
            raise ErroPagarMe("pagarme_link_itens_invalidos")
        item = cart["items"][0]
        if not isinstance(item, dict) or (
            item.get("amount") != self._cents(amount) or item.get("default_quantity") != 1
        ):
            raise ErroPagarMe("pagarme_link_valor_divergente")
        link_id = raw.get("id")
        if not isinstance(link_id, str) or not _LINK.fullmatch(link_id):
            raise ErroPagarMe("pagarme_link_id_invalido")
        if raw.get("status") not in {"active", "expired", "cancelled", "building"}:
            raise ErroPagarMe("pagarme_link_status_invalido")
        # Link expirado/cancelado nunca volta como "pendente": quem
        # chama precisa gerar cobrança nova, não reapresentar esta
        # com validade inventada.
        status = {
            "expired": "expirado",
            "cancelled": "cancelado",
        }.get(str(raw.get("status")), "pendente")
        return CheckoutPagarMe(
            id_externo=reference, checkout_id=link_id,
            pagamento_url=self._validate_url(raw.get("url")),
            status=status, metodo=method, valor=amount,
        )

    def buscar_link(self, *, reference: str, method: str,
                    amount: Dinheiro) -> CheckoutPagarMe | None:
        reference = self._validate_reference(reference)
        method = self._method(method)
        name = "Kordena-" + reference
        response = self._request(
            "GET", "/paymentlinks", params={"name": name, "page": 1, "per_page": 30},
        )
        data = response.get("data")
        if not isinstance(data, list):
            raise ErroPagarMe("pagarme_lista_links_invalida")
        matches = [raw for raw in data if isinstance(raw, dict) and raw.get("name") == name]
        if len(matches) > 1:
            raise ErroPagarMe("pagarme_links_ambiguos")
        if not matches:
            return None
        return self._link(matches[0], reference=reference, amount=amount, method=method)

    def criar_link(self, *, reference: str, method: str,
                   amount: Dinheiro) -> CheckoutPagarMe:
        reference = self._validate_reference(reference)
        method = self._method(method)
        previous = self.buscar_link(reference=reference, method=method, amount=amount)
        if previous is not None:
            return previous
        settings: dict[str, Any] = {"accepted_payment_methods": [method]}
        if method == "pix":
            settings["pix_settings"] = {"expires_in": 900}
        else:
            settings["credit_card_settings"] = {
                "operation_type": "auth_and_capture",
                "installments": [{"number": 1, "total": self._cents(amount)}],
            }
        payload = {
            "is_building": False,
            "type": "order",
            "name": "Kordena-" + reference,
            "order_code": reference,
            "expires_in": 30,
            "max_sessions": 1,
            "max_paid_sessions": 1,
            "payment_settings": settings,
            "cart_settings": {"items": [{
                "name": "Pedido Kordena",
                "amount": self._cents(amount),
                "default_quantity": 1,
            }]},
        }
        try:
            response = self._request("POST", "/paymentlinks", payload=payload)
        except ErroPagarMe:
            previous = self.buscar_link(reference=reference, method=method, amount=amount)
            if previous is not None:
                return previous
            raise
        return self._link(response, reference=reference, amount=amount, method=method)

    @staticmethod
    def _dinheiro_centavos(value: object, *, campo: str) -> Dinheiro:
        if type(value) is not int or value < 0:
            raise ErroPagarMe(f"pagarme_{campo}_invalido")
        return Dinheiro(Decimal(value) / Decimal(100), "BRL")

    @staticmethod
    def _validate_charge_id(charge_id: str) -> str:
        if not isinstance(charge_id, str) or not re.fullmatch(r"ch_[A-Za-z0-9]{8,80}", charge_id):
            raise ErroPagarMe("pagarme_charge_id_invalido")
        return charge_id

    def validar_webhook_token(self, token: str) -> bool:
        return bool(token) and hmac.compare_digest(self.config.webhook_token, token)

    def consultar_cobranca(self, *, charge_id: str,
                           expected_order_code: str | None = None) -> CobrancaPagarMe:
        charge_id = self._validate_charge_id(charge_id)
        raw = self._request("GET", f"/charges/{quote(charge_id, safe='')}")
        if raw.get("id") != charge_id:
            raise ErroPagarMe("pagarme_charge_id_divergente")
        order = raw.get("order")
        order_code = order.get("code") if isinstance(order, dict) else None
        metadata = raw.get("metadata")
        if not isinstance(order_code, str) and isinstance(metadata, dict):
            order_code = metadata.get("order_code")
        if expected_order_code is not None:
            self._validate_reference(expected_order_code)
            if isinstance(order_code, str) and order_code != expected_order_code:
                raise ErroPagarMe("pagarme_charge_order_divergente")
            order_code = expected_order_code
        if not isinstance(order_code, str):
            raise ErroPagarMe("pagarme_charge_sem_order_code")
        if raw.get("currency") != "BRL":
            raise ErroPagarMe("pagarme_charge_moeda_invalida")
        amount = self._dinheiro_centavos(raw.get("amount"), campo="charge_amount")
        paid = self._dinheiro_centavos(raw.get("paid_amount"), campo="charge_paid_amount")
        status = raw.get("status")
        if not isinstance(status, str) or paid.valor > amount.valor:
            raise ErroPagarMe("pagarme_charge_estado_invalido")
        refunded_total: Dinheiro | None = None
        raw_refunded = raw.get("refunded_amount")
        if raw_refunded is not None:
            refunded_total = self._dinheiro_centavos(raw_refunded, campo="refunded_amount")
            if refunded_total.valor > paid.valor:
                raise ErroPagarMe("pagarme_refunded_amount_excede_pago")
        elif status == "refunded":
            refunded_total = paid
        last_refund: Dinheiro | None = None
        last = raw.get("last_transaction")
        if isinstance(last, dict):
            operation = last.get("operation_type")
            last_status = last.get("status")
            succeeded = last.get("success") is True or last_status in {
                "succeeded", "success", "refunded", "captured",
            }
            if operation in {"refund", "partial_refund", "cancel", "partial_cancel"} and succeeded:
                raw_last_amount = last.get("amount")
                if type(raw_last_amount) is int and raw_last_amount > 0:
                    last_refund = self._dinheiro_centavos(
                        raw_last_amount, campo="last_refund_amount",
                    )
        return CobrancaPagarMe(
            id_externo=charge_id, order_code=order_code, status=status,
            valor=amount, valor_pago=paid,
            valor_estornado_total=refunded_total,
            valor_ultimo_estorno=last_refund,
        )

    def estornar_cobranca(self, *, charge_id: str, expected_order_code: str,
                          amount: Dinheiro, valor_ja_estornado: Dinheiro,
                          valor_ultimo_estorno_ledger: Dinheiro | None = None,
                          idempotency_key: str) -> CobrancaPagarMe:
        charge_id = self._validate_charge_id(charge_id)
        self._validate_reference(expected_order_code)
        cents = self._cents(amount)
        if not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", idempotency_key):
            raise ErroPagarMe("pagarme_estorno_idempotency_key_invalida")
        before = self.consultar_cobranca(
            charge_id=charge_id, expected_order_code=expected_order_code,
        )
        provider_total = before.valor_estornado_total
        if provider_total is not None and provider_total != valor_ja_estornado:
            observed_delta = provider_total - valor_ja_estornado
            if observed_delta == amount:
                return before
            raise ErroPagarMe("pagarme_estorno_divergencia_ledger")
        if (
            provider_total is None
            and before.valor_ultimo_estorno is not None
            and before.valor_ultimo_estorno != valor_ultimo_estorno_ledger
        ):
            raise ErroPagarMe("pagarme_estorno_preexistente_sem_total")
        if before.status not in {"paid", "partially_canceled", "partial_canceled"}:
            raise ErroPagarMe("pagarme_charge_nao_estornavel")
        available = before.valor_pago - valor_ja_estornado
        if amount.valor > available.valor:
            raise ErroPagarMe("pagarme_estorno_excede_saldo")
        self._request(
            "DELETE", f"/charges/{quote(charge_id, safe='')}",
            payload={"amount": cents},
            headers_extra={"Idempotency-Key": idempotency_key},
        )
        after = self.consultar_cobranca(
            charge_id=charge_id, expected_order_code=expected_order_code,
        )
        delta: Dinheiro | None
        if after.valor_estornado_total is not None:
            delta = after.valor_estornado_total - valor_ja_estornado
        elif after.status == "refunded" and amount == available:
            delta = amount
        else:
            delta = after.valor_ultimo_estorno
        if delta is None or delta != amount:
            raise ErroPagarMe("pagarme_estorno_aguardando_reconciliacao")
        return after

    def consultar_pagamento(self, *, reference: str, method: str,
                            amount: Dinheiro) -> LiquidacaoPagarMe:
        reference = self._validate_reference(reference)
        self._method(method)
        response = self._request(
            "GET", "/orders", params={"code": reference, "page": 1, "size": 2},
        )
        data = response.get("data")
        if not isinstance(data, list):
            raise ErroPagarMe("pagarme_orders_invalidos")
        orders = [row for row in data if isinstance(row, dict) and row.get("code") == reference]
        if len(orders) > 1:
            raise ErroPagarMe("pagarme_orders_ambiguos")
        if not orders:
            return LiquidacaoPagarMe(reference, "pendente", amount)
        order = orders[0]
        if order.get("amount") != self._cents(amount):
            raise ErroPagarMe("pagarme_order_valor_divergente")
        state = order.get("status")
        if state in {"pending", "processing"}:
            return LiquidacaoPagarMe(reference, "pendente", amount)
        if state in {"canceled", "failed"}:
            return LiquidacaoPagarMe(reference, "cancelado", amount)
        if state != "paid":
            raise ErroPagarMe("pagarme_status_order_desconhecido")
        charges = order.get("charges")
        if not isinstance(charges, list) or len(charges) != 1:
            raise ErroPagarMe("pagarme_order_charges_ambiguas")
        charge = charges[0]
        if not isinstance(charge, dict) or (
            charge.get("status") != "paid"
            or charge.get("amount") != self._cents(amount)
            or charge.get("paid_amount") != self._cents(amount)
            or not isinstance(charge.get("id"), str)
        ):
            raise ErroPagarMe("pagarme_charge_nao_liquidada")
        last = charge.get("last_transaction")
        if not isinstance(last, dict) or last.get("status") not in {"captured", "paid"}:
            raise ErroPagarMe("pagarme_transacao_nao_capturada")
        return LiquidacaoPagarMe(reference, "pago", amount, charge["id"])
