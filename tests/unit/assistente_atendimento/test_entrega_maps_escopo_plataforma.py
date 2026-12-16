"""Cotador de entrega resolve Google Maps no escopo da plataforma.

Maps é PLATFORM_MANAGED (Command/FM): a loja não configura nem
homologa. O cotador só procurava no tenant/unidade da loja e levantava
``google_maps_nao_homologado_no_escopo`` mesmo com a plataforma
homologada — a prova ponta a ponta travava no endereço (16/12/2026).
Regra espelha ``FabricaAdaptersExternos._config_plataforma_ou_legado``:
existindo configuração na plataforma, ela é a única autoridade (sem
fallback silencioso para a loja); sem ela, vale a legada da loja.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from core.integracoes.modelos import ErroConfiguracaoServico
from core.integracoes.platform_scope import (
    FM_PLATFORM_TENANT_ID,
    FM_PLATFORM_UNIT_ID,
)
from core.seguranca.contexto import ContextoExecucao
from infra.assistente_atendimento import entrega_maps

LOJA = ("bom-rango", "unidade-1")
PLATAFORMA = (FM_PLATFORM_TENANT_ID, FM_PLATFORM_UNIT_ID)


def _contexto(tenant_id=LOJA[0], unidade_id=LOJA[1]):
    return ContextoExecucao(
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        usuario_id="agente-atendimento",
        papeis=frozenset(),
        permissoes=frozenset(),
        correlation_id="corr-maps",
        solicitado_em=datetime.now(timezone.utc),
        origem="teste.maps-plataforma",
        unidades_permitidas=frozenset({unidade_id}),
    )


def _config(configuracao_id="mapas--google_maps", *, habilitada=True,
            homologada=True, servico="mapas", provedor="google_maps"):
    return SimpleNamespace(
        configuracao_id=configuracao_id,
        servico=servico,
        provedor=provedor,
        habilitada=habilitada,
        homologada=homologada,
    )


def _instalar_repo(monkeypatch, por_escopo):
    chamadas = []

    class RepoFake:
        def __init__(self, _session):
            pass

        def listar(self, *, tenant_id, unidade_id):
            chamadas.append((tenant_id, unidade_id))
            return list(por_escopo.get((tenant_id, unidade_id), ()))

    monkeypatch.setattr(
        entrega_maps, "RepositorioConfiguracoesExternasSQLAlchemy", RepoFake
    )
    return chamadas


def test_maps_homologado_so_na_plataforma_resolve(monkeypatch):
    chamadas = _instalar_repo(monkeypatch, {PLATAFORMA: [_config()]})
    config_id = entrega_maps._configuracao_maps_id(
        object(), contexto=_contexto()
    )
    assert config_id == "mapas--google_maps"
    assert PLATAFORMA in chamadas


def test_plataforma_vence_legado_da_loja(monkeypatch):
    _instalar_repo(monkeypatch, {
        PLATAFORMA: [_config("mapas--google_maps")],
        LOJA: [_config("legado-loja")],
    })
    assert entrega_maps._configuracao_maps_id(
        object(), contexto=_contexto()
    ) == "mapas--google_maps"


def test_sem_plataforma_vale_legado_da_loja(monkeypatch):
    _instalar_repo(monkeypatch, {LOJA: [_config("legado-loja")]})
    assert entrega_maps._configuracao_maps_id(
        object(), contexto=_contexto()
    ) == "legado-loja"


def test_plataforma_nao_homologada_nao_cai_para_loja(monkeypatch):
    """Plataforma é autoridade única: desabilitada/não homologada lá
    falha fechado, sem fallback silencioso para config da loja."""
    _instalar_repo(monkeypatch, {
        PLATAFORMA: [_config(homologada=False)],
        LOJA: [_config("legado-loja")],
    })
    with pytest.raises(ErroConfiguracaoServico):
        entrega_maps._configuracao_maps_id(object(), contexto=_contexto())


def test_nenhuma_configuracao_falha_fechado(monkeypatch):
    _instalar_repo(monkeypatch, {})
    with pytest.raises(
        ErroConfiguracaoServico,
        match="google_maps_nao_homologado_no_escopo",
    ):
        entrega_maps._configuracao_maps_id(object(), contexto=_contexto())


def test_duas_homologadas_na_plataforma_e_ambiguo(monkeypatch):
    _instalar_repo(monkeypatch, {
        PLATAFORMA: [_config("a"), _config("b")],
    })
    with pytest.raises(
        ErroConfiguracaoServico, match="google_maps_configuracao_ambigua"
    ):
        entrega_maps._configuracao_maps_id(object(), contexto=_contexto())
