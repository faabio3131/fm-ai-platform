"""PicPay Pix: full FastAPI checkout => persisted binding => authenticated GET => sale once."""
from __future__ import annotations

from decimal import Decimal

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from application import pdv_picpay
from core.pagamentos.modelos_orm import PagamentoORM, VendaFinanceiraORM
from core.pagamentos.picpay import AdapterPicPay, ConfiguracaoPicPay
from tests.api.test_pdv_http_contract import _headers, _infra, _payload


class FakePSP:
    def __init__(self):
        self.ref: str | None = None
        self.calls_post = 0
        self.state = "PRE_AUTHORIZED"
        self.refunded = 0
        self.force_bad_amount = False

    def transport(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "token-qa-picpay-123"})
        assert request.headers["Authorization"] == "Bearer token-qa-picpay-123"
        if request.method == "POST" and request.url.path == "/sandbox/v1/charge/pix":
            import json
            payload = json.loads(request.content)
            self.ref = payload["merchantChargeId"]
            self.calls_post += 1
            return httpx.Response(200, json=self.charge())
        if request.method == "GET" and request.url.path.startswith("/sandbox/v1/charge/"):
            if self.ref is None:
                return httpx.Response(404)
            return httpx.Response(200, json=self.charge())
        raise AssertionError(f"PSP URL inesperada {request.method} {request.url}")

    def charge(self):
        amount = 2999 if self.force_bad_amount else 3000
        return {
            "id": "remote-qa-picpay",
            "merchantChargeId": self.ref,
            "chargeStatus": self.state,
            "originalAmount": amount,
            "amount": amount - self.refunded,
            "refundedAmount": self.refunded,
            "transactions": [{
                "paymentType": "PIX",
                "originalAmount": amount,
                "amount": amount - self.refunded,
                "refundedAmount": self.refunded,
                "transactionStatus": (
                    "PENDING" if self.state == "PRE_AUTHORIZED" else "PAID"
                ),
                "pix": {"qrCode": "000201PICPayTEST", "qrCodeBase64": "data:image/png;base64,WA=="},
            }],
        }


class Factory:
    def __init__(self, psp: FakePSP):
        self.psp = psp
        self.scopes = []

    def construir(self, *, session, tenant_id, unidade_id, servico):
        self.scopes.append((tenant_id, unidade_id, servico))
        return AdapterPicPay(
            ConfiguracaoPicPay(
                client_id="client-qa", client_secret="secret-qa",
                webhook_token="test-webhook-token-picpay-123456",
            ),
            client=httpx.Client(transport=httpx.MockTransport(self.psp.transport)),
        )


