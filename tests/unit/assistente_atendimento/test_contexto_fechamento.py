"""Regressões 16/12/2026 (prova Gorete): contexto, números, fechamento.

- dado informado fora do roteiro não é descartado nem reperguntado;
- opções numeradas resolvem pelo número, inválido repete uma vez;
- linguagem de cliente (sem CRM/checkout), resumo com taxa e total;
- handoff humano não repete mensagem (silêncio).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

from application.assistente_atendimento_runtime import (
    ResultadoRuntimeAssistente,
    _prompt_interpretacao,
)
from application.assistente_channel_runtime import RuntimeCanalWhatsAppV1
from core.assistente_atendimento.atendimento_modelos import (
    CarrinhoAtendimento,
    CotacaoEntregaAtendimento,
    EstadoAtendimento,
    ItemCarrinhoAtendimento,
    ModalidadePedidoAtendimento,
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
from core.pagamentos.modelos import MetodoPagamento
from core.seguranca.contexto import ContextoExecucao

CARDAPIO = (
    ("Pizza Mussarela", "49.90"),
    ("Pizza Calabresa", "54.90"),
    ("Suco Natural 500ml", "12.90"),
)


class CheckoutFake:
    def executar(self, **_kwargs):  # pragma: no cover
        raise AssertionError("checkout não deveria executar")


class HandoffFake:
    def __init__(self) -> None:
        self.chamadas = []

    def registrar(self, **kwargs) -> None:
        self.chamadas.append(kwargs)


def _contexto(tipo=TipoClienteAtendimento.NOVO) -> ContextoAtendimento:
    return ContextoAtendimento(
        contexto_execucao=ContextoExecucao(
            tenant_id="tenant-a",
            unidade_id="unidade-a",
            usuario_id="agente-atendimento",
            papeis=frozenset(),
            permissoes=frozenset(),
            correlation_id="corr-1",
            solicitado_em=datetime.now(timezone.utc),
            origem="teste.contexto",
            unidades_permitidas=frozenset({"unidade-a"}),
        ),
        conversa_id="conv-1",
        canal="whatsapp",
        cliente=ClienteAtendimento(
            tipo=tipo,
            cliente_ref="cl1" if tipo is TipoClienteAtendimento.CONHECIDO else None,
        ),
    )


def _catalogo():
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


def _srv():
    return ServicoAssistenteAtendimento(
        checkout=CheckoutFake(), handoff=HandoffFake()
    )


def _raw(**extra) -> str:
    payload = {
        "cliente_nome": "Gorete",
        "itens": [{"nome_produto": "Pizza Mussarela", "quantidade": 1}],
        "resposta_cliente": "resumo",
        "modalidade": "indefinida",
        "endereco_texto": None,
    }
    payload.update(extra)
    return json.dumps(payload, ensure_ascii=False)


def _interpretar(raw, tipo=TipoClienteAtendimento.NOVO):
    return _srv().interpretar(
        contexto=_contexto(tipo),
        entrada=EntradaAtendimento(
            mensagem_id="msg-1",
            modalidade=ModalidadeEntrada.TEXTO,
            texto_original="mensagem",
        ),
        raw_ia=raw,
        catalogo=_catalogo(),
    )


def test_cliente_novo_pergunta_de_verdade_sem_jargao():
    resultado = _interpretar(_raw())
    assert resultado.estado is EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE
    assert "posso registrar seu contato" in resultado.mensagem
    assert "Responda sim" in resultado.mensagem
    assert "CRM" not in resultado.mensagem
    assert "checkout" not in resultado.mensagem.casefold()


def test_dados_coletados_nao_sao_reperguntados():
    resultado = _interpretar(_raw())
    resultado = _srv().aplicar_dados_coletados(
        resultado=resultado,
        modalidade=ModalidadePedidoAtendimento.ENTREGA,
        endereco_texto="rua teste 123 centro",
        pagamento=MetodoPagamento.PIX,
    )
    assert resultado.carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA
    assert resultado.carrinho.endereco_solicitado == "rua teste 123 centro"
    assert resultado.carrinho.pagamento.metodo is MetodoPagamento.PIX
    _ctx, atualizado = _srv().concluir_cadastro_cliente(
        contexto_anterior=_contexto(),
        resultado=resultado,
        cliente_ref="cl9",
    )
    # Oferta pode vir primeiro, mas modalidade não é reperguntada depois:
    if atualizado.estado is EstadoAtendimento.AGUARDANDO_RESPOSTA_OFERTA:
        atualizado = _srv().responder_oferta(
            contexto=_contexto(TipoClienteAtendimento.CONHECIDO),
            resultado=atualizado,
            aceitar=False,
            catalogo=_catalogo(),
        )
    assert atualizado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    assert "rua teste 123 centro" in atualizado.mensagem
    assert "CEP" in atualizado.mensagem
    assert "retirada ou entrega" not in atualizado.mensagem


def test_pagamento_coletado_na_interpretacao_e_resumo_com_taxa():
    resultado = _interpretar(
        _raw(
            modalidade="entrega",
            endereco_texto="Rua Teste, 123, Centro, CEP 06401-000",
            pagamento="pix",
        ),
        tipo=TipoClienteAtendimento.CONHECIDO,
    )
    if resultado.estado is EstadoAtendimento.AGUARDANDO_RESPOSTA_OFERTA:
        resultado = _srv().responder_oferta(
            contexto=_contexto(TipoClienteAtendimento.CONHECIDO),
            resultado=resultado,
            aceitar=True,
            catalogo=_catalogo(),
        )
        assert "Novo" in resultado.mensagem
        assert "62.80" in resultado.mensagem  # 49,90 + suco 12,90
    assert resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    cotacao = CotacaoEntregaAtendimento(
        endereco_formatado="Rua Teste, 123",
        cep="06401000",
        place_id="place-1",
        latitude=-23.5,
        longitude=-46.8,
        distancia_metros=2000,
        eta_rota_minutos=10,
        area_id="area-1",
        nome_area="Centro",
        taxa=Decimal("7.00"),
        sla_minutos=30,
        sla_maxutos=45,
        versao_area=1,
    )
    resultado = _srv().aplicar_cotacao_entrega(
        contexto=_contexto(TipoClienteAtendimento.CONHECIDO),
        resultado=resultado,
        cotacao=cotacao,
    )
    # Pagamento já coletado: vai direto à confirmação com resumo e total.
    assert resultado.estado is EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE
    assert "Taxa de entrega: R$ 7.00" in resultado.mensagem
    assert "Total: R$ 69.80" in resultado.mensagem
    assert "Pagamento: Pix" in resultado.mensagem
    assert "confirmo" in resultado.mensagem
    assert "CRM" not in resultado.mensagem
    assert "checkout" not in resultado.mensagem.casefold()


def test_opcoes_numeradas_no_esclarecimento():
    resultado = _interpretar(
        json.dumps(
            {
                "cliente_nome": "Cliente",
                "itens": [{"nome_produto": "pizza", "quantidade": 1}],
                "resposta_cliente": "resumo",
                "modalidade": "indefinida",
                "endereco_texto": None,
            }
        )
    )
    assert "1. Pizza Mussarela | R$ 49.90" in resultado.mensagem
    assert "2. Pizza Calabresa | R$ 54.90" in resultado.mensagem
    assert "número" in resultado.mensagem
    opcoes = dict(resultado.auditoria)["opcoes_numeradas"]
    assert json.loads(opcoes)[0][0] == "Pizza Mussarela"


def test_prompt_recebe_contexto_e_schema_pagamento():
    prompt = _prompt_interpretacao(
        nome_publico="atendente",
        mensagem="1",
        catalogo=_catalogo(),
        contexto_conversa="Pedido pendente: modalidade entrega.",
    )
    assert "CONTEXTO DA CONVERSA" in prompt
    assert "modalidade entrega" in prompt
    assert '"pagamento":null' in prompt


def _runtime_canal(estado, auditoria=(), mensagem="pergunta"):
    carrinho = CarrinhoAtendimento(
        tenant_id="tenant-a",
        unidade_id="unidade-a",
        conversa_id="conv-1",
        mensagem_id="m1",
        itens=(
            ItemCarrinhoAtendimento(
                produto_id="prod-0",
                nome_produto="Pizza Mussarela",
                quantidade=1,
                preco_unitario=Decimal("49.90"),
            ),
        ),
        fingerprint="fp",
    )
    return ResultadoRuntimeAssistente(
        contexto=_contexto(),
        resultado=ResultadoAtendimento(
            estado=estado,
            mensagem=mensagem,
            carrinho=carrinho,
            auditoria=auditoria,
        ),
    )


class RuntimeFake:
    def __init__(self):
        self.mensagens = []
        self.aplicados = []

    def interpretar_texto(self, **kwargs):
        self.mensagens.append(kwargs["mensagem"])
        assert kwargs.get("contexto_conversa")
        return _runtime_canal(
            EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE, mensagem="ok"
        )

    def aplicar_dados_coletados(self, *, runtime_anterior, **kwargs):
        self.aplicados.append(kwargs)
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=_srv().aplicar_dados_coletados(
                resultado=runtime_anterior.resultado,
                modalidade=kwargs.get("modalidade"),
                endereco_texto=kwargs.get("endereco_texto"),
                pagamento=kwargs.get("pagamento"),
                troco_para=kwargs.get("troco_para"),
            ),
        )


def _canal(fake):
    return RuntimeCanalWhatsAppV1(lambda: None, runtime=fake, handoff=HandoffFake())


def test_numero_resolve_sabor_no_canal():
    fake = RuntimeFake()
    runtime = _runtime_canal(
        EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO,
        auditoria=(
            ("esclarecimento", "produto_ambiguo"),
            (
                "opcoes_numeradas",
                json.dumps(
                    [["Pizza Mussarela", "49.90"], ["Pizza Calabresa", "54.90"]]
                ),
            ),
        ),
    )
    atual = _canal(fake)._avancar(
        runtime=runtime, texto="1", recipient="5511", mensagem_id="m2"
    )
    assert fake.mensagens == ["quero Pizza Mussarela"]
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE


def test_numero_invalido_repete_uma_vez_depois_handoff():
    fake = RuntimeFake()
    runtime = _runtime_canal(
        EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO,
        auditoria=(
            ("esclarecimento", "produto_ambiguo"),
            ("opcoes_numeradas", json.dumps([["Pizza Mussarela", "49.90"]])),
        ),
    )
    canal = _canal(fake)
    repetido = canal._avancar(
        runtime=runtime, texto="9", recipient="5511", mensagem_id="m2"
    )
    assert repetido.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO
    )
    assert "1. Pizza Mussarela" in repetido.resultado.mensagem
    final = canal._avancar(
        runtime=repetido, texto="9", recipient="5511", mensagem_id="m3"
    )
    assert final.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO


def test_gorete_dados_fora_do_roteiro_aproveitados():
    fake = RuntimeFake()
    runtime = _runtime_canal(EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE)
    atual = _canal(fake)._avancar(
        runtime=runtime,
        texto="Goreti entrega na rua teste 123 centro",
        recipient="5511",
        mensagem_id="m2",
    )
    assert atual.resultado.carrinho.modalidade is (
        ModalidadePedidoAtendimento.ENTREGA
    )
    assert "rua teste 123 centro" in (
        atual.resultado.carrinho.endereco_solicitado or ""
    )
    assert "Anotei os dados" in atual.resultado.mensagem
    assert "Responda sim" in atual.resultado.mensagem
    assert "CRM" not in atual.resultado.mensagem


def test_pagamento_por_numero_e_invalido_handoff():
    fake = RuntimeFake()
    canal = _canal(fake)
    runtime = _runtime_canal(EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO)

    class FakePagamento(RuntimeFake):
        def opcoes_pagamento(self, runtime_anterior):
            from core.assistente_atendimento.atendimento_modelos import (
                OpcoesPagamentoAtendimento,
            )

            return OpcoesPagamentoAtendimento()

        def escolher_opcao_pagamento(
            self, *, runtime_anterior, opcao, valor_para_troco=None
        ):
            return ResultadoRuntimeAssistente(
                contexto=runtime_anterior.contexto,
                resultado=_srv().escolher_opcao_pagamento(
                    resultado=ResultadoAtendimento(
                        estado=EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO,
                        mensagem="",
                        carrinho=CarrinhoAtendimento(
                            tenant_id="tenant-a",
                            unidade_id="unidade-a",
                            conversa_id="conv-1",
                            mensagem_id="m1",
                            itens=runtime_anterior.resultado.carrinho.itens,
                            fingerprint="fp",
                            modalidade=ModalidadePedidoAtendimento.RETIRADA,
                        ),
                    ),
                    opcao=opcao,
                    valor_para_troco=valor_para_troco,
                ),
            )

        def definir_pagamento(
            self, *, runtime_anterior, metodo, valor_para_troco, momento=None
        ):
            return ResultadoRuntimeAssistente(
                contexto=runtime_anterior.contexto,
                resultado=_srv().definir_pagamento(
                    resultado=ResultadoAtendimento(
                        estado=EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO,
                        mensagem="",
                        carrinho=CarrinhoAtendimento(
                            tenant_id="tenant-a",
                            unidade_id="unidade-a",
                            conversa_id="conv-1",
                            mensagem_id="m1",
                            itens=runtime_anterior.resultado.carrinho.itens,
                            fingerprint="fp",
                            modalidade=ModalidadePedidoAtendimento.RETIRADA,
                        ),
                    ),
                    metodo=metodo,
                    valor_para_troco=valor_para_troco,
                    momento=momento,
                ),
            )

    canal = _canal(FakePagamento())
    atual = canal._avancar(
        runtime=runtime, texto="1", recipient="5511", mensagem_id="m2"
    )
    assert atual.resultado.carrinho.pagamento.metodo is MetodoPagamento.PIX
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE
    repetido = canal._avancar(
        runtime=runtime, texto="9", recipient="5511", mensagem_id="m3"
    )
    assert "1. Pix agora" in repetido.resultado.mensagem  # D4
    final = canal._avancar(
        runtime=repetido, texto="9", recipient="5511", mensagem_id="m4"
    )
    assert final.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO


def test_handoff_nao_repete_mensagem():
    fake = RuntimeFake()
    runtime = _runtime_canal(
        EstadoAtendimento.HANDOFF_HUMANO,
        mensagem="Vou encaminhar para atendimento humano.",
    )
    atual = _canal(fake)._avancar(
        runtime=runtime, texto="boa noite", recipient="5511", mensagem_id="m2"
    )
    assert atual.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO
    assert atual.resultado.mensagem == ""
