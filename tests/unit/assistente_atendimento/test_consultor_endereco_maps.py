"""Consultor CEP+número: somente dados fictícios e adaptador fake."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from core.assistente_atendimento.erros import (
    ErroAssistenteAtendimento,
    ErroEnderecoConfirmadoDivergente,
)
from core.integracoes.google_maps import (
    Coordenada,
    ErroGoogleMaps,
    ResultadoGeocodificacao,
)
from core.seguranca.contexto import ContextoExecucao
from infra.assistente_atendimento import entrega_maps
from infra.assistente_atendimento.entrega_maps import (
    ConsultorEnderecoEntregaGoogleMaps,
    CotadorEntregaAssistenteGoogleMaps,
)

CEP = "99999000"
NUMERO = "123"


def _contexto():
    return ContextoExecucao(
        tenant_id="tenant-ficticio",
        unidade_id="unidade-ficticia",
        usuario_id="agente-ficticio",
        papeis=frozenset(),
        permissoes=frozenset(),
        correlation_id="corr-ficticia",
        solicitado_em=datetime.now(timezone.utc),
        origem="teste.ficticio",
        unidades_permitidas=frozenset({"unidade-ficticia"}),
    )


def _candidato(**extra):
    campos = {
        "endereco_formatado": (
            "Rua das Palmeiras Fictícia, 123, Jardim Exemplo, "
            "Cidade Exemplo - SP, 99999-000"
        ),
        "coordenada": Coordenada(latitude=-23.0, longitude=-46.0),
        "place_id": "place-ficticio-1",
        "cep": "99999-000",
        "logradouro": "Rua das Palmeiras Fictícia",
        "numero": NUMERO,
        "bairro": "Jardim Exemplo",
        "cidade": "Cidade Exemplo",
        "uf": "SP",
        "parcial": False,
        "tipo_localizacao": "ROOFTOP",
        "tipos": ("street_address",),
        "quantidade_resultados": 1,
    }
    campos.update(extra)
    return ResultadoGeocodificacao(**campos)


class MapsFake:
    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.consultas = []

    def geocodificar_candidatos(self, endereco):
        self.consultas.append(endereco)
        resposta = self.respostas.pop(0)
        if isinstance(resposta, Exception):
            raise resposta
        return tuple(resposta)


def _consultor(monkeypatch, maps, *, postal=None):
    monkeypatch.setattr(
        entrega_maps,
        "_configuracao_maps_id",
        lambda *_args, **_kwargs: "mapas--google_maps",
    )
    monkeypatch.setattr(
        entrega_maps,
        "FabricaAdaptersExternos",
        lambda **_kwargs: SimpleNamespace(google_maps=lambda **_kw: maps),
    )
    return ConsultorEnderecoEntregaGoogleMaps(
        object(),
        secret_store=object(),
        consulta_postal=postal or (lambda _cep: None),
    )


def test_consulta_cep_numero_chama_adaptador_e_retorna_sugestao(monkeypatch):
    maps = MapsFake([[_candidato()]])
    sugestao = _consultor(monkeypatch, maps).consultar(
        contexto=_contexto(), cep=CEP, numero=NUMERO
    )

    assert maps.consultas == ["99999-000, número 123, Brasil"]
    assert sugestao.logradouro == "Rua das Palmeiras Fictícia"
    assert sugestao.numero == NUMERO
    assert sugestao.tenant_id == "tenant-ficticio"
    assert sugestao.unidade_id == "unidade-ficticia"


def test_dois_compativeis_distintos_e_ambiguo_sem_escolher_primeiro(monkeypatch):
    maps = MapsFake(
        [
            [
                _candidato(),
                _candidato(
                    place_id="place-ficticio-2",
                    logradouro="Rua dos Ipês Fictícia",
                ),
            ]
        ]
    )
    with pytest.raises(ErroAssistenteAtendimento) as erro:
        _consultor(monkeypatch, maps).consultar(
            contexto=_contexto(), cep=CEP, numero=NUMERO
        )
    assert erro.value.codigo == "endereco_maps_ambiguo"
    assert len(maps.consultas) == 1


@pytest.mark.parametrize(
    "candidato,codigo",
    [
        (_candidato(numero="321"), "endereco_maps_numero_divergente"),
        (_candidato(cep="88888-000"), "endereco_maps_cep_divergente"),
        (_candidato(parcial=True), "endereco_maps_parcial"),
        (
            _candidato(tipo_localizacao="RANGE_INTERPOLATED"),
            "endereco_maps_parcial",
        ),
        (_candidato(logradouro=None), "endereco_maps_incompleto"),
    ],
)
def test_resultado_nao_exato_falha_fechado(monkeypatch, candidato, codigo):
    maps = MapsFake([[candidato]])
    with pytest.raises(ErroAssistenteAtendimento) as erro:
        _consultor(monkeypatch, maps).consultar(
            contexto=_contexto(), cep=CEP, numero=NUMERO
        )
    assert erro.value.codigo == codigo


def test_maps_indisponivel_falha_fechado(monkeypatch):
    maps = MapsFake([ErroGoogleMaps("indisponivel")])
    with pytest.raises(ErroAssistenteAtendimento) as erro:
        _consultor(monkeypatch, maps).consultar(
            contexto=_contexto(), cep=CEP, numero=NUMERO
        )
    assert erro.value.codigo == "endereco_maps_indisponivel"
    assert len(maps.consultas) == 1


def test_parcial_usa_postal_so_com_cep_como_ajuda_e_reconsulta_maps(monkeypatch):
    maps = MapsFake(
        [
            [_candidato(logradouro=None, numero=None, tipo_localizacao="APPROXIMATE")],
            [_candidato()],
        ]
    )
    postais = []

    def postal(cep):
        postais.append(cep)
        return {
            "logradouro": "Rua das Palmeiras Fictícia",
            "bairro": "Jardim Exemplo",
            "localidade": "Cidade Exemplo",
            "uf": "SP",
        }

    sugestao = _consultor(monkeypatch, maps, postal=postal).consultar(
        contexto=_contexto(), cep=CEP, numero=NUMERO
    )

    assert postais == [CEP]
    assert len(maps.consultas) == 2
    assert "Rua das Palmeiras Fictícia, 123" in maps.consultas[1]
    assert sugestao.numero == NUMERO


def test_rua_postal_nao_vira_prova_se_segunda_consulta_for_parcial(monkeypatch):
    maps = MapsFake(
        [
            [_candidato(logradouro=None, numero=None, tipo_localizacao="APPROXIMATE")],
            [_candidato(parcial=True, tipo_localizacao="RANGE_INTERPOLATED")],
        ]
    )

    def postal(_cep):
        return {
            "logradouro": "Rua das Palmeiras Fictícia",
            "bairro": "Jardim Exemplo",
            "localidade": "Cidade Exemplo",
            "uf": "SP",
        }

    with pytest.raises(ErroAssistenteAtendimento) as erro:
        _consultor(monkeypatch, maps, postal=postal).consultar(
            contexto=_contexto(), cep=CEP, numero=NUMERO
        )
    assert erro.value.codigo == "endereco_maps_parcial"
    assert len(maps.consultas) == 2


def test_cotacao_vinculada_place_id_nao_cota_outro_imovel(monkeypatch):
    from decimal import Decimal

    from core.delivery.modelos import AreaEntrega, OrigemEntrega

    class MapsCotacaoFake(MapsFake):
        def __init__(self):
            super().__init__(
                [
                    [
                        _candidato(
                            place_id="place-ficticio-b",
                            logradouro="Rua dos Ipês Fictícia",
                        )
                    ]
                ]
            )
            self.rotas = []

        def geocodificar(self, endereco):
            return _candidato(place_id="place-origem-ficticia")

        def calcular_rota(self, *, origem, destino):
            self.rotas.append((origem, destino))
            raise AssertionError("rota de B não deveria ser calculada")

    maps = MapsCotacaoFake()
    monkeypatch.setattr(entrega_maps, "_adapter_maps", lambda *_a, **_k: maps)
    politica = SimpleNamespace(
        obter_origem=lambda **_k: OrigemEntrega(
            tenant_id="tenant-ficticio",
            unidade_id="unidade-ficticia",
            endereco_texto="Rua Origem Fictícia, 1",
        ),
        listar_areas=lambda **_k: [
            AreaEntrega(
                area_id="area-ficticia",
                tenant_id="tenant-ficticio",
                unidade_id="unidade-ficticia",
                nome="Área Exemplo",
                prefixos_cep=("99999",),
                taxa=Decimal("5.00"),
                sla_minutos=30,
                sla_maxutos=45,
                versao=1,
            )
        ],
    )
    monkeypatch.setattr(
        entrega_maps,
        "RepositorioPoliticaEntregaSQLAlchemy",
        lambda _session: politica,
    )
    cotador = CotadorEntregaAssistenteGoogleMaps(object(), secret_store=object())
    with pytest.raises(ErroEnderecoConfirmadoDivergente) as erro:
        cotador.cotar(
            contexto=_contexto(),
            cliente_ref="cliente-ficticio",
            endereco_texto=(
                "Rua das Palmeiras Fictícia, 123, Jardim Exemplo, "
                "Cidade Exemplo - SP, 99999-000"
            ),
            cep_informado=CEP,
            place_id_confirmado="place-ficticio-a",
        )
    assert erro.value.sugestao.place_id == "place-ficticio-b"
    assert erro.value.sugestao.logradouro == "Rua dos Ipês Fictícia"
    assert maps.rotas == []


def test_consulta_so_rua_inclui_numero_coletado(monkeypatch):
    maps = MapsFake([[_candidato()]])
    sugestao = _consultor(monkeypatch, maps).consultar(
        contexto=_contexto(),
        cep=CEP,
        numero=NUMERO,
        endereco_texto="Rua das Palmeiras Fictícia",
    )

    assert len(maps.consultas) == 1
    assert "Rua das Palmeiras Fictícia" in maps.consultas[0]
    assert "número 123" in maps.consultas[0]
    assert "99999-000" in maps.consultas[0]
    assert sugestao.numero == NUMERO


def test_cotacao_formato_br_maps_usa_numero_estruturado_confirmado(monkeypatch):
    from decimal import Decimal

    from core.delivery.modelos import AreaEntrega, OrigemEntrega

    endereco_br = (
        "Rua das Palmeiras Fictícia, 123 - Jardim Exemplo, "
        "Cidade Exemplo - SP, 99999-000, Brasil"
    )

    class MapsCotacaoFake(MapsFake):
        def __init__(self):
            super().__init__(
                [[_candidato(endereco_formatado=endereco_br)]]
            )
            self.rotas = []

        def geocodificar(self, endereco):
            return _candidato(place_id="place-origem-ficticia")

        def calcular_rota(self, *, origem, destino):
            self.rotas.append((origem, destino))
            return SimpleNamespace(distancia_metros=1500, eta_minutos=10)

    maps = MapsCotacaoFake()
    monkeypatch.setattr(entrega_maps, "_adapter_maps", lambda *_a, **_k: maps)
    monkeypatch.setattr(
        entrega_maps,
        "obter_alcance",
        lambda *_a, **_k: SimpleNamespace(validar_rota=lambda _d: None),
    )
    politica = SimpleNamespace(
        obter_origem=lambda **_k: OrigemEntrega(
            tenant_id="tenant-ficticio",
            unidade_id="unidade-ficticia",
            endereco_texto="Rua Origem Fictícia, 1",
        ),
        listar_areas=lambda **_k: [
            AreaEntrega(
                area_id="area-ficticia",
                tenant_id="tenant-ficticio",
                unidade_id="unidade-ficticia",
                nome="Área Exemplo",
                prefixos_cep=("99999",),
                taxa=Decimal("5.00"),
                sla_minutos=30,
                sla_maxutos=45,
                versao=1,
            )
        ],
    )
    monkeypatch.setattr(
        entrega_maps,
        "RepositorioPoliticaEntregaSQLAlchemy",
        lambda _session: politica,
    )
    cotador = CotadorEntregaAssistenteGoogleMaps(object(), secret_store=object())
    cotacao = cotador.cotar(
        contexto=_contexto(),
        cliente_ref="cliente-ficticio",
        endereco_texto=endereco_br,
        cep_informado=CEP,
        numero_confirmado=NUMERO,
        place_id_confirmado="place-ficticio-1",
    )

    assert cotacao.numero == NUMERO
    assert cotacao.place_id == "place-ficticio-1"
    assert len(maps.rotas) == 1



def test_log_consulta_maps_estruturado_sem_pii(monkeypatch, caplog):
    import json
    import logging

    maps = MapsFake(
        [
            [
                _candidato(
                    tipo_localizacao="RANGE_INTERPOLATED",
                    parcial=True,
                    bairro=None,
                )
            ]
        ]
    )
    with caplog.at_level(
        logging.INFO, logger="infra.assistente_atendimento.entrega_maps"
    ), pytest.raises(ErroAssistenteAtendimento):
        _consultor(monkeypatch, maps).consultar(
            contexto=_contexto(), cep=CEP, numero=NUMERO
        )

    registros = [
        json.loads(r.getMessage().removeprefix("consulta_endereco_maps "))
        for r in caplog.records
        if r.getMessage().startswith("consulta_endereco_maps ")
    ]
    assert registros
    ultimo = registros[-1]
    assert ultimo["codigo"] == "endereco_maps_parcial"
    assert ultimo["variante"] == "cep_numero"
    assert ultimo["fallback_postal"] == "sem_logradouro_ou_indisponivel"
    assert ultimo["quantidade_candidatos"] == 1
    candidato = ultimo["candidatos"][0]
    assert candidato["location_type"] == "RANGE_INTERPOLATED"
    assert candidato["partial_match"] is True
    assert candidato["types"] == ["street_address"]
    assert candidato["componentes"]["bairro"] is False
    assert candidato["componentes"]["logradouro"] is True
    assert candidato["cep_confere"] is True
    assert candidato["numero_confere"] is True
    texto_log = caplog.text
    for pii in (CEP, "99999-000", "Palmeiras", "place-ficticio", "Cidade Exemplo"):
        assert pii not in texto_log


def test_log_consulta_maps_motivo_provedor_sanitizado(monkeypatch, caplog):
    import json
    import logging

    maps = MapsFake(
        [ErroGoogleMaps("geocodificacao Google Maps: BILLING_NOT_ENABLED")]
    )
    with caplog.at_level(
        logging.INFO, logger="infra.assistente_atendimento.entrega_maps"
    ), pytest.raises(ErroAssistenteAtendimento) as erro:
        _consultor(monkeypatch, maps).consultar(
            contexto=_contexto(), cep=CEP, numero=NUMERO
        )

    assert erro.value.codigo == "endereco_maps_indisponivel"
    registros = [
        json.loads(r.getMessage().removeprefix("consulta_endereco_maps "))
        for r in caplog.records
        if r.getMessage().startswith("consulta_endereco_maps ")
    ]
    assert registros[-1]["codigo"] == "endereco_maps_indisponivel"
    assert registros[-1]["motivo_provedor"] == "BILLING_NOT_ENABLED"
    assert CEP not in caplog.text
