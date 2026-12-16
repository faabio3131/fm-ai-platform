"""Fase B: chat excelente ponta a ponta (gate T3-T7/T10/T11/T13-T16)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from application.assistente_atendimento_admin import _estado_runtime_devolvido
from application.assistente_atendimento_runtime import ResultadoRuntimeAssistente
from application.assistente_channel_runtime import (
    RuntimeCanalWhatsAppV1,
    SnapshotOperacionalAssistente,
    _mensagem_snapshot,
    _pede_status,
)
from core.assistente_atendimento.atendimento_modelos import (
    CarrinhoAtendimento,
    CotacaoEntregaAtendimento,
    EnderecoSugeridoAtendimento,
    EstadoAtendimento,
    ItemCarrinhoAtendimento,
    ModalidadePedidoAtendimento,
    ResultadoAtendimento,
    ResultadoCheckoutAssistente,
)
from core.assistente_atendimento.atendimento_servicos import (
    ServicoAssistenteAtendimento,
    _resumo_pedido,
)
from core.assistente_atendimento.contexto import (
    ClienteAtendimento,
    ContextoAtendimento,
    TipoClienteAtendimento,
)
from core.assistente_atendimento.customer_context import ContextoClienteAutorizado
from core.delivery.erros import ErroDelivery
from core.pagamentos.modelos import MetodoPagamento
from core.seguranca.contexto import ContextoExecucao

TENANT = "t"
UNIDADE = "u"
TEL = "5511999999999"


class FakeCheckout:
    def executar(self, **k):
        raise AssertionError


class FakeHandoff:
    def registrar(self, **k):
        pass


def _ctx(cc=None):
    return ContextoAtendimento(
        contexto_execucao=ContextoExecucao(
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            usuario_id="agente",
            papeis=frozenset(),
            permissoes=frozenset(),
            correlation_id="c",
            solicitado_em=datetime.now(timezone.utc),
            origem="teste",
            unidades_permitidas=frozenset({UNIDADE}),
        ),
        conversa_id="conv",
        canal="whatsapp",
        cliente=ClienteAtendimento(
            tipo=TipoClienteAtendimento.CONHECIDO, cliente_ref="cli-1"
        ),
        customer_context=cc,
    )


def _carrinho(**extra):
    campos = dict(  # noqa: C408
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        conversa_id="conv",
        mensagem_id="m1",
        itens=(
            ItemCarrinhoAtendimento(
                produto_id="p0",
                nome_produto="Pizza Mussarela",
                quantidade=1,
                preco_unitario=Decimal("49.90"),
            ),
        ),
        fingerprint="fp",
    )
    campos.update(extra)
    return CarrinhoAtendimento(**campos)


def _runtime(
    estado, carrinho=None, cc=None, checkout=None, mensagem="pergunta", auditoria=()
):
    return ResultadoRuntimeAssistente(
        contexto=_ctx(cc),
        resultado=ResultadoAtendimento(
            estado=estado,
            mensagem=mensagem,
            carrinho=carrinho or _carrinho(),
            checkout=checkout,
            auditoria=auditoria,
        ),
    )


def _srv():
    return ServicoAssistenteAtendimento(checkout=FakeCheckout(), handoff=FakeHandoff())


class RuntimeFake:
    def __init__(self, cotar_erro=None):
        self.cotar_erro = cotar_erro
        self.usou_salvo = False

    def aplicar_dados_coletados(self, *, runtime_anterior, **kw):
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=_srv().aplicar_dados_coletados(
                resultado=runtime_anterior.resultado,
                modalidade=kw.get("modalidade"),
                endereco_texto=kw.get("endereco_texto"),
                pagamento=kw.get("pagamento"),
                troco_para=kw.get("troco_para"),
            ),
        )

    def definir_modalidade(self, *, runtime_anterior, modalidade):
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=_srv().definir_modalidade(
                resultado=runtime_anterior.resultado, modalidade=modalidade
            ),
        )

    def consultar_endereco_entrega(
        self, *, runtime_anterior, cep, numero, endereco_texto=None
    ):
        return EnderecoSugeridoAtendimento(
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            cep=cep,
            numero=numero,
            logradouro="Rua das Palmeiras Fictícia",
            bairro="Jardim Exemplo",
            cidade="Cidade Exemplo",
            uf="SP",
            endereco_formatado=(
                f"Rua das Palmeiras Fictícia, {numero}, Jardim Exemplo, "
                f"Cidade Exemplo - SP, {cep[:5]}-{cep[5:]}"
            ),
            place_id="place-ficticio",
        )

    def cotar_entrega(self, *, runtime_anterior, endereco_texto, cep, place_id_confirmado=None, numero_confirmado=None):
        if self.cotar_erro:
            raise ErroDelivery(self.cotar_erro)
        return runtime_anterior

    def usar_ultimo_endereco_salvo(self, *, runtime_anterior):
        self.usou_salvo = True
        return _runtime(
            EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO, mensagem="Taxa calculada."
        )

    def interpretar_texto(self, **kw):
        return _runtime(
            EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA,
            mensagem="Novo pedido anotado.",
        )


def _canal(fake):
    return RuntimeCanalWhatsAppV1(lambda: None, runtime=fake, handoff=FakeHandoff())


def test_t14_resumo_com_taxa_endereco_e_eta():
    entrega = CotacaoEntregaAtendimento(
        endereco_formatado="Rua das Palmeiras Fictícia, 123",
        cep="99999000",
        place_id="x",
        latitude=0,
        longitude=0,
        distancia_metros=1000,
        eta_rota_minutos=10,
        area_id="a",
        nome_area="Centro",
        taxa=Decimal("7.00"),
        sla_minutos=30,
        sla_maxutos=45,
        versao_area=1,
    )
    resumo = _resumo_pedido(
        _carrinho(entrega=entrega, modalidade=ModalidadePedidoAtendimento.ENTREGA)
    )
    assert (
        "Taxa de entrega: R$ 7.00" in resumo and "Rua das Palmeiras Fictícia" in resumo
    )
    assert "30 a 45 min" in resumo and "Total: R$ 56.90" in resumo


def test_t14_fora_da_area_oferece_retirada_sem_silencio():
    canal = _canal(RuntimeFake(cotar_erro="fora_da_area_de_entrega"))
    runtime = _runtime(
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
        carrinho=_carrinho(modalidade=ModalidadePedidoAtendimento.ENTREGA),
    )
    atual = canal._avancar(
        runtime=runtime,
        texto="Rua das Palmeiras Fictícia, 999, Jardim Exemplo, CEP 99999-000",
        recipient=TEL,
        mensagem_id="m2",
    )
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )
    atual = canal._avancar(runtime=atual, texto="sim", recipient=TEL, mensagem_id="m2b")
    assert "fora da nossa área" in atual.resultado.mensagem
    assert "Retirada" in atual.resultado.mensagem
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA
    atual = canal._avancar(runtime=atual, texto="1", recipient=TEL, mensagem_id="m3")
    assert atual.resultado.carrinho.modalidade is ModalidadePedidoAtendimento.RETIRADA


def test_t4_conhecido_endereco_salvo_ofertado_e_aceito():
    cc = ContextoClienteAutorizado(
        cliente_ref="cli-1", ultimo_endereco_ref="address://1"
    )
    fake = RuntimeFake()
    canal = _canal(fake)
    runtime = _runtime(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA, cc=cc)
    atual = canal._avancar(
        runtime=runtime, texto="entrega", recipient=TEL, mensagem_id="m2"
    )
    assert "endereço salvo" in atual.resultado.mensagem
    atual = canal._avancar(runtime=atual, texto="1", recipient=TEL, mensagem_id="m3")
    assert fake.usou_salvo


def test_t16_status_linguagem_de_cliente_e_cade():
    assert _pede_status("cadê meu pedido?")
    snap = SnapshotOperacionalAssistente(
        pedido_id="p1",
        pedido_status="em_preparo",
        pagamento_id=None,
        pagamento_status="pendente",
        producao_status=("em_preparo",),
        entrega_id=None,
        entrega_status=None,
        entrega_evento=None,
    )
    msg = _mensagem_snapshot(snap)
    assert (
        "em preparo na cozinha" in msg and "KDS" not in msg and "em_preparo" not in msg
    )
    # Disclaimer honesto: status canônico sem inventar ETA.
    assert "Não vou estimar prazo novo" in msg


def test_t16_cade_sem_pedido_responde_honesto():
    canal = _canal(RuntimeFake())
    runtime = _runtime(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA)
    atual = canal._avancar(
        runtime=runtime, texto="cadê meu pedido?", recipient=TEL, mensagem_id="m2"
    )
    assert "Ainda não tenho um pedido confirmado" in atual.resultado.mensagem


def test_pos_checkout_pedido_novo_na_mesma_conversa():
    checkout = ResultadoCheckoutAssistente(
        pedido_id="p1",
        pedido_status="criado",
        pagamento_id=None,
        pagamento_status=None,
        metodo_pagamento=MetodoPagamento.PIX,
        estoque_reservado=True,
        estoque_idempotente=None,
        entrega_id=None,
        entrega_status=None,
        idempotente=False,
    )
    canal = _canal(RuntimeFake())
    runtime = _runtime(EstadoAtendimento.CHECKOUT_REGISTRADO, checkout=checkout)
    atual = canal._avancar(
        runtime=runtime, texto="quero outra pizza", recipient=TEL, mensagem_id="m2"
    )
    assert "Novo pedido" in atual.resultado.mensagem


def test_t17_devolver_a_ia_retoma_do_carrinho():
    state = {
        "resultado": {
            "estado": "handoff_humano",
            "mensagem": "x",
            "carrinho": {
                "itens": [{"produto_id": "p0"}],
                "modalidade": "entrega",
                "entrega": None,
                "pagamento": None,
            },
            "checkout": None,
            "auditoria": [],
        }
    }
    payload, estado = _estado_runtime_devolvido(state)
    assert estado == EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA.value
    assert "CEP e o número" in payload["resultado"]["mensagem"]
    state["resultado"]["carrinho"]["pagamento"] = {
        "metodo": "dinheiro",
        "valor_para_troco": "100.00",
    }
    state["resultado"]["carrinho"]["entrega"] = {"taxa": "7.00"}
    _, estado = _estado_runtime_devolvido(state)
    assert estado == EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE.value
