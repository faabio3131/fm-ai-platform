"""Fase A (16/12/2026): nunca silêncio + link na saudação + P1/P2.

Gate offline do plano da atendente excelente:
- T1/T2 saudação/genérico com link do cardápio público + chat numerado;
- T8 falha de envio reenvia a pergunta pendente (regressão cliente fictício);
- T9 exceção no webhook Evolution loga traceback (nunca 503 mudo);
- T12 conversa retomada continua do estado salvo;
- T-P1 modalidade por escrito avança; T-P2 CEP isolado não apaga endereço.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from decimal import Decimal

from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from application.assistente_atendimento_runtime import ResultadoRuntimeAssistente
from application.assistente_channel_runtime import (
    RuntimeCanalWhatsAppV1,
    _extrair_dados,
)
from core.assistente_atendimento.atendimento_modelos import (
    CarrinhoAtendimento,
    EnderecoSugeridoAtendimento,
    EstadoAtendimento,
    ItemCarrinhoAtendimento,
    ModalidadePedidoAtendimento,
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
from core.integracoes.provedores import (
    ErroProvedorTransitorio,
    MensagemWhatsAppEntrada,
)
from core.pagamentos.modelos import MetodoPagamento
from core.seguranca.contexto import ContextoExecucao
from migrations.runner import run_migrations

TENANT = "tenant-fase-a"
UNIDADE = "unidade-fase-a"
TELEFONE = "5511999999999"
LINK = "https://app.kordenaia.com.br/cardapio/pub123/bom-rango"


class CheckoutFake:
    def executar(self, **_kwargs):  # pragma: no cover
        raise AssertionError("checkout não deveria executar")


class HandoffFake:
    def __init__(self) -> None:
        self.chamadas = []

    def registrar(self, **kwargs) -> None:
        self.chamadas.append(kwargs)


def _contexto() -> ContextoAtendimento:
    return ContextoAtendimento(
        contexto_execucao=ContextoExecucao(
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            usuario_id="agente-atendimento",
            papeis=frozenset(),
            permissoes=frozenset(),
            correlation_id="corr-fase-a",
            solicitado_em=datetime.now(timezone.utc),
            origem="teste.fase-a",
            unidades_permitidas=frozenset({UNIDADE}),
        ),
        conversa_id="conv-fase-a",
        canal="whatsapp",
        cliente=ClienteAtendimento(tipo=TipoClienteAtendimento.NOVO, cliente_ref=None),
    )


def _srv():
    return ServicoAssistenteAtendimento(checkout=CheckoutFake(), handoff=HandoffFake())


def _carrinho(**extra) -> CarrinhoAtendimento:
    campos = {
        "tenant_id": TENANT,
        "unidade_id": UNIDADE,
        "conversa_id": "conv-fase-a",
        "mensagem_id": "m1",
        "itens": (
            ItemCarrinhoAtendimento(
                produto_id="prod-0",
                nome_produto="Pizza Mussarela",
                quantidade=1,
                preco_unitario=Decimal("49.90"),
            ),
        ),
        "fingerprint": "fp",
    }
    campos.update(extra)
    return CarrinhoAtendimento(**campos)


def _runtime(estado, mensagem="pergunta", carrinho=None, auditoria=()):
    return ResultadoRuntimeAssistente(
        contexto=_contexto(),
        resultado=ResultadoAtendimento(
            estado=estado,
            mensagem=mensagem,
            carrinho=carrinho if carrinho is not None else _carrinho(),
            auditoria=auditoria,
        ),
    )


class RuntimeFake:
    """Delega ao serviço real, como no harness da prova cliente fictício."""

    def __init__(self, inicial=None) -> None:
        self.inicial = inicial
        self.cotacoes = []
        self.consultas = []

    def interpretar_texto(self, **kwargs):
        if self.inicial is not None:
            return self.inicial
        return _runtime(
            EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA,
            mensagem=(
                "Você prefere:\n1. Retirada\n2. Entrega\n"
                "Responda com o número ou o nome da opção."
            ),
        )

    def aplicar_dados_coletados(self, *, runtime_anterior, **kwargs):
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
        self.consultas.append((cep, numero, endereco_texto))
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
        self.cotacoes.append((endereco_texto, cep))
        return _runtime(
            EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO,
            mensagem="Taxa calculada. Como você prefere pagar?",
            carrinho=runtime_anterior.resultado.carrinho,
        )


def _canal(fake, **kwargs):
    return RuntimeCanalWhatsAppV1(
        lambda: None, runtime=fake, handoff=HandoffFake(), **kwargs
    )


# --- P1: modalidade por escrito -------------------------------------------


def test_p1a_entrega_por_escrito_avanca():
    runtime = _runtime(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA)
    atual = _canal(RuntimeFake())._avancar(
        runtime=runtime, texto="entrega", recipient=TELEFONE, mensagem_id="m2"
    )
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    assert atual.resultado.carrinho.modalidade is (ModalidadePedidoAtendimento.ENTREGA)


def test_p1b_retirada_por_escrito_avanca():
    runtime = _runtime(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA)
    atual = _canal(RuntimeFake())._avancar(
        runtime=runtime, texto="retirada", recipient=TELEFONE, mensagem_id="m2"
    )
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO
    assert atual.resultado.carrinho.modalidade is (ModalidadePedidoAtendimento.RETIRADA)


def test_p1c_entrega_com_pix_nao_perde_pagamento():
    runtime = _runtime(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA)
    atual = _canal(RuntimeFake())._avancar(
        runtime=runtime,
        texto="entrega, pago no pix",
        recipient=TELEFONE,
        mensagem_id="m2",
    )
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    assert atual.resultado.carrinho.pagamento.metodo is MetodoPagamento.PIX


def test_p1_servico_definir_modalidade_idempotente_avanca():
    resultado = ResultadoAtendimento(
        estado=EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA,
        mensagem="1. Retirada 2. Entrega",
        carrinho=_carrinho(modalidade=ModalidadePedidoAtendimento.ENTREGA),
    )
    atual = _srv().definir_modalidade(
        resultado=resultado, modalidade=ModalidadePedidoAtendimento.ENTREGA
    )
    assert atual.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA


# --- P2: CEP isolado --------------------------------------------------------


def test_p2_extrair_cep_isolado_nao_e_endereco():
    dados = _extrair_dados("99999-000")
    assert dados["endereco_texto"] is None
    dados = _extrair_dados(
        "Rua das Palmeiras Fictícia, 123, Jardim Exemplo, CEP 99999-000"
    )
    assert (
        dados["endereco_texto"]
        == "Rua das Palmeiras Fictícia, 123, Jardim Exemplo, CEP 99999-000"
    )


def test_p2a_endereco_depois_cep_isolado_cota_com_endereco_guardado():
    fake = RuntimeFake()
    canal = _canal(fake)
    runtime = _runtime(
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
        carrinho=_carrinho(modalidade=ModalidadePedidoAtendimento.ENTREGA),
    )
    atual = canal._avancar(
        runtime=runtime,
        texto="Rua das Palmeiras Fictícia, 123, Jardim Exemplo",
        recipient=TELEFONE,
        mensagem_id="m2",
    )
    assert "Qual é o CEP?" in atual.resultado.mensagem
    atual = canal._avancar(
        runtime=atual, texto="99999-000", recipient=TELEFONE, mensagem_id="m3"
    )
    assert fake.cotacoes == []
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )
    atual = canal._avancar(
        runtime=atual, texto="sim", recipient=TELEFONE, mensagem_id="m4"
    )
    assert fake.cotacoes[0][1] == "99999000"
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO


def test_p2b_cep_isolado_sem_endereco_pede_endereco():
    fake = RuntimeFake()
    runtime = _runtime(
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
        carrinho=_carrinho(modalidade=ModalidadePedidoAtendimento.ENTREGA),
    )
    atual = _canal(fake)._avancar(
        runtime=runtime, texto="99999-000", recipient=TELEFONE, mensagem_id="m2"
    )
    assert fake.cotacoes == []
    assert "número do imóvel" in atual.resultado.mensagem
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA


def test_p2c_cep_com_9_digitos_explica_e_nao_repete_pergunta():
    """Cenário fictício (cliente fictício): CEP com 9 dígitos caía em
    loop repetindo "Só falta o CEP" sem dizer o que estava errado."""
    fake = RuntimeFake()
    canal = _canal(fake)
    runtime = _runtime(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA)
    atual = canal._avancar(
        runtime=runtime, texto="2", recipient=TELEFONE, mensagem_id="m2"
    )
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    atual = canal._avancar(
        runtime=atual,
        texto="Rua das Palmeiras Fictícia 123",
        recipient=TELEFONE,
        mensagem_id="m3",
    )
    assert "Qual é o CEP?" in atual.resultado.mensagem
    atual = canal._avancar(
        runtime=atual,
        texto="999990000",
        recipient=TELEFONE,
        mensagem_id="m4",
    )
    assert fake.cotacoes == []
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    # Não repete a pergunta idêntica: explica que CEP tem 8 dígitos e
    # mantém o endereço anotado, sem truncar/adivinhar o dígito a mais.
    assert "8 dígitos" in atual.resultado.mensagem
    # Corrigido o CEP, consulta e pede confirmação antes de cotar.
    atual = canal._avancar(
        runtime=atual,
        texto="99999-000",
        recipient=TELEFONE,
        mensagem_id="m5",
    )
    assert fake.cotacoes == []
    atual = canal._avancar(
        runtime=atual, texto="sim", recipient=TELEFONE, mensagem_id="m6"
    )
    assert fake.cotacoes[0][1] == "99999000"
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO


def test_p2d_cep_curto_ou_formatado_errado_tambem_explica():
    for texto in ("9999900", "999990-000", "99999 0000"):
        fake = RuntimeFake()
        runtime = _runtime(
            EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
            carrinho=_carrinho(
                modalidade=ModalidadePedidoAtendimento.ENTREGA,
                endereco_solicitado="Rua das Palmeiras Fictícia 123",
            ),
        )
        atual = _canal(fake)._avancar(
            runtime=runtime,
            texto=texto,
            recipient=TELEFONE,
            mensagem_id="m2",
        )
        assert fake.cotacoes == [], texto
        assert "8 dígitos" in atual.resultado.mensagem, texto


def test_p2e_endereco_sem_tentativa_de_cep_mantem_pergunta_simples():
    fake = RuntimeFake()
    runtime = _runtime(
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
        carrinho=_carrinho(modalidade=ModalidadePedidoAtendimento.ENTREGA),
    )
    atual = _canal(fake)._avancar(
        runtime=runtime,
        texto="Rua das Palmeiras Fictícia 123",
        recipient=TELEFONE,
        mensagem_id="m2",
    )
    assert "Qual é o CEP?" in atual.resultado.mensagem
    assert "8 dígitos" not in atual.resultado.mensagem


class RuntimeFakeCotacaoFalha(RuntimeFake):
    """Cotação falha na validação nas primeiras N tentativas."""

    def __init__(self, falhas=1, erro=None) -> None:
        super().__init__()
        self.falhas = falhas
        self.erro = erro

    def consultar_endereco_entrega(
        self, *, runtime_anterior, cep, numero, endereco_texto=None
    ):
        self.consultas.append((cep, numero, endereco_texto))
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
        self.cotacoes.append((endereco_texto, cep))
        if len(self.cotacoes) <= self.falhas:
            raise self.erro or ValueError("endereco_nao_validado")
        return _runtime(
            EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO,
            mensagem="Taxa calculada. Como você prefere pagar?",
            carrinho=runtime_anterior.resultado.carrinho,
        )


def _transcricao_ficticia_ate_falha(fake):
    canal = _canal(fake)
    atual = _runtime(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA)
    for i, texto in enumerate(
        ["2", "Rua das Palmeiras Fictícia 123", "999990000", "99999000", "sim"]
    ):
        atual = canal._avancar(
            runtime=atual,
            texto=texto,
            recipient=TELEFONE,
            mensagem_id=f"m{i}",
        )
    assert "Não consegui validar" in atual.resultado.mensagem
    assert atual.resultado.estado is (EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA)
    return canal, atual


def test_p2f_falha_validacao_limpa_endereco_e_cep_isolado_anota():
    """Cenário fictício: após a falha de validação, o CEP
    isolado 99999000 voltava a pedir CEP/recotava a rua inválida.
    Endereço que falhou é limpo; CEP isolado fica anotado e a rua
    seguinte cota sem reperguntar o CEP."""
    fake = RuntimeFakeCotacaoFalha(falhas=1)
    canal, atual = _transcricao_ficticia_ate_falha(fake)
    assert atual.resultado.carrinho.endereco_solicitado is None
    assert len(fake.cotacoes) == 1
    assert fake.cotacoes[0][1] == "99999000"

    # CEP novo reaproveita o número válido, consulta de novo e só
    # cota depois da confirmação — nunca recota a rua inválida.
    atual = canal._avancar(
        runtime=atual,
        texto="88888000",
        recipient=TELEFONE,
        mensagem_id="m9",
    )
    assert len(fake.cotacoes) == 1
    assert fake.consultas[-1][0] == "88888000"
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )
    atual = canal._avancar(
        runtime=atual, texto="sim", recipient=TELEFONE, mensagem_id="m10"
    )
    assert fake.cotacoes[-1][1] == "88888000"
    assert atual.resultado.estado is (EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO)


def test_p2g_endereco_ficticio_completo_numa_mensagem_apos_falha():
    fake = RuntimeFakeCotacaoFalha(falhas=1)
    canal, atual = _transcricao_ficticia_ate_falha(fake)
    completo = "Rua das Palmeiras Fictícia, 1000, Jardim Exemplo, Cidade Exemplo - SP, 99999-000"
    atual = canal._avancar(
        runtime=atual,
        texto=completo,
        recipient=TELEFONE,
        mensagem_id="m9",
    )
    assert len(fake.cotacoes) == 1
    atual = canal._avancar(
        runtime=atual, texto="sim", recipient=TELEFONE, mensagem_id="m10"
    )
    assert fake.cotacoes[-1][1] == "99999000"
    assert atual.resultado.estado is (EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO)
    assert "Rua das Palmeiras Fictícia, 1000" in (
        atual.resultado.carrinho.endereco_solicitado
    )


def test_p2h_endereco_ficticio_completo_numa_mensagem_direto():
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _runtime(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA)
    atual = canal._avancar(
        runtime=atual, texto="2", recipient=TELEFONE, mensagem_id="m2"
    )
    completo = "Rua das Palmeiras Fictícia, 1000, Jardim Exemplo, Cidade Exemplo - SP, 99999-000"
    atual = canal._avancar(
        runtime=atual,
        texto=completo,
        recipient=TELEFONE,
        mensagem_id="m3",
    )
    assert fake.cotacoes == []
    atual = canal._avancar(
        runtime=atual, texto="sim", recipient=TELEFONE, mensagem_id="m4"
    )
    assert fake.cotacoes[0][1] == "99999000"
    assert atual.resultado.estado is (EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO)
    assert "Rua das Palmeiras Fictícia, 1000" in (
        atual.resultado.carrinho.endereco_solicitado
    )


def test_p2i_cliente_novo_na_cotacao_pede_cadastro_sem_perder_endereco():
    from core.assistente_atendimento.erros import (
        ErroAssistenteAtendimento,
    )

    fake = RuntimeFakeCotacaoFalha(
        falhas=1,
        erro=ErroAssistenteAtendimento("cliente_novo_exige_cadastro_antes_da_cotacao"),
    )
    canal = _canal(fake)
    atual = _runtime(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA)
    atual = canal._avancar(
        runtime=atual, texto="2", recipient=TELEFONE, mensagem_id="m2"
    )
    completo = "Rua das Palmeiras Fictícia, 1000, Jardim Exemplo, Cidade Exemplo - SP, 99999-000"
    atual = canal._avancar(
        runtime=atual,
        texto=completo,
        recipient=TELEFONE,
        mensagem_id="m3",
    )
    atual = canal._avancar(
        runtime=atual, texto="sim", recipient=TELEFONE, mensagem_id="m4"
    )
    assert atual.resultado.estado is (EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE)
    assert "registrar seu contato" in atual.resultado.mensagem
    # Endereço confirmado + CEP persistem para recotar após o cadastro.
    assert atual.resultado.carrinho.endereco_confirmado is True
    assert "Rua das Palmeiras Fictícia, 1000" in (
        atual.resultado.carrinho.endereco_solicitado
    )


# --- T1/T2: link na saudação (processar_mensagem com banco local) ----------


def _infra(monkeypatch):
    monkeypatch.setenv("FM_AI_SECRET_MASTER_KEY", Fernet.generate_key().decode("ascii"))
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    run_migrations(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


class AdapterFake:
    provedor = "evolution"

    def __init__(self) -> None:
        self.envios = []
        self.falhar_proximo = False

    def enviar_whatsapp(self, *, destinatario, texto, idempotency_key):
        self.envios.append(texto)
        if self.falhar_proximo:
            self.falhar_proximo = False
            raise ErroProvedorTransitorio("Evolution indisponível")
        return f"out-{len(self.envios)}"

    def baixar_audio_whatsapp(self, **_kwargs):  # pragma: no cover
        raise AssertionError("sem áudio neste teste")


def _msg(mensagem_id, texto):
    return MensagemWhatsAppEntrada(
        mensagem_id=mensagem_id,
        remetente=TELEFONE,
        tipo="text",
        timestamp="1",
        texto=texto,
    )


def _saudacao():
    return _runtime(
        EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO,
        mensagem=(
            "Olá! Que bom falar com você. Estas são algumas opções do "
            "nosso cardápio:\n1. Pizza Mussarela | R$ 49.90\n"
            "Responda com o número da opção ou me diga o que você "
            "gostaria de pedir."
        ),
        carrinho=None,
        auditoria=(("esclarecimento", "sem_item"),),
    )


def test_t1_saudacao_com_link_e_fallback_chat(monkeypatch):
    factory = _infra(monkeypatch)
    canal = RuntimeCanalWhatsAppV1(
        factory,
        runtime=RuntimeFake(inicial=_saudacao()),
        handoff=HandoffFake(),
        link_cardapio_resolver=lambda _t, _u: LINK,
    )
    adapter = AdapterFake()
    canal.processar_mensagem(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        mensagem=_msg("m1", "boa noite"),
        adapter=adapter,
    )
    assert len(adapter.envios) == 1
    assert LINK in adapter.envios[0]
    assert "1. Pizza Mussarela" in adapter.envios[0]
    assert "continue por aqui" in adapter.envios[0]
    assert "*atendente*" in adapter.envios[0]


def test_t2_sem_publicacao_nunca_inventa_link(monkeypatch):
    factory = _infra(monkeypatch)
    canal = RuntimeCanalWhatsAppV1(
        factory,
        runtime=RuntimeFake(inicial=_saudacao()),
        handoff=HandoffFake(),
        link_cardapio_resolver=lambda _t, _u: None,
    )
    adapter = AdapterFake()
    canal.processar_mensagem(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        mensagem=_msg("m1", "quero uma pizza"),
        adapter=adapter,
    )
    assert "/cardapio/" not in adapter.envios[0]
    assert "1. Pizza Mussarela" in adapter.envios[0]


# --- T8/T12: nunca silêncio (regressão cliente fictício) ------------------------------


def test_t8_falha_de_envio_reenvia_pergunta_pendente(monkeypatch):
    factory = _infra(monkeypatch)
    canal = RuntimeCanalWhatsAppV1(
        factory, runtime=RuntimeFake(), handoff=HandoffFake()
    )
    adapter = AdapterFake()

    canal.processar_mensagem(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        mensagem=_msg("m1", "Quero uma pizza"),
        adapter=adapter,
    )
    assert "1. Retirada" in adapter.envios[-1]

    # 01:19 — envio da resposta a "Opção 2" falha (Evolution fora).
    adapter.falhar_proximo = True
    resultado = canal.processar_mensagem(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        mensagem=_msg("m2", "Opção 2"),
        adapter=adapter,
    )
    # Não vira handoff-silêncio: estado operacional mantido.
    assert resultado.handoff is False
    assert resultado.estado == (EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA.value)

    # 01:24 — "2" tem que responder, nunca silêncio.
    resultado = canal.processar_mensagem(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        mensagem=_msg("m3", "2"),
        adapter=adapter,
    )
    assert resultado.handoff is False
    assert adapter.envios[-1].strip()
    assert "CEP" in adapter.envios[-1]
    assert "não chegou" in adapter.envios[-1]


def test_t12_conversa_retomada_continua_do_estado_salvo(monkeypatch):
    factory = _infra(monkeypatch)
    canal = RuntimeCanalWhatsAppV1(
        factory, runtime=RuntimeFake(), handoff=HandoffFake()
    )
    adapter = AdapterFake()
    canal.processar_mensagem(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        mensagem=_msg("m1", "Quero uma pizza"),
        adapter=adapter,
    )
    resultado = canal.processar_mensagem(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        mensagem=_msg("m2", "entrega"),
        adapter=adapter,
    )
    assert resultado.estado == (EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA.value)
    assert "CEP" in adapter.envios[-1]


# --- T9: webhook loga traceback --------------------------------------------


def test_t9_webhook_evolution_loga_traceback(caplog):
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool

    from core.integracoes import AmbienteIntegracao, ServicoConfiguracoesExternas
    from core.integracoes.evolution import nome_instancia_evolution
    from core.runtime.config import RuntimeEnvironment, RuntimeSettings
    from core.seguranca.auditoria import RepositorioAuditoriaEmMemoria
    from core.seguranca.permissoes import Papel, Permissao
    from core.seguranca.segredos import ReferenceSecretStore
    from http_api.app import build_http_app
    from infra.integracoes import (
        ProntidaoCredenciaisSQLAlchemy,
        RepositorioConfiguracoesExternasSQLAlchemy,
    )
    from infra.seguranca.credenciais import ServicoCredenciaisReferenciadas

    token = "token-webhook-fase-a-1234567890ab"
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    run_migrations(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    store = ReferenceSecretStore(mapping={"evo-key": "platform-key", "evo-hook": token})
    contexto = ContextoExecucao(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        usuario_id="admin",
        papeis=frozenset({Papel.ADMINISTRADOR}),
        permissoes=frozenset(Permissao),
        correlation_id="corr-t9",
        solicitado_em=datetime.now(timezone.utc),
        origem="teste.t9",
        unidades_permitidas=frozenset({UNIDADE}),
    )
    with factory() as session:
        credentials = ServicoCredenciaisReferenciadas(session, store)
        credentials.rotacionar(
            contexto=contexto,
            provedor="evolution",
            finalidade="mensageria_whatsapp_api_key",
            nova_referencia="mapping:evo-key",
        )
        credentials.rotacionar(
            contexto=contexto,
            provedor="evolution",
            finalidade="mensageria_whatsapp_webhook_token",
            nova_referencia="mapping:evo-hook",
        )
        service = ServicoConfiguracoesExternas(
            repositorio=RepositorioConfiguracoesExternasSQLAlchemy(session),
            prontidao_credenciais=ProntidaoCredenciaisSQLAlchemy(session, store),
            auditoria=RepositorioAuditoriaEmMemoria(),
        )
        service.configurar(
            contexto=contexto,
            configuracao_id="mensageria.whatsapp--evolution",
            servico="mensageria.whatsapp",
            provedor="evolution",
            conta_externa="evolution-central",
            ambiente=AmbienteIntegracao.HOMOLOGACAO,
            parametros_publicos={
                "base_url": "https://evolution.internal.example",
                "webhook_url": (
                    f"https://kordena.example/webhooks/evolution/"
                    f"whatsapp/{TENANT}/{UNIDADE}"
                ),
            },
            finalidades_credenciais={
                "api_key": "mensageria_whatsapp_api_key",
                "webhook_token": "mensageria_whatsapp_webhook_token",
            },
            habilitada=True,
            versao_esperada=0,
        )
        service.registrar_homologacao(
            contexto=contexto,
            configuracao_id="mensageria.whatsapp--evolution",
            evidencia_ref="evidence://evolution/connected",
            versao_esperada=1,
        )
        session.commit()

    class RuntimeQuebra:
        def processar_mensagem(self, **_kwargs):
            raise RuntimeError("boom-t9")

    app = build_http_app(
        settings=RuntimeSettings(RuntimeEnvironment.TEST, "sqlite://", TENANT, UNIDADE),
        engine=engine,
        session_factory=factory,
        whatsapp_secret_store_factory=lambda _session: store,
        whatsapp_runtime=RuntimeQuebra(),
    )
    payload = json.dumps(
        {
            "instance": nome_instancia_evolution(TENANT, UNIDADE),
            "event": "messages.upsert",
            "data": {
                "key": {
                    "id": "evo-t9-1",
                    "remoteJid": f"{TELEFONE}@s.whatsapp.net",
                    "fromMe": False,
                },
                "message": {"conversation": "boa noite"},
                "messageTimestamp": 1,
            },
        }
    ).encode()
    with caplog.at_level(logging.ERROR, logger="http_api.app"):
        response = TestClient(app, raise_server_exceptions=False).post(
            f"/webhooks/evolution/whatsapp/{TENANT}/{UNIDADE}",
            content=payload,
            headers={"x-kordena-evolution-auth": token},
        )
    assert response.status_code == 503
    assert "erro ao processar webhook WhatsApp" in caplog.text
    assert "boom-t9" in caplog.text


def test_p2i_dois_ceps_distintos_pede_esclarecimento_sem_cotar():
    """P2 Codex (PR #288): "dois CEPs" aceitava o
    primeiro CEP e cotava para o lugar errado."""
    fake = RuntimeFake()
    canal = _canal(fake)
    runtime = _runtime(
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
        carrinho=_carrinho(
            modalidade=ModalidadePedidoAtendimento.ENTREGA,
            endereco_solicitado="Rua das Palmeiras Fictícia 123",
        ),
    )
    atual = canal._avancar(
        runtime=runtime,
        texto="99999-000 ou 88888-000",
        recipient=TELEFONE,
        mensagem_id="m2",
    )
    assert fake.cotacoes == []
    assert atual.resultado.estado is (EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA)
    assert "dois CEPs" in atual.resultado.mensagem
    assert "99999-000" in atual.resultado.mensagem
    assert "88888-000" in atual.resultado.mensagem
    assert dict(atual.resultado.auditoria)["cep_ambiguo"] == ("99999000,88888000")
    # Esclarecido com um CEP só, consulta e confirma antes de cotar.
    atual = canal._avancar(
        runtime=atual,
        texto="88888-000",
        recipient=TELEFONE,
        mensagem_id="m3",
    )
    assert fake.cotacoes == []
    atual = canal._avancar(
        runtime=atual, texto="sim", recipient=TELEFONE, mensagem_id="m4"
    )
    assert fake.cotacoes[0][1] == "88888000"


def test_p2j_endereco_com_dois_ceps_nao_cota_nem_guarda_ambiguo():
    fake = RuntimeFake()
    runtime = _runtime(
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
        carrinho=_carrinho(modalidade=ModalidadePedidoAtendimento.ENTREGA),
    )
    atual = _canal(fake)._avancar(
        runtime=runtime,
        texto="Rua das Palmeiras Fictícia, 100, Jardim Exemplo, 99999-000 ou 88888-000",
        recipient=TELEFONE,
        mensagem_id="m2",
    )
    assert fake.cotacoes == []
    assert "dois CEPs" in atual.resultado.mensagem
    # Endereço fica anotado sem os CEPs ambíguos; esclarecido o CEP,
    # cota sem reperguntar a rua.
    assert atual.resultado.carrinho.endereco_solicitado == (
        "Rua das Palmeiras Fictícia, 100, Jardim Exemplo"
    )
    atual = _canal(fake)._avancar(
        runtime=atual,
        texto="88888-000",
        recipient=TELEFONE,
        mensagem_id="m3",
    )
    assert fake.cotacoes == []
    atual = _canal(fake)._avancar(
        runtime=atual, texto="sim", recipient=TELEFONE, mensagem_id="m4"
    )
    assert fake.cotacoes[0][1] == "88888000"


def test_p2k_mesmo_cep_repetido_nao_e_ambiguo():
    fake = RuntimeFake()
    runtime = _runtime(
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
        carrinho=_carrinho(
            modalidade=ModalidadePedidoAtendimento.ENTREGA,
            endereco_solicitado="Rua das Palmeiras Fictícia 123",
        ),
    )
    atual = _canal(fake)._avancar(
        runtime=runtime,
        texto="99999-000, isso, 99999000",
        recipient=TELEFONE,
        mensagem_id="m2",
    )
    assert fake.cotacoes == []
    _canal(fake)._avancar(
        runtime=atual, texto="sim", recipient=TELEFONE, mensagem_id="m3"
    )
    assert fake.cotacoes[0][1] == "99999000"
