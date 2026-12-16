"""Simulador desligado por padrão e sem acesso público."""

from __future__ import annotations

from tests.api.test_estoque_http_contract import _infra, _login, _step_up


def test_simulador_desabilitado_por_padrao(monkeypatch):
    monkeypatch.delenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", raising=False)
    _, client = _infra(monkeypatch)
    response = client.post(
        "/v1/admin/assistente-atendimento/simulador",
        json={"mensagem": "Olá!"},
    )
    assert response.status_code == 404
    assert response.json() == {"erro": "simulador.desabilitado"}


def test_simulador_exige_autenticacao_quando_ativado(monkeypatch):
    monkeypatch.setenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", "true")
    _, client = _infra(monkeypatch)
    response = client.post(
        "/v1/admin/assistente-atendimento/simulador",
        json={"mensagem": "Olá!"},
    )
    assert response.status_code in (401, 403)
    assert response.status_code != 200


def test_simulador_exige_step_up_administrativo(monkeypatch):
    monkeypatch.setenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", "true")
    _, client = _infra(monkeypatch)
    _login(client)
    response = client.post(
        "/v1/admin/assistente-atendimento/simulador",
        json={"mensagem": "Olá!"},
    )
    assert response.status_code == 403
    assert response.json()["erro"] == "seguranca.admin_step_up_exigido"


def test_simulador_conecta_router_real_sem_enviar_whatsapp(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", "true")
    calls = []

    class RouterDeTeste:
        def executar(self, solicitacao):
            calls.append(solicitacao)
            return SimpleNamespace(
                conteudo="Posso apresentar categorias, sem inventar preços.",
                provider="gemini",
                model="gemini-modelo-de-teste",
                fallback_used=False,
            )

    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.construir_ai_model_router",
        lambda **_: RouterDeTeste(),
    )
    _, client = _infra(monkeypatch)
    _login(client)
    _step_up(client)
    response = client.post(
        "/v1/admin/assistente-atendimento/simulador",
        json={"mensagem": "Quais opções há?"},
    )
    assert response.status_code == 200
    assert response.json()["provedor"] == "gemini"
    assert response.json()["fallback"] is False
    assert len(calls) == 1


def test_simulador_consulta_maps_para_cep_e_numero_sem_confirmar_numero(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", "true")
    requisicoes_maps = []
    prompts = []

    class RouterFake:
        def executar(self, solicitacao):
            prompts.append(solicitacao.conteudo)
            return SimpleNamespace(
                conteudo="Confirme o logradouro e o número.",
                provider="openai",
                model="teste",
                fallback_used=False,
            )

    class MapsFake:
        def geocodificar(self, endereco):
            requisicoes_maps.append(endereco)
            return SimpleNamespace(
                cep="99999-000",
                logradouro="Rua de Teste",
                bairro="Bairro Exemplo",
                endereco_formatado="Rua de Teste, Bairro Exemplo, Brasil",
            )

    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.construir_ai_model_router",
        lambda **_: RouterFake(),
    )
    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.FabricaAdaptersExternos",
        lambda **_: SimpleNamespace(google_maps=lambda **__: MapsFake()),
    )
    _, client = _infra(monkeypatch)
    _login(client)
    _step_up(client)
    response = client.post(
        "/v1/admin/assistente-atendimento/simulador",
        json={"mensagem": "Quero entrega no CEP 99999000 número 123."},
    )
    assert response.status_code == 200
    assert response.json()["maps_status"] == "endereco_aproximado"
    assert requisicoes_maps == ["99999-000, Brasil"]
    assert "Rua de Teste" in prompts[0]
    assert "o número NÃO foi validado" in prompts[0]


def test_simulador_reutiliza_cep_do_historico_sem_inventar_endereco(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", "true")
    consultas = []
    prompts = []

    class RouterFake:
        def executar(self, solicitacao):
            prompts.append(solicitacao.conteudo)
            return SimpleNamespace(
                conteudo="Não consegui confirmar o endereço.",
                provider="openai",
                model="teste",
                fallback_used=False,
            )

    class MapsFake:
        def geocodificar(self, endereco):
            consultas.append(endereco)
            return SimpleNamespace(cep=None, logradouro=None, endereco_formatado=None)

    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.construir_ai_model_router",
        lambda **_: RouterFake(),
    )
    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.FabricaAdaptersExternos",
        lambda **_: SimpleNamespace(google_maps=lambda **__: MapsFake()),
    )
    _, client = _infra(monkeypatch)
    _login(client)
    _step_up(client)
    response = client.post(
        "/v1/admin/assistente-atendimento/simulador",
        json={
            "mensagem": "O número é 123.",
            "historico": ["Quero entrega no CEP 99999000."],
        },
    )
    assert response.status_code == 200
    assert response.json()["maps_status"] == "resultado_incompleto"
    assert consultas == ["99999-000, Brasil"]
    assert "O número é 123." in prompts[0]
    assert "Nenhum endereço foi verificado" in prompts[0]