def _checkout(client, key="e27bbf41-9610-4eb1-8678-d7c7727c10c1"):
    response = client.post(
        "/v1/pdv/checkout", headers=_headers(key),
        json={**_payload(), "metodo_pagamento": "pix", "provedor_pagamento": "picpay"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["pagamento"]["provedor"] == "picpay"
    return response.json()["pagamento"]["id"]


def _payer():
    return {"nome": "Pessoa Teste", "email": "teste@example.com", "documento": "12345678909"}


def test_picpay_pix_checkout_get_paid_venda_unica_replay(monkeypatch):
    engine, _, client = _infra()
    psp = FakePSP()
    factory = Factory(psp)
    monkeypatch.setattr(pdv_picpay, "PicPayAdapterFactory", lambda: factory)
    payment = _checkout(client)
    uri = f"/v1/pdv/pagamentos/{payment}"
    started = client.post(uri + "/iniciar-pix-picpay", headers=_headers(), json=_payer())
    assert started.status_code == 201, started.text
    assert started.json()["pix_copia_cola"] == "000201PICPayTEST"
    repeat = client.post(uri + "/iniciar-pix-picpay", headers=_headers(), json=_payer())
    assert repeat.status_code == 200, repeat.text
    assert psp.calls_post == 1
    pend = client.post(uri + "/verificar-pix-picpay", headers=_headers())
    assert pend.status_code == 200, pend.text
    assert pend.json()["status_pagamento"] != "pago"
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 0
    psp.state = "PAID"
    confirmed = client.post(uri + "/verificar-pix-picpay", headers=_headers())
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status_pagamento"] == "pago"
    repeat_verify = client.post(uri + "/verificar-pix-picpay", headers=_headers())
    assert repeat_verify.status_code == 200, repeat_verify.text
    assert all(scope[2] == "pagamentos.pix" for scope in factory.scopes)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 1


def test_picpay_webhook_spoof_nao_liquida_verdadeiro_consulta_estado(monkeypatch):
    engine, _, client = _infra()
    psp = FakePSP()
    monkeypatch.setattr(pdv_picpay, "PicPayAdapterFactory", lambda: Factory(psp))
    payment = _checkout(client)
    url = f"/v1/pdv/pagamentos/{payment}"
    assert client.post(url + "/iniciar-pix-picpay", headers=_headers(), json=_payer()).status_code == 201
    event = {
        "id": "e63e84a1-fc52-4af3-a0fb-a07c3c79fe28", "type": "PAYMENT",
        "data": {"merchantChargeId": psp.ref, "status": "PAID"},
    }
    fake = client.post("/webhooks/picpay", json=event, headers={
        "Authorization": "forged", "event-type": "TransactionUpdateMessage",
    })
    assert fake.status_code == 401
    still_pending = client.post("/webhooks/picpay", json=event, headers={
        "Authorization": "test-webhook-token-picpay-123456",
        "event-type": "TransactionUpdateMessage",
    })
    assert still_pending.status_code == 200, still_pending.text
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 0
    psp.state = "PAID"
    success = client.post("/webhooks/picpay", json=event, headers={
        "Authorization": "test-webhook-token-picpay-123456",
        "event-type": "TransactionUpdateMessage",
    })
    assert success.status_code == 200, success.text
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 1


def test_picpay_refund_incremental_from_get_only(monkeypatch):
    engine, _, client = _infra()
    psp = FakePSP()
    monkeypatch.setattr(pdv_picpay, "PicPayAdapterFactory", lambda: Factory(psp))
    payment = _checkout(client)
    url = f"/v1/pdv/pagamentos/{payment}"
    assert client.post(url + "/iniciar-pix-picpay", headers=_headers(), json=_payer()).status_code == 201
    psp.state = "PAID"
    assert client.post(url + "/verificar-pix-picpay", headers=_headers()).status_code == 200
    psp.refunded = 500
    first = client.post(url + "/verificar-pix-picpay", headers=_headers())
    assert first.status_code == 200, first.text
    assert first.json()["status_pagamento"] == "estornado_parcial"
    psp.refunded = 3000
    full = client.post(url + "/verificar-pix-picpay", headers=_headers())
    assert full.status_code == 200, full.text
    assert full.json()["status_pagamento"] == "estornado"
    with Session(engine) as session:
        row = session.scalar(select(PagamentoORM).where(PagamentoORM.id == payment))
        assert row is not None
        assert Decimal(row.valor_estornado) == Decimal("30.00")


def test_picpay_falta_credencial_nao_processa_cobranca():
    _, _, client = _infra()
    payment = _checkout(client)
    response = client.post(
        f"/v1/pdv/pagamentos/{payment}/iniciar-pix-picpay",
        headers=_headers(), json=_payer(),
    )
    assert response.status_code == 503, response.text


def test_picpay_get_valor_alterado_nao_liquida(monkeypatch):
    engine, _, client = _infra()
    psp = FakePSP()
    monkeypatch.setattr(pdv_picpay, "PicPayAdapterFactory", lambda: Factory(psp))
    payment = _checkout(client)
    url = f"/v1/pdv/pagamentos/{payment}"
    assert client.post(url + "/iniciar-pix-picpay", headers=_headers(), json=_payer()).status_code == 201
    psp.state = "PAID"
    psp.force_bad_amount = True
    assert client.post(url + "/verificar-pix-picpay", headers=_headers()).status_code == 503
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(VendaFinanceiraORM)) == 0
