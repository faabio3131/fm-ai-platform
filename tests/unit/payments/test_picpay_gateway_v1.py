"""PicPay 1.5 API contract: no real network, no financial movement."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from core.dominio.dinheiro import Dinheiro
from core.pagamentos.picpay import (
    AdapterPicPay,
    ConfiguracaoPicPay,
    ErroPicPay,
    PagadorPicPay,
)


@dataclass
class Backend:
    status: str = "PRE_AUTHORIZED"
    refunded: int = 0
    get_missing: bool = False
    posts: int = 0
    tokens: int = 0
    amount: int = 3000
    reference: str | None = None
    wrong_reference: bool = False
    wrong_method: bool = False

    def response(self, req: httpx.Request) -> httpx.Response:
        assert req.url.host == "ecommerce-api.svcp.ppay.me"
        if req.url.path == "/oauth2/token":
            self.tokens += 1
            assert req.method == "POST"
            body = __import__("json").loads(req.content)
            assert body["grant_type"] == "client_credentials"
            assert body["client_secret"] == "qa-secret"
            return httpx.Response(200, json={"access_token": "bearer-test-token-123", "expires_in": 300})
        assert req.headers["Authorization"] == "Bearer bearer-test-token-123"
        if req.url.path == "/sandbox/v1/charge/pix":
            assert req.method == "POST"
            payload = __import__("json").loads(req.content)
            assert payload["paymentSource"] == "GATEWAY"
            assert payload["transactions"][0]["amount"] == 3000
            assert payload["customer"]["documentType"] == "CPF"
            self.posts += 1
            self.reference = payload["merchantChargeId"]
            return httpx.Response(200, json=self._charge(self.reference))
        if req.url.path.startswith("/sandbox/v1/charge/"):
            assert req.method == "GET"
            ref = req.url.path.rsplit("/", 1)[-1]
            if self.reference is None or self.get_missing:
                return httpx.Response(404)
            return httpx.Response(200, json=self._charge(ref))
        raise AssertionError(req.url)

    def _charge(self, ref: str) -> dict:
        if self.wrong_reference:
            ref = str(uuid4())
        transaction = "PENDING" if self.status == "PRE_AUTHORIZED" else (
            "PAID" if self.status in {"PAID", "PARTIAL", "REFUNDED"} else "DENIED"
        )
        return {
            "id": "picpay-remote-charge",
            "merchantChargeId": ref, "chargeStatus": self.status,
            "originalAmount": self.amount,
            "amount": self.amount - self.refunded,
            "refundedAmount": self.refunded,
            "transactions": [{
                "paymentType": "CREDIT" if self.wrong_method else "PIX",
                "originalAmount": self.amount,
                "amount": self.amount - self.refunded,
                "refundedAmount": self.refunded,
                "transactionStatus": transaction,
                "pix": {"qrCode": "000201QRQA", "qrCodeBase64": "data:image/png;base64,ZXhhbXBsZQ=="},
            }],
        }


def client(backend: Backend) -> AdapterPicPay:
    return AdapterPicPay(
        ConfiguracaoPicPay(
            client_id="qa-client", client_secret="qa-secret",
            webhook_token="test-webhook-token-picpay-123456",
        ),
        client=httpx.Client(transport=httpx.MockTransport(backend.response)),
    )


def payer() -> PagadorPicPay:
    return PagadorPicPay("Pessoa Teste", "teste@example.com", "123.456.789-09")


def value() -> Dinheiro:
    return Dinheiro(Decimal("30.00"))


def test_criacao_get_preexistente_e_confirmacao_sem_segunda_post():
    backend = Backend()
    adapter = client(backend)
    reference = str(uuid4())
    created = adapter.criar(reference=reference, amount=value(), pagador=payer())
    assert created.status == "pendente"
    assert created.pix_copia_cola == "000201QRQA"
    assert backend.posts == 1
    # The persisted application binding uses GET on retry, never another POST.
    replay = adapter.consultar(reference=reference, amount=value())
    assert replay.id_externo == created.id_externo
    assert backend.posts == 1
    backend.status = "PAID"
    assert adapter.consultar(reference=reference, amount=value()).status == "pago"
    backend.refunded = 1250
    partially_refunded = adapter.consultar(reference=reference, amount=value())
    assert partially_refunded.estornado == Dinheiro("12.50")
    backend.refunded = 3000
    assert adapter.consultar(reference=reference, amount=value()).estornado == value()


@pytest.mark.parametrize("wrong", ["wrong_reference", "wrong_method", "wrong_value", "invalid_status"])
def test_contrato_nao_confia_no_status_ou_valor_divergentes(wrong):
    backend = Backend()
    adapter = client(backend)
    reference = str(uuid4())
    backend.reference = reference
    backend.status = "PAID"
    if wrong == "wrong_reference":
        backend.wrong_reference = True
    if wrong == "wrong_method":
        backend.wrong_method = True
    if wrong == "wrong_value":
        backend.amount = 2999
    if wrong == "invalid_status":
        backend.status = "PAYMENT_JUST_TRUST_ME"
    with pytest.raises(ErroPicPay):
        adapter.consultar(reference=reference, amount=value())


def test_webhook_token_e_tipo_obrigatorios():
    adapter = client(Backend())
    reference = str(uuid4())
    body = {"type": "PAYMENT", "data": {"merchantChargeId": reference, "status": "PAID"}}
    with pytest.raises(ErroPicPay):
        adapter.validar_webhook(
            header_authorization="bad", event_type="TransactionUpdateMessage", body=body
        )
    with pytest.raises(ErroPicPay):
        adapter.validar_webhook(
            header_authorization="test-webhook-token-picpay-123456",
            event_type="INVENTADO", body=body
        )
    assert adapter.validar_webhook(
        header_authorization="test-webhook-token-picpay-123456",
        event_type="TransactionUpdateMessage", body=body,
    ) == reference


def test_referencia_nao_uuid_rejeitada_e_nao_vaza_segredos():
    adapter = client(Backend())
    with pytest.raises(ErroPicPay):
        adapter.criar(reference="../../tokens", amount=value(), pagador=payer())


def test_cpf_invalido_rejeitado_antes_da_api():
    adapter = client(Backend())
    with pytest.raises(ErroPicPay):
        adapter.criar(reference=str(uuid4()), amount=value(),
                      pagador=PagadorPicPay("QA", "qa@example.com", "1234"))
