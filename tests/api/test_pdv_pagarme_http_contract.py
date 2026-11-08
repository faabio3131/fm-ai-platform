"""Pagar.me V5 provider and PDV HTTP contracts — no external calls."""
from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from application import pdv_pagarme
from core.dominio.dinheiro import Dinheiro
from core.pagamentos.modelos_orm import PagamentoORM, VendaFinanceiraORM
from core.pagamentos.pagarme import AdapterPagarMe, ConfiguracaoPagarMe, ErroPagarMe
from tests.api.test_pdv_http_contract import _headers, _infra, _payload


class FakePagarMe:
    def __init__(self):
        self.links = []
        self.posts = 0
        self.paid = False
        self.bad_amount = False
        self.bad_code = False
        self.order_code = None
        self.charge_id = "ch_PAGARMEQA0011"
        self.refunded_cents = 0
        self.last_refund_cents = 0
        self.include_refunded_amount = True
        self.refund_keys = set()

    def request(self, request: httpx.Request) -> httpx.Response:
        import base64
        assert request.url.host == "sdx-api.pagar.me"
        key = base64.b64encode(b"sk_test-qainternal:").decode()
        assert request.headers["Authorization"] == "Basic " + key
        path = request.url.path
        if path == "/core/v5/paymentlinks":
            if request.method == "GET":
                name = request.url.params.get("name")
                return httpx.Response(200, json={"data": [
                    link for link in self.links if link["name"] == name
                ]})
            payload = json.loads(request.content)
            assert payload["type"] == "order"
            assert payload["max_paid_sessions"] == 1
            assert payload["max_sessions"] == 1
            self.posts += 1
            self.order_code = payload["order_code"]
            result = {
                **payload,
                "id": "pl_PAGARMEQA0011",
                "url": "https://payment-link.pagar.me/pl_PAGARMEQA0011",
                "status": "active",
            }
            self.links.append(result)
            return httpx.Response(200, json=result)
        if path == "/core/v5/orders":
            code = request.url.params["code"]
            if not self.paid:
                return httpx.Response(200, json={"data": []})
            amount = 2999 if self.bad_amount else 3000
            return httpx.Response(200, json={"data": [{
                "id": "or_qa123456789",
                "code": "bad-code" if self.bad_code else code,
                "status": "paid", "amount": amount,
                "charges": [{
                    "id": self.charge_id,
                    "status": "paid", "amount": amount,
                    "paid_amount": amount,
                    "last_transaction": {"status": "paid"},
                }],
            }]})
        if path == f"/core/v5/charges/{self.charge_id}" and request.method == "GET":
            body = {
                "id": self.charge_id,
                "amount": 3000,
                "paid_amount": 3000,
                "status": "refunded" if self.refunded_cents == 3000 else "paid",
                "currency": "BRL",
                "order": {"code": self.order_code},
                "last_transaction": {
                    "operation_type": "refund" if self.last_refund_cents else "capture",
                    "amount": self.last_refund_cents or 3000,
                    "status": "succeeded" if self.last_refund_cents else "captured",
                    "success": True,
                },
            }
            if self.include_refunded_amount:
                body["refunded_amount"] = self.refunded_cents
            return httpx.Response(200, json=body)
        if path == f"/core/v5/charges/{self.charge_id}" and request.method == "DELETE":
            key = request.headers["Idempotency-Key"]
            amount = json.loads(request.content)["amount"]
            if key not in self.refund_keys:
                self.refund_keys.add(key)
                self.refunded_cents += amount
                self.last_refund_cents = amount
            return httpx.Response(200, json={
                "id": self.charge_id, "status": (
                    "refunded" if self.refunded_cents == 3000 else "paid"
                ),
            })
        raise AssertionError(f"unexpected {request.method}: {path}")


class Factory:
    def __init__(self, psp: FakePagarMe):
        self.psp = psp
        self.scopes = []

    def construir(self, *, session, tenant_id, unidade_id, servico):
        self.scopes.append((tenant_id, unidade_id, servico))
        return AdapterPagarMe(
            ConfiguracaoPagarMe(
                api_key="sk_test-qainternal",
                webhook_token="test-webhook-token-pagarme-1234567890",
            ),
            client=httpx.Client(transport=httpx.MockTransport(self.psp.request)),
        )


