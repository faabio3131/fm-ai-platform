"""Contrato HTTP do QR Evolution no web (porta do fluxo Streamlit legado)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.integracoes.modelos import ErroConfiguracaoServico
from core.integracoes.provedores import ErroProvedorExterno
from core.seguranca.permissoes import Papel
from http_api.admin_integracoes import build_admin_integracoes_router
from http_api.auth import AuthSessionRuntime

CONFIG_ID = "mensageria.whatsapp--evolution"
QR = "data:image/png;base64,iVBORw0KGgo="


def _identidade():
    from core.seguranca.autenticacao import IdentidadeUsuario

    return IdentidadeUsuario(
        usuario_id="admin-qr",
        email="admin@test.com",
        senha_hash="hash",
        tenant_id="tenant-qr",
        unidade_id="unidade-qr",
        papeis=frozenset({Papel.ADMINISTRADOR}),
        unidades_permitidas=frozenset({"unidade-qr"}),
        ativo=True,
        acesso_admin_sensivel=True,
    )


@pytest.fixture
def ambiente():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with patch("http_api.admin_integracoes.AplicacaoIntegracoesAdminV1"), patch(
        "http_api.admin_integracoes.ServicoConfiguracoesExternas"
    ) as mock_service_class, patch(
        "http_api.admin_integracoes.EncryptedSQLAlchemySecretStore"
    ), patch(
        "http_api.admin_integracoes.RepositorioConfiguracoesExternasSQLAlchemy"
    ), patch(
        "http_api.admin_integracoes.ProntidaoCredenciaisSQLAlchemy"
    ), patch(
        "http_api.admin_integracoes.RepositorioAuditoriaSQLAlchemy"
    ), patch(
        "http_api.admin_integracoes._criar_adapter_evolution"
    ) as mock_adapter_factory:
        auth = MagicMock(spec=AuthSessionRuntime)
        auth.resolver_identidade = MagicMock(return_value=_identidade())
        auth.admin_status = MagicMock(return_value=(None, True, None))

        configuracao = MagicMock()
        configuracao.servico = "mensageria.whatsapp"
        configuracao.provedor = "evolution"
        configuracao.habilitada = True
        configuracao.parametros = {
            "base_url": "https://evolution.example.com",
            "webhook_url": "https://api.example.com/webhooks/evolution/whatsapp/t/u",
        }
        service = MagicMock()
        service.obter = MagicMock(return_value=configuracao)
        mock_service_class.return_value = service

        adapter = MagicMock()
        adapter.estado = MagicMock(return_value="connecting")
        adapter.obter_qr_code = MagicMock(return_value=QR)
        mock_adapter_factory.return_value = adapter

        app = FastAPI()
        app.include_router(
            build_admin_integracoes_router(
                session_factory=factory, auth_runtime=auth, master_key="test"
            )
        )
        yield TestClient(app), {
            "auth": auth,
            "service": service,
            "configuracao": configuracao,
            "adapter": adapter,
        }


def test_qr_pendente_retorna_imagem_e_configura_webhook(ambiente):
    client, ctx = ambiente
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/qr")
    assert resp.status_code == 200
    assert resp.json() == {"estado": "pendente", "qr_code": QR}
    ctx["adapter"].configurar_webhook.assert_called_once_with(
        "https://api.example.com/webhooks/evolution/whatsapp/t/u"
    )
    ctx["adapter"].criar_instancia.assert_not_called()


def test_qr_ja_conectado_nao_retorna_qr(ambiente):
    client, ctx = ambiente
    ctx["adapter"].estado.return_value = "open"
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/qr")
    assert resp.status_code == 200
    assert resp.json() == {"estado": "conectado", "qr_code": None}
    ctx["adapter"].obter_qr_code.assert_not_called()


def test_qr_instancia_inexistente_cria_instancia(ambiente):
    client, ctx = ambiente
    ctx["adapter"].estado.side_effect = ErroProvedorExterno(
        "instancia Evolution inexistente"
    )
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/qr")
    assert resp.status_code == 200
    assert resp.json()["estado"] == "pendente"
    ctx["adapter"].criar_instancia.assert_called_once_with()


def test_estado_e_desconectar(ambiente):
    client, ctx = ambiente
    ctx["adapter"].estado.return_value = "open"
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/estado")
    assert resp.json() == {"estado": "conectado", "qr_code": None}
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/desconectar")
    assert resp.json() == {"estado": "desconectado", "qr_code": None}
    ctx["adapter"].desconectar.assert_called_once_with()


def test_qr_exige_step_up(ambiente):
    client, ctx = ambiente
    ctx["auth"].admin_status.return_value = (None, False, None)
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/qr")
    assert resp.status_code == 403
    assert resp.json()["erro"] == "seguranca.admin_step_up_exigido"
    ctx["adapter"].estado.assert_not_called()


def test_qr_sem_sessao_retorna_401(ambiente):
    client, ctx = ambiente
    ctx["auth"].resolver_identidade.return_value = None
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/qr")
    assert resp.status_code == 401


def test_qr_config_id_errado_rejeitado(ambiente):
    client, _ = ambiente
    resp = client.post("/v1/admin/integracoes/mensageria.whatsapp--meta/evolution/qr")
    assert resp.status_code == 400
    assert resp.json()["erro"] == "evolution_configuracao_invalida"


def test_qr_desabilitada_rejeitada(ambiente):
    client, ctx = ambiente
    ctx["configuracao"].habilitada = False
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/qr")
    assert resp.status_code == 400
    assert resp.json()["erro"] == "evolution_desabilitada"


def test_qr_nao_configurada_erro_sanitizado(ambiente):
    client, ctx = ambiente
    ctx["service"].obter.side_effect = ErroConfiguracaoServico(
        "configuracao_nao_encontrada"
    )
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/qr")
    assert resp.status_code == 400
    assert resp.json()["erro"] == "configuracao_nao_encontrada"


def test_qr_erro_provedor_generico_sem_segredo(ambiente):
    client, ctx = ambiente
    ctx["adapter"].estado.side_effect = ErroProvedorExterno(
        "Evolution rejeitou requisicao HTTP 401 apikey=SEGREDO-NAO-VAZAR"
    )
    resp = client.post(f"/v1/admin/integracoes/{CONFIG_ID}/evolution/qr")
    assert resp.status_code == 503
    assert resp.json() == {"erro": "evolution_indisponivel"}
    assert "SEGREDO" not in resp.text
