"""Fase C / C1: contratos atendente <-> Gerente Core, flag desligada."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from application.assistente_core_consulta import (
    PortaConsultaCore,
    leitor_disponibilidade_sqlalchemy,
)
from core.assistente_atendimento.contratos_core import (
    ConsentimentoCliente,
    ConsultaCore,
    DisponibilidadeItem,
    EscopoConsultaCore,
    RespostaConsultaCore,
    ResultadoConsulta,
    SolicitacaoConsultaCore,
)
from core.assistente_atendimento.erros import ErroAssistenteAtendimento
from core.assistente_atendimento.flags import fase_c_core_enabled

ESCOPO = EscopoConsultaCore(tenant_id="krd-abc", unidade_id="unit-1")


def _solicitacao(**kwargs) -> SolicitacaoConsultaCore:
    base = {"consulta": ConsultaCore.DISPONIBILIDADE_PRODUTOS, "escopo": ESCOPO}
    base.update(kwargs)
    return SolicitacaoConsultaCore(**base)


def test_flag_nasce_desligada(monkeypatch):
    monkeypatch.delenv("FM_AI_FASE_C_CORE_V1", raising=False)
    assert fase_c_core_enabled() is False
    monkeypatch.setenv("FM_AI_FASE_C_CORE_V1", "1")
    assert fase_c_core_enabled() is True


def test_desligada_nao_muda_comportamento():
    porta = PortaConsultaCore(habilitada=lambda: False)
    resposta = porta.consultar(_solicitacao(produto_ids=("p1",)))
    assert resposta.resultado is ResultadoConsulta.DESLIGADO
    assert resposta.disponibilidade == ()


def test_disponibilidade_ok_com_leitor():
    porta = PortaConsultaCore(
        habilitada=lambda: True,
        leitor_disponibilidade=lambda s: tuple(
            DisponibilidadeItem(produto_id=pid, disponivel=pid != "p2")
            for pid in s.produto_ids
        ),
    )
    resposta = porta.consultar(_solicitacao(produto_ids=("p1", "p2")))
    assert resposta.resultado is ResultadoConsulta.OK
    assert [i.disponivel for i in resposta.disponibilidade] == [True, False]


def test_falha_do_leitor_degrada_sem_silencio():
    def explode(_s):
        raise RuntimeError("boom")

    porta = PortaConsultaCore(habilitada=lambda: True, leitor_disponibilidade=explode)
    resposta = porta.consultar(_solicitacao(produto_ids=("p1",)))
    assert resposta.resultado is ResultadoConsulta.DEGRADADO
    assert resposta.motivo_degradacao == "falha_consulta"


def test_consentimento_fail_closed():
    porta = PortaConsultaCore(habilitada=lambda: True)
    for consentimento in (
        ConsentimentoCliente.AUSENTE,
        ConsentimentoCliente.REVOGADO,
        ConsentimentoCliente.AMBIGUO,
    ):
        resposta = porta.consultar(
            _solicitacao(
                consulta=ConsultaCore.CONTEXTO_CLIENTE_AUTORIZADO,
                contact_ref="contact://cliente-1",
                consentimento=consentimento,
            )
        )
        assert resposta.resultado is ResultadoConsulta.NEGADO_CONSENTIMENTO


def test_cota_esgotada_degrada():
    porta = PortaConsultaCore(
        habilitada=lambda: True,
        verificador_cota=lambda *_a: False,
        leitor_disponibilidade=lambda s: (),
    )
    resposta = porta.consultar(_solicitacao(produto_ids=("p1",)))
    assert resposta.resultado is ResultadoConsulta.NEGADO_COTA


def test_telefone_em_claro_nao_entra_no_contrato():
    with pytest.raises(ErroAssistenteAtendimento):
        _solicitacao(
            consulta=ConsultaCore.STATUS_PEDIDO_CLIENTE,
            contact_ref="+5511999999999",
            consentimento=ConsentimentoCliente.VALIDO,
        )


def test_papel_diferente_de_atendimento_negado():
    with pytest.raises(ErroAssistenteAtendimento):
        EscopoConsultaCore(tenant_id="krd-abc", unidade_id="unit-1", papel="dono")


def test_consulta_fora_da_allowlist_negada():
    with pytest.raises(ErroAssistenteAtendimento):
        _solicitacao(consulta="pausar_produto")  # tool operacional do dono


def test_auditoria_sem_pii():
    registros = []
    porta = PortaConsultaCore(
        habilitada=lambda: True,
        leitor_disponibilidade=lambda s: (),
        registrador_auditoria=registros.append,
    )
    porta.consultar(_solicitacao(produto_ids=("p1",)))
    assert len(registros) == 1
    dados = registros[0].como_dict()
    assert set(dados) == {
        "consulta",
        "tenant_id",
        "unidade_id",
        "capability",
        "resultado",
        "latencia_ms",
    }
    texto = str(dados).casefold()
    for proibido in ("telefone", "nome", "endereco", "prompt", "contact://"):
        assert proibido not in texto


def test_resumo_com_pii_negado_e_faixa_invalida():
    with pytest.raises(ErroAssistenteAtendimento):
        RespostaConsultaCore(
            consulta=ConsultaCore.CONTEXTO_CLIENTE_AUTORIZADO,
            resultado=ResultadoConsulta.OK,
            resumo_contexto=(("telefone", "x"),),
        )
    with pytest.raises(ErroAssistenteAtendimento):
        RespostaConsultaCore(
            consulta=ConsultaCore.TEMPO_PREPARO_COZINHA,
            resultado=ResultadoConsulta.OK,
            preparo_minutos_min=50,
            preparo_minutos_max=30,
        )


class _SessaoFake:
    """Sessao minima: scalars().all() devolve os IDs pausados."""

    def __init__(self, pausados):
        self._pausados = pausados

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def scalars(self, _stmt):
        return SimpleNamespace(all=lambda: list(self._pausados))


def test_disponibilidade_nunca_inventa_produto_fora_do_catalogo():
    # Catalogo da unidade: p1 vendavel, p-pausado pausado. Produto de
    # outra unidade e inexistente nao estao no catalogo desta unidade.
    catalogo = [
        SimpleNamespace(id="p1", nome="Pizza Mussarela", preco_venda="49.90"),
        SimpleNamespace(id="p-pausado", nome="Pizza Calabresa", preco_venda="54.90"),
    ]
    leitor = leitor_disponibilidade_sqlalchemy(
        session_factory=lambda: _SessaoFake(["p-pausado"]),
        listar_catalogo=lambda _s, **_kw: catalogo,
    )
    itens = leitor(
        _solicitacao(
            produto_ids=("p1", "p-pausado", "p-outra-unidade", "p-inexistente")
        )
    )
    assert [(i.produto_id, i.disponivel) for i in itens] == [
        ("p1", True),
        ("p-pausado", False),
        ("p-outra-unidade", False),
        ("p-inexistente", False),
    ]


def test_falha_do_verificador_de_cota_degrada_com_auditoria():
    chamadas_leitor = []
    registros = []

    def verificador_quebrado(*_a):
        raise TimeoutError("cota fora do ar")

    porta = PortaConsultaCore(
        habilitada=lambda: True,
        verificador_cota=verificador_quebrado,
        leitor_disponibilidade=lambda s: chamadas_leitor.append(s) or (),
        registrador_auditoria=registros.append,
    )
    resposta = porta.consultar(_solicitacao(produto_ids=("p1",)))
    assert resposta.resultado is ResultadoConsulta.DEGRADADO
    assert resposta.motivo_degradacao == "falha_verificacao_cota"
    assert chamadas_leitor == []  # leitor nao e chamado
    assert len(registros) == 1  # auditoria roda mesmo na falha
    assert registros[0].resultado is ResultadoConsulta.DEGRADADO