@pytest.mark.parametrize("method,service", [
    ("pix", "pagamentos.pix"), ("cartao_credito", "pagamentos.cartao"),
])
def test_checkout_hospedado_pago_so_com_order_charge_confirmados(monkeypatch, method, service):
    engine, _, client = _infra()
    psp = FakePagarMe()
    factory = Factory(psp)
    monkeypatch.setattr(pdv_pagarme, "PagarMeAdapterFactory", lambda: factory)
    checkout = client.post(
        "/v1/pdv/checkout", headers=_headers(),
        json={**_payload(), "metodo_pagamento": method,
              "provedor_pagamento": "pagarme"},
    )
    assert checkout.status_code == 201, checkout.text
    payment = checkout.json()["pagamento"]
    assert payment["provedor"] == "pagarme"
    url = f"/v1/pdv/pagamentos/{payment['id']}"
    created = client.post(url + "/iniciar-checkout-pagarme", headers=_headers())
    assert created.status_code == 201, created.text
    assert created.json()["pagamento_url"].startswith("https://payment-link.pagar.me/")
    replay = client.post(url + "/iniciar-checkout-pagarme", headers=_headers())
    assert replay.status_code == 200, replay.text
    assert psp.posts == 1
    assert client.post(
        url + "/verificar-checkout-pagarme", headers=_headers(),
    ).json()["status_pagamento"] != "pago"
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 0
    psp.paid = True
    paid = client.post(url + "/verificar-checkout-pagarme", headers=_headers())
    assert paid.status_code == 200, paid.text
    assert paid.json()["status_pagamento"] == "pago"
    repeated = client.post(url + "/verificar-checkout-pagarme", headers=_headers())
    assert repeated.status_code == 200, repeated.text
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 1
    assert all(s[2] == service for s in factory.scopes)


def test_pagarme_forge_status_ou_valor_nao_quita(monkeypatch):
    engine, _, client = _infra()
    psp = FakePagarMe()
    factory = Factory(psp)
    monkeypatch.setattr(pdv_pagarme, "PagarMeAdapterFactory", lambda: factory)
    checkout = client.post(
        "/v1/pdv/checkout", headers=_headers(),
        json={**_payload(), "metodo_pagamento": "pix",
              "provedor_pagamento": "pagarme"},
    )
    payment = checkout.json()["pagamento"]["id"]
    url = f"/v1/pdv/pagamentos/{payment}"
    assert client.post(url + "/iniciar-checkout-pagarme", headers=_headers()).status_code == 201
    psp.paid = True
    psp.bad_amount = True
    assert client.post(url + "/verificar-checkout-pagarme", headers=_headers()).status_code == 503
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 0


def test_pagarme_sem_vault_nega_criacao():
    _, _, client = _infra()
    checkout = client.post(
        "/v1/pdv/checkout", headers=_headers(),
        json={**_payload(), "metodo_pagamento": "pix",
              "provedor_pagamento": "pagarme"},
    )
    payment = checkout.json()["pagamento"]["id"]
    response = client.post(
        f"/v1/pdv/pagamentos/{payment}/iniciar-checkout-pagarme", headers=_headers(),
    )
    assert response.status_code == 503, response.text


def test_adapter_rejeita_link_adulterado():
    psp = FakePagarMe()
    adapter = Factory(psp).construir(session=None, tenant_id="qa",
                                     unidade_id="unit", servico="pagamentos.pix")
    result = adapter.criar_link(
        reference="kd-12345678", method="pix", amount=Dinheiro("30.00"),
    )
    assert result.status == "pendente"
    psp.links[0]["cart_settings"]["items"][0]["amount"] = 50
    with pytest.raises(ErroPagarMe):
        adapter.buscar_link(
            reference="kd-12345678", method="pix", amount=Dinheiro("30.00"),
        )


def _create_paid_checkout(client, factory, monkeypatch, method="pix"):
    monkeypatch.setattr(pdv_pagarme, "PagarMeAdapterFactory", lambda: factory)
    checkout = client.post(
        "/v1/pdv/checkout", headers=_headers(),
        json={**_payload(), "metodo_pagamento": method,
              "provedor_pagamento": "pagarme"},
    )
    assert checkout.status_code == 201, checkout.text
    payment_id = checkout.json()["pagamento"]["id"]
    url = f"/v1/pdv/pagamentos/{payment_id}"
    started = client.post(url + "/iniciar-checkout-pagarme", headers=_headers())
    assert started.status_code == 201, started.text
    factory.psp.paid = True
    settled = client.post(url + "/verificar-checkout-pagarme", headers=_headers())
    assert settled.status_code == 200, settled.text
    assert settled.json()["status_pagamento"] == "pago"
    return payment_id, url


