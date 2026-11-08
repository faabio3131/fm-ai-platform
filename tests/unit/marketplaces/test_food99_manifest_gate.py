from __future__ import annotations

from datetime import datetime, timezone

from core.integracoes.catalogo import CATALOGO_V1
from core.integracoes.modelos import AmbienteIntegracao, ConfiguracaoServicoExterno
from infra.marketplaces.food99_runtime import partner_manifesto_verificado


def _config(*, host: str = "api.partner.test", auth_scheme: str = "bearer"):
    params = {
        "base_url": f"https://{host}",
        "contrato": "opendelivery",
        "versao": "1.0",
        "auth_scheme": auth_scheme,
        "rota_polling": "/v1/events",
        "rota_acknowledgment": "/v1/events/ack",
        "rota_pedido": "/v1/orders/{order_id}",
        "rota_confirmar": "/v1/orders/{order_id}/confirm",
        "rota_pronto": "/v1/orders/{order_id}/ready",
        "rota_cancelar": "/v1/orders/{order_id}/cancel",
        "cancel_motivo_field": "reason",
    }
    return ConfiguracaoServicoExterno(
        configuracao_id="marketplace.pedidos--99food",
        tenant_id="tenant-qa",
        unidade_id="unit-qa",
        servico="marketplace.pedidos",
        provedor="99food",
        conta_externa="partner-qa",
        ambiente=AmbienteIntegracao.HOMOLOGACAO,
        parametros_publicos=tuple(sorted(params.items())),
        finalidades_credenciais=(("api_token", "99food_partner_token"),),
        habilitada=True,
        homologada=True,
        evidencia_homologacao_ref="99food-contract-sha256:qa",
        versao=1,
        atualizado_por="qa",
        correlation_id="corr-99food-qa",
        atualizado_em=datetime.now(timezone.utc),
    )


def test_catalogo_99food_exige_manifesto_e_credencial_do_parceiro():
    spec = CATALOGO_V1.obter("marketplace.pedidos", "99food")
    assert {
        "base_url", "contrato", "versao", "auth_scheme",
        "rota_polling", "rota_acknowledgment", "rota_pedido",
        "rota_confirmar", "rota_pronto", "rota_cancelar",
        "cancel_motivo_field",
    }.issubset(spec.parametros_obrigatorios)
    assert spec.credenciais_obrigatorias == frozenset({"api_token"})


def test_manifesto_99food_exige_aprovacao_da_plataforma(monkeypatch):
    config = _config()
    monkeypatch.delenv("FM_AI_99FOOD_APPROVED_CONTRACT_REF", raising=False)
    monkeypatch.delenv("FM_AI_99FOOD_ALLOWED_HOSTS", raising=False)
    assert partner_manifesto_verificado(config) is False


def test_manifesto_99food_so_aceita_host_allowlisted_e_auth_implementada(monkeypatch):
    ref = "99food-contract-sha256:qa"
    monkeypatch.setenv("FM_AI_99FOOD_APPROVED_CONTRACT_REF", ref)
    monkeypatch.setenv("FM_AI_99FOOD_ALLOWED_HOSTS", "api.partner.test")
    assert partner_manifesto_verificado(_config()) is True
    assert partner_manifesto_verificado(_config(host="attacker.invalid")) is False
    assert partner_manifesto_verificado(_config(auth_scheme="oauth2")) is False
