"""Regressão 15/12/2026 (demo Bom Rango): saudação, pedido genérico,
variação natural e carrinho vazio da IA não podem virar handoff imediato.
Ambiguidade persistente após esclarecimento continua fail-closed.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

from application.assistente_atendimento_runtime import ResultadoRuntimeAssistente
from application.assistente_channel_runtime import RuntimeCanalWhatsAppV1
from core.assistente_atendimento.atendimento_modelos import (
    EstadoAtendimento,
    ProdutoCatalogoAtendimento,
    ResultadoAtendimento,
)
from core.assistente_atendimento.atendimento_servicos import (
    ServicoAssistenteAtendimento,
)
from core.assistente_atendimento.contexto import (
    ClienteAtendimento,
    ContextoAtendimento,
    TipoClienteAtendimento,
)
from core.assistente_atendimento.entradas import EntradaAtendimento, ModalidadeEntrada
from core.seguranca.contexto import ContextoExecucao

CARDAPIO = (
    ("Pizza Mussarela", "49.90"),
    ("Pizza Calabresa", "54.90"),
    ("Pizza Portuguesa", "59.90"),
    ("Pizza Frango com Catupiry", "59.90"),
    ("Pizza Marguerita", "52.90"),
    ("Esfiha de Carne", "8.90"),
    ("Refrigerante 2L", "14.90"),
    ("Suco Natural 500ml", "12.90"),
)


class CheckoutFake:
    def executar(self, **_kwargs):  # pragma: no cover - não deve ser chamado
        raise AssertionError("checkout não deveria executar")


class HandoffFake:
    def __init__(self) -> None:
        self.chamadas = []

    def registrar(self, **kwargs) -> None:
        self.chamadas.append(kwargs)


def _contexto() -> ContextoAtendimento:
    return ContextoAtendimento(
        contexto_execucao=ContextoExecucao(
            tenant_id="tenant-a",
            unidade_id="unidade-a",
            usuario_id="agente-atendimento",
            papeis=frozenset(),
            permissoes=frozenset(),
            correlation_id="corr-1",
            solicitado_em=datetime.now(timezone.utc),
            origem="teste.esclarecimento",
            unidades_permitidas=frozenset({"unidade-a"}),
        ),
        conversa_id="conv-1",
        canal="whatsapp",
        cliente=ClienteAtendimento(
            tipo=TipoClienteAtendimento.NOVO, cliente_ref=None
        ),
    )


def _catalogo() -> tuple[ProdutoCatalogoAtendimento, ...]:
    return tuple(
        ProdutoCatalogoAtendimento(
            produto_id=f"prod-{i}",
            tenant_id="tenant-a",
            unidade_id="unidade-a",
            nome=nome,
            preco=Decimal(preco),
        )
        for i, (nome, preco) in enumerate(CARDAPIO)
    )


def _raw(itens, modalidade="indefinida", endereco=None) -> str:
    return json.dumps(
        {
            "cliente_nome": "Cliente",
            "itens": [
                {"nome_produto": nome, "quantidade": qtd} for nome, qtd in itens
            ],
            "resposta_cliente": "resumo",
            "modalidade": modalidade,
            "endereco_texto": endereco,
        },
        ensure_ascii=False,
    )


def _interpretar(raw: str):
    handoff = HandoffFake()
    srv = ServicoAssistenteAtendimento(checkout=CheckoutFake(), handoff=handoff)
    resultado = srv.interpretar(
        contexto=_contexto(),
        entrada=EntradaAtendimento(
            mensagem_id="msg-1",
            modalidade=ModalidadeEntrada.TEXTO,
            texto_original="mensagem",
        ),
        raw_ia=raw,
        catalogo=_catalogo(),
    )
    return resultado, handoff


def test_saudacao_sem_item_apresenta_cardapio_sem_handoff():
    resultado, handoff = _interpretar(_raw([]))
    assert resultado.estado is EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO
    assert "Pizza Mussarela" in resultado.mensagem
    assert "R$ 49.90" in resultado.mensagem
    assert handoff.chamadas == []


def test_pedido_generico_lista_candidatos_sem_handoff():
    resultado, handoff = _interpretar(_raw([("pizza", 1)], modalidade="entrega"))
    assert resultado.estado is EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO
    for sabor in ("Mussarela", "Calabresa", "Portuguesa", "Marguerita"):
        assert sabor in resultado.mensagem
    assert "Esfiha" not in resultado.mensagem
    assert resultado.carrinho is None
    assert handoff.chamadas == []
    # Modalidade já informada fica preservada para a próxima mensagem.
    assert ("pedido_pendente", "modalidade entrega") in resultado.auditoria


def test_variacao_natural_resolve_para_item_exato():
    resultado, handoff = _interpretar(
        _raw([("pizza de mussarela", 1)], modalidade="entrega")
    )
    assert resultado.carrinho is not None
    assert resultado.carrinho.itens[0].nome_produto == "Pizza Mussarela"
    assert resultado.carrinho.total == Decimal("49.90")
    assert handoff.chamadas == []


def test_item_inexistente_esclarece_com_cardapio_real():
    resultado, handoff = _interpretar(_raw([("sushi", 1)]))
    assert resultado.estado is EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO
    assert "Pizza Mussarela" in resultado.mensagem
    assert resultado.carrinho is None
    assert handoff.chamadas == []


def test_item_exato_continua_funcionando():
    resultado, handoff = _interpretar(
        _raw([("Pizza Mussarela", 1)], modalidade="retirada")
    )
    assert resultado.carrinho is not None
    assert resultado.carrinho.total == Decimal("49.90")
    assert handoff.chamadas == []


class RuntimeSequenciaFake:
    """Devolve resultados pré-programados e registra as mensagens."""

    def __init__(self, resultados):
        self.resultados = list(resultados)
        self.mensagens = []

    def interpretar_texto(self, **kwargs):
        self.mensagens.append(kwargs["mensagem"])
        return ResultadoRuntimeAssistente(
            contexto=_contexto(), resultado=self.resultados.pop(0)
        )


def _canal(runtime) -> RuntimeCanalWhatsAppV1:
    canal = RuntimeCanalWhatsAppV1.__new__(RuntimeCanalWhatsAppV1)
    canal._runtime = runtime
    canal._handoff = HandoffFake()
    return canal


def _runtime_anterior(auditoria) -> ResultadoRuntimeAssistente:
    return ResultadoRuntimeAssistente(
        contexto=_contexto(),
        resultado=ResultadoAtendimento(
            estado=EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO,
            mensagem="Qual delas você quer?",
            auditoria=auditoria,
        ),
    )


def test_escolha_apos_esclarecimento_fecha_item_com_contexto():
    resolvido = ResultadoAtendimento(
        estado=EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE,
        mensagem="Entendi o pedido",
    )
    runtime = RuntimeSequenciaFake([resolvido])
    canal = _canal(runtime)
    anterior = _runtime_anterior(
        (
            ("esclarecimento", "produto_ambiguo"),
            ("pedido_pendente", "modalidade entrega"),
        )
    )
    novo = canal._avancar(
        runtime=anterior,
        texto="mussarela",
        recipient="5511999999999",
        mensagem_id="msg-2",
        nome_publico="Bom Rango",
    )
    assert novo.resultado.estado is EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE
    assert "modalidade entrega" in runtime.mensagens[0]
    assert "mussarela" in runtime.mensagens[0]
    assert canal._handoff.chamadas == []


def test_ambiguidade_persistente_apos_esclarecimento_faz_handoff():
    ainda_ambiguo = ResultadoAtendimento(
        estado=EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO,
        mensagem="Qual delas você quer?",
        auditoria=(("esclarecimento", "produto_ambiguo"),),
    )
    runtime = RuntimeSequenciaFake([ainda_ambiguo])
    canal = _canal(runtime)
    anterior = _runtime_anterior((("esclarecimento", "produto_ambiguo"),))
    novo = canal._avancar(
        runtime=anterior,
        texto="pizza",
        recipient="5511999999999",
        mensagem_id="msg-2",
        nome_publico="Bom Rango",
    )
    assert novo.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO
    assert (
        novo.resultado.handoff_motivo
        == "produto_nao_resolvido_apos_esclarecimento"
    )
    assert len(canal._handoff.chamadas) == 1
