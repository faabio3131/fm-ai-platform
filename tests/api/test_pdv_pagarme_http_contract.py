"""Pagar.me V5 provider and PDV HTTP contracts — no external calls."""
from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from application import pdv_pagarme
from core.dominio.dinheiro import Dinheiro
from core.pagamentos.modelos_orm import VendaFinanceiraORM
from core.pagamentos.pagarme import AdapterPagarMe, ConfiguracaoPagarMe, ErroPagarMe
from tests.api.test_pdv_http_contract import _headers, _infra, _payload


class FakePagarMe:
    def __init__(self):
        self.links = []
        self.posts = 0
        self.paid = False
        self.bad_amount = False
        self.bad_code = False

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
                    "status": "paid", "amount": amount,
                    "paid_amount": amount,
                    "last_transaction": {"status": "paid"},
                }],
            }]})
        raise AssertionError(f"unexpected {request.method}: {path}")


class Factory:
    def __init__(self, psp: FakePagarMe):
        self.psp = psp
        self.scopes = []

    def construir(self, *, session, tenant_id, unidade_id, servico):
        self.scopes.append((tenant_id, unidade_id, servico))
        return AdapterPagarMe(
            ConfiguracaoPagarMe(api_key="sk_test-qainternal"),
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