def test_pagarme_estorno_parcial_integral_e_replay_idempotente(monkeypatch):
    engine, _, client = _infra()
    psp = FakePagarMe()
    factory = Factory(psp)
    payment_id, url = _create_paid_checkout(client, factory, monkeypatch)

    psp.include_refunded_amount = False
    headers = {**_headers(), "Idempotency-Key": "pagarme-refund-partial-0001"}
    partial = client.post(
        url + "/estornar-pagarme", headers=headers,
        json={"valor": "10.00", "motivo": "Item removido do pedido"},
    )
    assert partial.status_code == 200, partial.text
    assert partial.json()["status_pagamento"] == "estornado_parcial"
    assert partial.json()["valor_estornado"] == "10.00"
    assert psp.refunded_cents == 1000

    replay = client.post(
        url + "/estornar-pagarme", headers=headers,
        json={"valor": "10.00", "motivo": "Item removido do pedido"},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotente"] is True
    assert psp.refunded_cents == 1000

    full = client.post(
        url + "/estornar-pagarme",
        headers={**_headers(), "Idempotency-Key": "pagarme-refund-final-0002"},
        json={"valor": "20.00", "motivo": "Cancelamento do restante"},
    )
    assert full.status_code == 200, full.text
    assert full.json()["status_pagamento"] == "estornado"
    assert full.json()["valor_estornado_total"] == "30.00"
    assert psp.refunded_cents == 3000
    with Session(engine) as session:
        row = session.scalar(select(PagamentoORM).where(PagamentoORM.id == payment_id))
        assert row is not None
        assert Decimal(str(row.valor_estornado)) == Decimal("30.00")


def test_pagarme_webhook_refund_authenticates_and_reconciles_get(monkeypatch):
    psp = FakePagarMe()
    factory = Factory(psp)
    engine, session_factory, client = _infra(pagarme_factory=factory)
    monkeypatch.setattr(pdv_pagarme, "PagarMeAdapterFactory", lambda: factory)
    payment_id, _ = _create_paid_checkout(client, factory, monkeypatch)

    psp.refunded_cents = 1000
    psp.last_refund_cents = 1000
    event = {
        "id": "hook_PAGARME_PARTIAL_0001",
        "type": "charge.partial_canceled",
        "data": {
            "id": psp.charge_id,
            "order": {"code": psp.order_code},
        },
    }
    url = f"/webhooks/pagarme/{_headers()['X-Tenant-ID']}/{_headers()['X-Unit-ID']}/pix"
    with pytest.raises(ErroPagarMe, match="pagarme_webhook_token_invalido"):
        pdv_pagarme.receber_webhook_pagarme(
            tenant_id=_headers()["X-Tenant-ID"],
            unidade_id=_headers()["X-Unit-ID"], servico="pix",
            token="forged-token-00000000000000000000000000000000",
            payload=event, session_factory=session_factory,
            adapter_factory=factory,
        )
    forged = client.post(url + "/forged-token-00000000000000000000000000000000", json=event)
    assert forged.status_code == 401

    token_url = url + "/test-webhook-token-pagarme-1234567890"
    accepted = client.post(token_url, json=event)
    assert accepted.status_code == 200, accepted.text
    replay = client.post(token_url, json=event)
    assert replay.status_code == 200, replay.text
    with Session(engine) as session:
        row = session.scalar(select(PagamentoORM).where(PagamentoORM.id == payment_id))
        assert row is not None
        assert Decimal(str(row.valor_estornado)) == Decimal("10.00")
        assert row.status == "estornado_parcial"

    psp.refunded_cents = 3000
    psp.last_refund_cents = 2000
    full_event = {
        "id": "hook_PAGARME_REFUND_0002",
        "type": "charge.refunded",
        "data": {"id": psp.charge_id, "order": {"code": psp.order_code}},
    }
    completed = client.post(token_url, json=full_event)
    assert completed.status_code == 200, completed.text
    with Session(engine) as session:
        row = session.scalar(select(PagamentoORM).where(PagamentoORM.id == payment_id))
        assert row is not None
        assert Decimal(str(row.valor_estornado)) == Decimal("30.00")
        assert row.status == "estornado"


def test_pagarme_order_paid_webhook_confirma_somente_apos_get_autenticado(monkeypatch):
    psp = FakePagarMe()
    factory = Factory(psp)
    engine, _, client = _infra(pagarme_factory=factory)
    monkeypatch.setattr(pdv_pagarme, "PagarMeAdapterFactory", lambda: factory)
    checkout = client.post(
        "/v1/pdv/checkout", headers=_headers(),
        json={**_payload(), "metodo_pagamento": "pix", "provedor_pagamento": "pagarme"},
    )
    assert checkout.status_code == 201, checkout.text
    payment_id = checkout.json()["pagamento"]["id"]
    url = f"/v1/pdv/pagamentos/{payment_id}"
    started = client.post(url + "/iniciar-checkout-pagarme", headers=_headers())
    assert started.status_code == 201, started.text
    psp.paid = True
    event = {
        "id": "hook_PAGARME_ORDER_PAID_0001",
        "type": "order.paid",
        "data": {"code": psp.order_code},
    }
    callback = (
        f"/webhooks/pagarme/{_headers()['X-Tenant-ID']}/"
        f"{_headers()['X-Unit-ID']}/pix/test-webhook-token-pagarme-1234567890"
    )
    forged = client.post(
        callback.replace("test-webhook-token-pagarme-1234567890",
                         "forged-token-00000000000000000000000000000000"),
        json=event,
    )
    assert forged.status_code == 401
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 0

    accepted = client.post(callback, json=event)
    assert accepted.status_code == 200, accepted.text
    replay = client.post(callback, json=event)
    assert replay.status_code == 200, replay.text
    with Session(engine) as session:
        row = session.scalar(select(PagamentoORM).where(PagamentoORM.id == payment_id))
        assert row is not None
        assert row.status == "pago"
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 1