def test_simulador_preserva_localidade_parcial_sem_inventar_logradouro(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", "true")
    prompts = []

    class RouterFake:
        def executar(self, solicitacao):
            prompts.append(solicitacao.conteudo)
            return SimpleNamespace(
                conteudo="Por favor confirme sua rua.",
                provider="gemini",
                model="teste",
                fallback_used=False,
            )

    class MapsFake:
        def geocodificar(self, endereco):
            assert endereco == "99999-000, Brasil"
            return SimpleNamespace(
                cep=None,
                logradouro=None,
                bairro=None,
                endereco_formatado="Caieiras, SP, Brasil",
            )

    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.construir_ai_model_router",
        lambda **_: RouterFake(),
    )
    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.FabricaAdaptersExternos",
        lambda **_: SimpleNamespace(google_maps=lambda **__: MapsFake()),
    )
    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao._logradouro_por_cep",
        lambda cep: None,
    )
    _, client = _infra(monkeypatch)
    _login(client)
    _step_up(client)
    response = client.post(
        "/v1/admin/assistente-atendimento/simulador",
        json={"mensagem": "Entrega no CEP 99999-000, número 123."},
    )
    assert response.status_code == 200
    assert response.json()["maps_status"] == "localidade_sem_rua"
    assert "Nenhum logradouro foi identificado" in prompts[0]


def test_simulador_rejeita_cep_divergente_do_google(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", "true")
    prompts = []

    class RouterFake:
        def executar(self, solicitacao):
            prompts.append(solicitacao.conteudo)
            return SimpleNamespace(
                conteudo="Não consegui confirmar.",
                provider="gemini",
                model="teste",
                fallback_used=False,
            )

    class MapsFake:
        def geocodificar(self, endereco):
            return SimpleNamespace(
                cep="99999-999",
                logradouro="Rua Errada",
                bairro=None,
                endereco_formatado="Rua Errada",
            )

    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.construir_ai_model_router",
        lambda **_: RouterFake(),
    )
    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.FabricaAdaptersExternos",
        lambda **_: SimpleNamespace(google_maps=lambda **__: MapsFake()),
    )
    _, client = _infra(monkeypatch)
    _login(client)
    _step_up(client)
    response = client.post(
        "/v1/admin/assistente-atendimento/simulador",
        json={"mensagem": "Entrega no CEP 99999-000 número 123."},
    )
    assert response.status_code == 200
    assert response.json()["maps_status"] == "cep_divergente"
    assert "Rua Errada" not in prompts[0]


def test_simulador_complementa_rua_via_cep_quando_maps_so_localidade(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", "true")
    mensagens = []

    class RouterFake:
        def executar(self, solicitacao):
            mensagens.append(solicitacao.conteudo)
            return SimpleNamespace(
                conteudo="Confirme a rua e número.",
                provider="openai",
                model="teste",
                fallback_used=False,
            )

    class MapsFake:
        def geocodificar(self, endereco):
            assert endereco == "99999-000, Brasil"
            return SimpleNamespace(
                cep="99999-000",
                logradouro=None,
                endereco_formatado="Jardim Exemplo, Cidade Exemplo - SP",
            )

    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.construir_ai_model_router",
        lambda **_: RouterFake(),
    )
    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.FabricaAdaptersExternos",
        lambda **_: SimpleNamespace(google_maps=lambda **__: MapsFake()),
    )
    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao._logradouro_por_cep",
        lambda cep: {
            "logradouro": "Rua das Palmeiras Fictícia",
            "bairro": "Jardim Exemplo",
            "localidade": "Cidade Exemplo",
            "uf": "SP",
        },
    )
    _, client = _infra(monkeypatch)
    _login(client)
    _step_up(client)
    response = client.post(
        "/v1/admin/assistente-atendimento/simulador",
        json={"mensagem": "Entrega no CEP 99999-000, número 123."},
    )
    assert response.status_code == 200
    assert response.json()["maps_status"] == "logradouro_cep_maps_localidade"
    assert "Rua das Palmeiras Fictícia" in mensagens[0]
    assert "Base postal ViaCEP (não Google Maps)" in mensagens[0]
    assert "não geocodificado" in mensagens[0]


def test_lookup_cep_descarta_divergente_e_redirect(monkeypatch):
    from http_api.assistente_simulador_homologacao import _logradouro_por_cep

    class RespostaFake:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "cep": "99999-999",
                "logradouro": "Rua Inventada",
                "bairro": "X",
                "localidade": "Y",
                "uf": "SP",
            }

    def fake_get(url, *, timeout, allow_redirects):
        assert url == "https://viacep.com.br/ws/99999000/json/"
        assert timeout == 3 and allow_redirects is False
        return RespostaFake()

    monkeypatch.setattr("infra.integracoes.consulta_postal.requests.get", fake_get)
    assert _logradouro_por_cep("99999-000") is None


def test_confirmacao_curta_avanca_sem_reconsultar_maps_nem_ia(monkeypatch):
    monkeypatch.setenv("FM_AI_ASSISTENTE_SIMULADOR_ENABLED", "true")

    def nao_executar(**_kwargs):
        raise AssertionError("IA não deve ser chamada após confirmação explícita")

    monkeypatch.setattr(
        "http_api.assistente_simulador_homologacao.construir_ai_model_router",
        nao_executar,
    )
    _, client = _infra(monkeypatch)
    _login(client)
    _step_up(client)
    for resposta_cliente in ("sim correto", "sim, está correto", "confirmo"):
        response = client.post(
            "/v1/admin/assistente-atendimento/simulador",
            json={
                "mensagem": resposta_cliente,
                "historico": [
                    "Quero entrega no CEP 99999-000, número 123",
                    "O endereço é Rua das Palmeiras Fictícia, nº 123, Cidade Exemplo. Confirma?",
                ],
            },
        )
        assert response.status_code == 200
        resultado = response.json()
        assert resultado["maps_status"] == "endereco_confirmado_cliente"
        assert resultado["endereco_confirmado_cliente"] is True
        assert resultado["latencia_ia_ms"] == 0
        assert "quais produtos" in resultado["resposta"]
        assert "Não será necessário repetir" in resultado["resposta"]
