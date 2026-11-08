"""99Food transport: contract gate, signed manifest, tenant Vault, polling/ack/commands."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.integracoes.modelos import AmbienteIntegracao, ConfiguracaoServicoExterno
from core.marketplaces.erros import ErroMarketplace
from core.marketplaces.food99_partner import FOOD99_CAPACIDADES_PUBLICAS
from core.marketplaces.modelos import (
    IntegracaoMarketplace,
    PlataformaMarketplace,
    StatusIntegracao,
)
from core.marketplaces.opendelivery import RespostaHttpOpenDelivery
from infra.marketplaces.food99_runtime import (
    _validated_manifest,
    construir_transporte_food99,
    partner_manifesto_verificado,
)
from infra.seguranca.modelos_orm import CredencialReferenciaORM, SecurityBase
from infra.seguranca.segredos_orm import SecretVaultBase, SegredoIntegracaoORM
from infra.seguranca.segredos_sqlalchemy import EncryptedSQLAlchemySecretStore

_ROUTES = {
    "rota_polling": "/partner/v1/events:polling",
    "rota_acknowledgment": "/partner/v1/events/ack",
    "rota_pedido": "/partner/v1/orders/{order_id}",
    "rota_confirmar": "/partner/v1/orders/{order_id}/confirm",
    "rota_pronto": "/partner/v1/orders/{order_id}/ready",
    "rota_cancelar": "/partner/v1/orders/{order_id}/cancel",
}


def _config(*, host="partner.example.org", evidence="contract://partner-approved",
            params=None, tenant="tenant-a", unit="unit-a", enabled=True):
    details = {
        "base_url": "https://" + host,
        "contrato": "Open Delivery partner approved",
        "versao": "partner-v1",
        "auth_scheme": "bearer",
        "cancel_motivo_field": "reason",
        "cancel_code_field": "reasonCode",
        "cancel_code": "OTHER",
        **_ROUTES,
        **(params or {}),
    }
    return ConfiguracaoServicoExterno(
        configuracao_id="99food-merchant",
        tenant_id=tenant, unidade_id=unit,
        servico="marketplace.pedidos", provedor="99food",
        conta_externa="merchant-qa",
        ambiente=AmbienteIntegracao.SANDBOX,
        parametros_publicos=tuple(sorted(details.items())),
        finalidades_credenciais=(("api_token", "partner_api_token"),),
        habilitada=enabled, homologada=bool(evidence),
        evidencia_homologacao_ref=evidence,
        versao=1, atualizado_por="owner-qa",
        correlation_id="corr-qa",
        atualizado_em=datetime.now(timezone.utc),
    )


def _approval(monkeypatch):
    monkeypatch.setenv("FM_AI_99FOOD_APPROVED_CONTRACT_REF", "contract://partner-approved")
    monkeypatch.setenv("FM_AI_99FOOD_ALLOWED_HOSTS", "partner.example.org")


def test_99food_sem_manifesto_oficial_nega_sempre(monkeypatch):
    monkeypatch.delenv("FM_AI_99FOOD_APPROVED_CONTRACT_REF", raising=False)
    monkeypatch.delenv("FM_AI_99FOOD_ALLOWED_HOSTS", raising=False)
    assert not partner_manifesto_verificado(_config())
    with pytest.raises(ErroMarketplace, match="99food_contrato_oficial_aguarda_aprovacao"):
        _validated_manifest(_config())


@pytest.mark.parametrize("changes,code", [
    ({"host": "evil.example.com"}, "99food_host_api_nao_aprovado"),
    ({"evidence": "contract://other"}, "99food_contrato_partner_nao_certificado"),
    ({"params": {"rota_confirmar": "/fake/orders"}}, "99food_manifesto_order_id_invalido"),
    ({"params": {"auth_scheme": "hmac-inventado"}}, "99food_auth_contrato_nao_implementado"),
    ({"params": {"cancel_motivo_field": ""}}, "99food_cancelamento_sem_schema_oficial"),
])
def test_99food_manifesto_falha_fechado_ao_violar_contrato(monkeypatch, changes, code):
    _approval(monkeypatch)
    assert not partner_manifesto_verificado(_config(**changes))
    with pytest.raises(ErroMarketplace, match=code):
        _validated_manifest(_config(**changes))


class FakeHttp:
    def __init__(self):
        self.calls = []

    def request(self, *, method, url, headers=None, json_body=None, timeout_seconds=10.0):
        self.calls.append((method, url, dict(headers or {}), json_body))
        assert url.startswith("https://partner.example.org/partner/v1/")
        assert headers["Authorization"] == "Bearer topsecret-test"
        if url.endswith("/events:polling"):
            return RespostaHttpOpenDelivery(status_code=200, payload=[{
                "id": "event-1", "orderId": "order-1",
                "merchantId": "merchant-qa", "eventType": "CREATED",
                "createdAt": "2026-11-07T14:00:00Z",
            }])
        if url.endswith("/events/ack"):
            assert json_body[0]["id"] == "event-1"
            return RespostaHttpOpenDelivery(status_code=204)
        if url.endswith("/orders/order-1"):
            return RespostaHttpOpenDelivery(status_code=200, payload={
                "id": "order-1", "merchant": {"id": "merchant-qa"},
                "createdAt": "2026-11-07T14:00:00Z",
                "updatedAt": "2026-11-07T14:00:01Z",
                "orderExternalCode": "FOOD-123",
                "status": "CREATED",
                "items": [{"id": "item1", "name": "Produto", "quantity": 1, "unitPrice": 30}],
                "total": {"orderAmount": {"value": 30}},
            })
        if url.endswith("/orders/order-1/confirm"):
            assert json_body["orderExternalCode"] == "FOOD-123"
            return RespostaHttpOpenDelivery(status_code=200, payload={})
        if url.endswith("/orders/order-1/cancel"):
            assert json_body == {"reason": "loja fechada", "reasonCode": "OTHER"}
            return RespostaHttpOpenDelivery(status_code=200, payload={})
        raise AssertionError((method, url))


def test_99food_transport_com_contrato_aprovado_eventos_ack_pedido_cancelamento(monkeypatch):
    _approval(monkeypatch)
    key = Fernet.generate_key()
    monkeypatch.setenv("FM_AI_SECRET_MASTER_KEY", key.decode())
    engine = create_engine("sqlite:///:memory:")
    SecurityBase.metadata.create_all(engine)
    SecretVaultBase.metadata.create_all(engine)
    config = _config()
    with Session(engine) as session:
        ref = "vault:food99-merchant-qa"
        session.add(SegredoIntegracaoORM(
            referencia=ref, tenant_id="tenant-a", unidade_id="unit-a",
            provedor="99food", finalidade="partner_api_token",
            ciphertext=Fernet(key).encrypt(b"topsecret-test").decode(),
            criado_por="owner-qa", correlation_id="corr-qa",
        ))
        session.add(CredencialReferenciaORM(
            tenant_id="tenant-a", unidade_id="unit-a", provedor="99food",
            finalidade="partner_api_token", referencia=ref,
            versao=1, ativa=True, rotacionada_por="owner-qa",
            correlation_id="corr-qa",
        ))
        session.flush()
        transport = construir_transporte_food99(
            session, config, EncryptedSQLAlchemySecretStore(session),
        )
        assert transport.contrato_verificado
        fake = FakeHttp()
        transport.http = fake
        integration = IntegracaoMarketplace(
            integracao_id="99food-merchant",
            tenant_id="tenant-a", unidade_id="unit-a",
            plataforma=PlataformaMarketplace.FOOD99,
            conta_externa="merchant-qa",
            segredo_ref="99food-merchant",
            capacidades=FOOD99_CAPACIDADES_PUBLICAS,
            status=StatusIntegracao.ATIVA,
        )
        ev = transport.receber_eventos(integration, limite=10)
        assert len(ev) == 1 and ev[0].evento_id == "event-1"
        snap = transport.consultar_pedido(integration, "order-1")
        assert snap.merchant_id == "merchant-qa"
        assert snap.total == 30
        transport.reconhecer_eventos(integration, ("event-1",))
        transport.executar_comando(
            integration, "order-1", comando="confirmar",
            idempotency_key="test-confirm",
        )
        transport.executar_comando(
            integration, "order-1", comando="cancelar",
            idempotency_key="test-cancel", motivo="loja fechada",
        )
        assert len(fake.calls) == 6
        alien = IntegracaoMarketplace(
            integracao_id="99food-other",
            tenant_id="tenant-b", unidade_id="unit-b",
            plataforma=PlataformaMarketplace.FOOD99,
            conta_externa="merchant-qa",
            segredo_ref="99food-other",
            capacidades=FOOD99_CAPACIDADES_PUBLICAS,
        )
        with pytest.raises(ErroMarketplace, match="99food_transporte_escopo_divergente"):
            transport.receber_eventos(alien, limite=10)


def test_99food_vault_nao_acessa_outra_unidade(monkeypatch):
    _approval(monkeypatch)
    key = Fernet.generate_key()
    monkeypatch.setenv("FM_AI_SECRET_MASTER_KEY", key.decode())
    engine = create_engine("sqlite:///:memory:")
    SecurityBase.metadata.create_all(engine)
    SecretVaultBase.metadata.create_all(engine)
    with Session(engine) as session, pytest.raises(
        ErroMarketplace, match="99food_credencial_ausente"
    ):
        construir_transporte_food99(
                session, _config(), EncryptedSQLAlchemySecretStore(session),
            )
