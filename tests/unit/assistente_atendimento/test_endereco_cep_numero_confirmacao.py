"""Fluxo CEP + número -> sugestão Maps -> confirmação -> cotação.

Somente dados fictícios. O adaptador de consulta é um fake que registra
chamadas; a cotação também é registrada para provar que ela só acontece
depois do aceite explícito do cliente.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from application.assistente_atendimento_runtime import ResultadoRuntimeAssistente
from application.assistente_channel_runtime import (
    RuntimeCanalWhatsAppV1,
    _desserializar_carrinho,
    _serializar_carrinho,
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
from core.assistente_atendimento.erros import (
    ErroAssistenteAtendimento,
    ErroEnderecoConfirmadoDivergente,
)
from core.seguranca.contexto import ContextoExecucao

TENANT = "tenant-ficticio"
UNIDADE = "unidade-ficticia"
CEP = "99999000"
NUMERO = "123"


def _sugestao(
    *,
    numero=NUMERO,
    tenant_id=TENANT,
    unidade_id=UNIDADE,
    logradouro="Rua das Palmeiras Fictícia",
    place_id="place-ficticio-a",
):
    return EnderecoSugeridoAtendimento(
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        cep=CEP,
        numero=numero,
        logradouro=logradouro,
        bairro="Jardim Exemplo",
        cidade="Cidade Exemplo",
        uf="SP",
        endereco_formatado=(
            f"{logradouro}, {numero}, Jardim Exemplo, "
            "Cidade Exemplo - SP, 99999-000"
        ),
        place_id=place_id,
    )


def _contexto():
    return ContextoAtendimento(
        contexto_execucao=ContextoExecucao(
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            usuario_id="agente-ficticio",
            papeis=frozenset(),
            permissoes=frozenset(),
            correlation_id="corr-ficticia",
            solicitado_em=datetime.now(timezone.utc),
            origem="teste.ficticio",
            unidades_permitidas=frozenset({UNIDADE}),
        ),
        conversa_id="conv-ficticia",
        canal="whatsapp",
        cliente=ClienteAtendimento(
            tipo=TipoClienteAtendimento.CONHECIDO,
            cliente_ref="cliente-ficticio",
        ),
    )


def _carrinho(**extra):
    campos = {
        "tenant_id": TENANT,
        "unidade_id": UNIDADE,
        "conversa_id": "conv-ficticia",
        "mensagem_id": "m1",
        "itens": (
            ItemCarrinhoAtendimento(
                produto_id="prod-ficticio",
                nome_produto="Pizza Exemplo",
                quantidade=1,
                preco_unitario=Decimal("40.00"),
            ),
        ),
        "fingerprint": "fp-ficticio",
        "modalidade": ModalidadePedidoAtendimento.ENTREGA,
    }
    campos.update(extra)
    return CarrinhoAtendimento(**campos)


def _runtime(estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA, **kwargs):
    return ResultadoRuntimeAssistente(
        contexto=_contexto(),
        resultado=ResultadoAtendimento(
            estado=estado,
            mensagem=kwargs.pop("mensagem", "pergunta"),
            carrinho=kwargs.pop("carrinho", _carrinho()),
            auditoria=kwargs.pop("auditoria", ()),
        ),
    )


class CheckoutFake:
    def executar(self, **_kwargs):  # pragma: no cover
        raise AssertionError("checkout não deveria executar")


class HandoffFake:
    def registrar(self, **_kwargs):
        return None


class RuntimeFake:
    def __init__(self, *, erro_consulta=None, sugestoes=None, divergente=None):
        self.consultas = []
        self.cotacoes = []
        self.erro_consulta = erro_consulta
        self.sugestoes = list(sugestoes or [])
        self.divergente = divergente

    def aplicar_dados_coletados(self, *, runtime_anterior, **kwargs):
        servico = ServicoAssistenteAtendimento(
            checkout=CheckoutFake(), handoff=HandoffFake()
        )
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=servico.aplicar_dados_coletados(
                resultado=runtime_anterior.resultado,
                modalidade=kwargs.get("modalidade"),
                endereco_texto=kwargs.get("endereco_texto"),
                pagamento=kwargs.get("pagamento"),
                troco_para=kwargs.get("troco_para"),
            ),
        )

    def consultar_endereco_entrega(
        self, *, runtime_anterior, cep, numero, endereco_texto=None
    ):
        self.consultas.append((cep, numero, endereco_texto))
        if self.erro_consulta:
            raise ErroAssistenteAtendimento(self.erro_consulta)
        if self.sugestoes:
            return self.sugestoes.pop(0)
        return _sugestao(numero=numero)

    def cotar_entrega(
        self, *, runtime_anterior, endereco_texto, cep, place_id_confirmado=None, numero_confirmado=None
    ):
        self.cotacoes.append((endereco_texto, cep, place_id_confirmado, numero_confirmado))
        if self.divergente is not None:
            divergente, self.divergente = self.divergente, None
            raise ErroEnderecoConfirmadoDivergente(divergente)
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=replace(
                runtime_anterior.resultado,
                estado=EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO,
                mensagem="Taxa calculada. Como você prefere pagar?",
            ),
        )


def _canal(fake):
    return RuntimeCanalWhatsAppV1(lambda: None, runtime=fake, handoff=HandoffFake())


def _avancar(canal, runtime, texto, **kwargs):
    return canal._avancar(
        runtime=runtime,
        texto=texto,
        recipient="5511999999999",
        mensagem_id="m-teste",
        **kwargs,
    )


def test_cep_e_numero_juntos_consulta_maps_e_aguarda_confirmacao_sem_cotar():
    fake = RuntimeFake()
    atual = _avancar(_canal(fake), _runtime(), "99999-000 número 123")

    assert fake.consultas == [(CEP, NUMERO, None)]
    assert fake.cotacoes == []
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )
    assert atual.resultado.mensagem.startswith(
        "Encontrei: Rua das Palmeiras Fictícia, 123, Jardim Exemplo, "
        "Cidade Exemplo/SP. É esse o endereço de entrega?"
    )
    assert "1. Sim, confirmar" in atual.resultado.mensagem
    assert "2. Não, corrigir" in atual.resultado.mensagem
    assert atual.resultado.carrinho.entrega is None
    assert atual.resultado.carrinho.endereco_confirmado is False


def test_cep_depois_numero_puro_nao_confunde_com_opcao_do_cardapio():
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000")
    assert fake.consultas == []
    assert "número do imóvel" in atual.resultado.mensagem

    atual = _avancar(canal, atual, "123")
    assert fake.consultas == [(CEP, NUMERO, None)]
    assert fake.cotacoes == []
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )


def test_numero_depois_cep_em_mensagens_separadas():
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "número 123")
    assert "CEP" in atual.resultado.mensagem
    atual = _avancar(canal, atual, "99999000")
    assert fake.consultas == [(CEP, NUMERO, None)]
    assert fake.cotacoes == []


@pytest.mark.parametrize(
    "resposta", ["sim", "Sim, confirmar", "é esse mesmo", "está correto", "1"]
)
def test_confirmacao_em_outro_turno_so_entao_cota(resposta):
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000, 123")
    assert fake.cotacoes == []

    atual = _avancar(canal, atual, resposta)
    assert len(fake.cotacoes) == 1
    assert fake.cotacoes[0][1] == CEP
    assert "Rua das Palmeiras Fictícia, 123" in fake.cotacoes[0][0]
    # Número estruturado da proposta confirmada, não relido da string.
    assert fake.cotacoes[0][3] == NUMERO
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO
    assert atual.resultado.carrinho.endereco_confirmado is True
    assert atual.resultado.carrinho.endereco_sugerido is None


def test_recusa_descarta_sugestao_e_reaproveita_cep_para_correcao():
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000 número 123")
    atual = _avancar(canal, atual, "Não, corrigir")

    assert fake.cotacoes == []
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    assert atual.resultado.carrinho.endereco_sugerido is None
    assert atual.resultado.carrinho.endereco_cep_solicitado == CEP

    atual = _avancar(canal, atual, "número 124")
    assert fake.consultas[-1] == (CEP, "124", None)
    assert "124" in atual.resultado.mensagem
    assert fake.cotacoes == []


def test_correcao_na_confirmacao_consulta_novo_numero_sem_cotar_antigo():
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000 número 123")
    atual = _avancar(canal, atual, "não, o número é 124")

    assert fake.consultas[-1] == (CEP, "124", None)
    assert fake.cotacoes == []
    assert atual.resultado.carrinho.endereco_sugerido.numero == "124"


@pytest.mark.parametrize(
    "erro",
    [
        "endereco_maps_ambiguo",
        "endereco_maps_parcial",
        "endereco_maps_numero_divergente",
        "endereco_maps_indisponivel",
    ],
)
def test_resultado_nao_conclusivo_pede_rua_preservando_cep_e_numero(erro):
    fake = RuntimeFake(erro_consulta=erro)
    atual = _avancar(_canal(fake), _runtime(), "99999-000 número 123")

    assert fake.consultas == [(CEP, NUMERO, None)]
    assert fake.cotacoes == []
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    assert atual.resultado.carrinho.endereco_cep_solicitado == CEP
    assert atual.resultado.carrinho.endereco_numero_solicitado == NUMERO
    assert atual.resultado.carrinho.endereco_sugerido is None
    assert "Já tenho o CEP e o número. Qual é a rua?" in atual.resultado.mensagem


def test_sim_generico_fora_da_confirmacao_nao_confirma_sugestao_antiga():
    fake = RuntimeFake()
    runtime = _runtime(
        carrinho=_carrinho(endereco_sugerido=_sugestao()),
        auditoria=(("endereco_salvo_ofertado", "1"),),
    )
    atual = _avancar(_canal(fake), runtime, "sim")

    assert fake.cotacoes == []
    assert atual.resultado.carrinho.endereco_sugerido is None
    assert "CEP" in atual.resultado.mensagem


def test_sugestao_serializa_e_isolamento_bloqueia_outra_unidade():
    carrinho = _carrinho(
        endereco_cep_solicitado=CEP,
        endereco_numero_solicitado=NUMERO,
        endereco_sugerido=_sugestao(),
    )
    restaurado = _desserializar_carrinho(_serializar_carrinho(carrinho))
    assert restaurado.endereco_sugerido == carrinho.endereco_sugerido
    assert restaurado.endereco_cep_solicitado == CEP
    assert restaurado.endereco_numero_solicitado == NUMERO

    fake = RuntimeFake()
    carrinho_adulterado = _carrinho()
    # Simula estado restaurado/adulterado que contornou o construtor:
    # o canal precisa falhar fechado mesmo assim.
    object.__setattr__(
        carrinho_adulterado,
        "endereco_sugerido",
        _sugestao(unidade_id="outra-unidade-ficticia"),
    )
    runtime = _runtime(
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA,
        carrinho=carrinho_adulterado,
    )
    atual = _avancar(_canal(fake), runtime, "sim")
    assert fake.cotacoes == []
    assert atual.resultado.carrinho.endereco_sugerido is None
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA


def test_e_no_numero_apos_cep_consulta_sem_cotar():
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000")
    atual = _avancar(canal, atual, "é no 123")
    assert fake.consultas[-1][1] == NUMERO
    assert fake.cotacoes == []
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )


def test_sim_de_versao_antiga_nao_cota():
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000 número 123")
    sugestao = atual.resultado.carrinho.endereco_sugerido
    assert sugestao.versao
    # Carrinho mudou depois da proposta: aceite antigo não vale.
    adulterado = replace(
        atual,
        resultado=replace(
            atual.resultado,
            carrinho=replace(
                atual.resultado.carrinho, fingerprint="fp-outra-versao"
            ),
        ),
    )
    atual = _avancar(canal, adulterado, "sim")
    assert fake.cotacoes == []
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    )


def test_handoff_preserva_sugestao_e_devolucao_retoma_confirmacao():
    from application.assistente_atendimento_admin import (
        _estado_runtime_devolvido,
    )
    from application.assistente_channel_runtime import (
        _serializar_runtime,
    )

    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000 número 123")
    payload = _serializar_runtime(atual)
    payload["resultado"]["estado"] = "handoff_humano"
    devolvido, estado = _estado_runtime_devolvido(payload)
    assert estado == (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA.value
    )
    assert "É esse o endereço de entrega?" in (
        devolvido["resultado"]["mensagem"]
    )
    sugerido = devolvido["resultado"]["carrinho"]["endereco_sugerido"]
    assert sugerido["versao"]
    assert fake.cotacoes == []


def test_segunda_consulta_outro_imovel_pede_novo_aceite_sem_cotar_b():
    imovel_b = _sugestao(
        logradouro="Rua dos Ipês Fictícia", place_id="place-ficticio-b"
    )
    fake = RuntimeFake(divergente=imovel_b)
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000 número 123")
    assert atual.resultado.carrinho.endereco_sugerido.place_id == (
        "place-ficticio-a"
    )

    atual = _avancar(canal, atual, "sim")
    # Cotação foi tentada vinculada ao place_id de A e recusou B.
    assert fake.cotacoes[0][2] == "place-ficticio-a"
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )
    assert "outro endereço" in atual.resultado.mensagem
    assert "Rua dos Ipês Fictícia, 123" in atual.resultado.mensagem
    assert atual.resultado.carrinho.endereco_sugerido.place_id == (
        "place-ficticio-b"
    )
    assert atual.resultado.carrinho.endereco_confirmado is False
    assert atual.resultado.carrinho.entrega is None

    # Novo aceite explícito de B cota vinculado a B.
    atual = _avancar(canal, atual, "sim, confirmar")
    assert fake.cotacoes[-1][2] == "place-ficticio-b"
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO


def test_correcao_a_para_b_sim_citando_mensagem_antiga_nao_confirma_b():
    imovel_a = _sugestao()
    imovel_b = _sugestao(
        numero="124",
        logradouro="Rua dos Ipês Fictícia",
        place_id="place-ficticio-b",
    )
    fake = RuntimeFake(sugestoes=[imovel_a, imovel_b])
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000 número 123")
    # Proposta A foi enviada na mensagem fictícia msg-a.
    atual = replace(
        atual,
        resultado=replace(
            atual.resultado,
            carrinho=replace(
                atual.resultado.carrinho,
                endereco_sugerido=replace(
                    atual.resultado.carrinho.endereco_sugerido,
                    mensagem_proposta_id="msg-ficticia-a",
                ),
            ),
        ),
    )
    atual = _avancar(canal, atual, "na verdade é 124")
    assert atual.resultado.carrinho.endereco_sugerido.place_id == (
        "place-ficticio-b"
    )
    assert fake.cotacoes == []

    atual = _avancar(
        canal,
        atual,
        "sim",
        mensagem_citada_id="msg-ficticia-a",
        texto_citado=(
            "Encontrei: Rua das Palmeiras Fictícia, 123, Jardim Exemplo, "
            "Cidade Exemplo/SP. É esse o endereço de entrega?"
        ),
    )
    assert fake.cotacoes == []
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )
    assert "endereço anterior" in atual.resultado.mensagem
    assert "Rua dos Ipês Fictícia, 124" in atual.resultado.mensagem
    assert atual.resultado.carrinho.endereco_confirmado is False


@pytest.mark.parametrize("tipo", ["text", "audio"])
@pytest.mark.parametrize("citada", ["atual", "antiga"])
def test_evolution_citacao_proposta_atual_e_antiga_texto_e_audio(
    monkeypatch, tipo, citada
):
    """Adaptador Evolution real (HTTP fake): ids evo: nos dois lados."""
    import base64
    import json

    from cryptography.fernet import Fernet
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from core.integracoes.evolution import (
        ConfiguracaoEvolution,
        EvolutionAdapter,
        nome_instancia_evolution,
    )
    from core.integracoes.provedores import RespostaProvedor
    from migrations.runner import run_migrations

    monkeypatch.setenv(
        "FM_AI_SECRET_MASTER_KEY", Fernet.generate_key().decode("ascii")
    )
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    run_migrations(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    instancia = nome_instancia_evolution(TENANT, UNIDADE)
    saidas = iter(["saida-inicial", "proposta-a", "proposta-b", "saida-final"])

    class HTTPFake:
        def request(self, **kwargs):
            url = kwargs["url"]
            if "connectionState" in url:
                return RespostaProvedor(
                    status_code=200,
                    payload={
                        "instance": {
                            "instanceName": instancia,
                            "state": "open",
                        }
                    },
                )
            if "sendText" in url:
                return RespostaProvedor(
                    status_code=200,
                    payload={"key": {"id": next(saidas)}},
                )
            if "getBase64FromMediaMessage" in url:
                return RespostaProvedor(
                    status_code=200,
                    payload={
                        "base64": base64.b64encode(b"audio-ficticio").decode(),
                        "mimetype": "audio/ogg",
                    },
                )
            raise AssertionError(url)

    adapter = EvolutionAdapter(
        configuracao=ConfiguracaoEvolution(
            base_url="https://evolution.internal.example",
            api_key="chave-ficticia",
            webhook_token="w" * 32,
            instance_name=instancia,
        ),
        http=HTTPFake(),
    )

    imovel_a = _sugestao()
    imovel_b = _sugestao(
        numero="124",
        logradouro="Rua dos Ipês Fictícia",
        place_id="place-ficticio-b",
    )

    class RuntimeEvolutionFake(RuntimeFake):
        def interpretar_texto(self, **_kwargs):
            base = _runtime()
            return replace(
                base,
                contexto=replace(
                    base.contexto,
                    cliente=ClienteAtendimento(
                        tipo=TipoClienteAtendimento.NOVO, cliente_ref=None
                    ),
                ),
            )

        def transcrever_audio(self, **_kwargs):
            return "sim"

    fake = RuntimeEvolutionFake(sugestoes=[imovel_a, imovel_b])
    canal = RuntimeCanalWhatsAppV1(factory, runtime=fake, handoff=HandoffFake())

    def entrada(msg_id, message):
        body = json.dumps(
            {
                "instance": instancia,
                "event": "messages.upsert",
                "data": {
                    "key": {
                        "id": msg_id,
                        "remoteJid": "5511999999999@s.whatsapp.net",
                        "fromMe": False,
                    },
                    "message": message,
                    "messageTimestamp": 1,
                },
            }
        ).encode()
        return adapter.extrair_mensagens_whatsapp(
            payload_bruto=body, assinatura="w" * 32
        )[0]

    def processar(msg_id, message):
        return canal.processar_mensagem(
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            mensagem=entrada(msg_id, message),
            adapter=adapter,
        )

    processar("in-1", {"conversation": "quero uma pizza"})
    proposta_a = processar("in-2", {"conversation": "99999-000 número 123"})
    assert proposta_a.outbound_id == "evo:proposta-a"
    proposta_b = processar("in-3", {"conversation": "na verdade é 124"})
    assert proposta_b.outbound_id == "evo:proposta-b"
    assert fake.cotacoes == []

    if citada == "atual":
        stanza, rotulo = "proposta-b", imovel_b.rotulo_confirmacao
    else:
        stanza, rotulo = "proposta-a", imovel_a.rotulo_confirmacao
    citacao = {
        "stanzaId": stanza,
        "quotedMessage": {"conversation": f"Encontrei: {rotulo}"},
    }
    if tipo == "text":
        message = {
            "extendedTextMessage": {"text": "sim", "contextInfo": citacao}
        }
    else:
        message = {
            "audioMessage": {
                "mimetype": "audio/ogg; codecs=opus",
                "contextInfo": citacao,
            }
        }
    resultado = processar("in-4", message)

    if citada == "atual":
        assert len(fake.cotacoes) == 1
        assert fake.cotacoes[0][2] == "place-ficticio-b"
        assert resultado.estado == (
            EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO.value
        )
    else:
        assert fake.cotacoes == []
        assert resultado.estado == (
            EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA.value
        )


@pytest.mark.parametrize("retorno_a", ["sucesso", "erro"])
@pytest.mark.parametrize("tipo", ["text", "audio"])
@pytest.mark.parametrize("citada", ["atual", "antiga"])
def test_evolution_retorno_tardio_a_nao_restaura_proposta_corrigida_b(
    monkeypatch, tmp_path, retorno_a, tipo, citada
):
    """Envio A pendente + correção B salva: retorno de A não regride estado."""
    import base64
    import json
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from cryptography.fernet import Fernet
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from core.integracoes.evolution import (
        ConfiguracaoEvolution,
        EvolutionAdapter,
        nome_instancia_evolution,
    )
    from core.integracoes.provedores import RespostaProvedor
    from core.seguranca.contexto import ContextoExecucao as _Ctx
    from infra.assistente_atendimento.canal_estado_sqlalchemy import (
        EncryptedSQLAlchemyChannelStateStore,
    )
    from migrations.runner import run_migrations

    monkeypatch.setenv(
        "FM_AI_SECRET_MASTER_KEY", Fernet.generate_key().decode("ascii")
    )
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path}/canal-ficticio.db", future=True
    )
    run_migrations(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    instancia = nome_instancia_evolution(TENANT, UNIDADE)
    envio_a_iniciado = threading.Event()
    liberar_a = threading.Event()
    saidas = {
        "pergunta": "saida-inicial",
        "Palmeiras": "proposta-a",
        "Ipês": "proposta-b",
    }

    class HTTPFakeBloqueante:
        def request(self, **kwargs):
            url = kwargs["url"]
            if "connectionState" in url:
                return RespostaProvedor(
                    status_code=200,
                    payload={
                        "instance": {
                            "instanceName": instancia,
                            "state": "open",
                        }
                    },
                )
            if "sendText" in url:
                texto = kwargs["json_body"]["text"]
                if "Palmeiras" in texto:
                    envio_a_iniciado.set()
                    assert liberar_a.wait(timeout=10)
                    if retorno_a == "erro":
                        return RespostaProvedor(status_code=500, payload={})
                    return RespostaProvedor(
                        status_code=200,
                        payload={"key": {"id": "proposta-a"}},
                    )
                saida = next(
                    valor
                    for trecho, valor in saidas.items()
                    if trecho in texto
                ) if any(trecho in texto for trecho in saidas) else "saida-final"
                return RespostaProvedor(
                    status_code=200, payload={"key": {"id": saida}}
                )
            if "getBase64FromMediaMessage" in url:
                return RespostaProvedor(
                    status_code=200,
                    payload={
                        "base64": base64.b64encode(b"audio-ficticio").decode(),
                        "mimetype": "audio/ogg",
                    },
                )
            raise AssertionError(url)

    adapter = EvolutionAdapter(
        configuracao=ConfiguracaoEvolution(
            base_url="https://evolution.internal.example",
            api_key="chave-ficticia",
            webhook_token="w" * 32,
            instance_name=instancia,
        ),
        http=HTTPFakeBloqueante(),
    )
    imovel_a = _sugestao()
    imovel_b = _sugestao(
        numero="124",
        logradouro="Rua dos Ipês Fictícia",
        place_id="place-ficticio-b",
    )

    class RuntimeEvolutionFake(RuntimeFake):
        def interpretar_texto(self, **_kwargs):
            base = _runtime()
            return replace(
                base,
                contexto=replace(
                    base.contexto,
                    cliente=ClienteAtendimento(
                        tipo=TipoClienteAtendimento.NOVO, cliente_ref=None
                    ),
                ),
            )

        def transcrever_audio(self, **_kwargs):
            return "sim"

    fake = RuntimeEvolutionFake(sugestoes=[imovel_a, imovel_b])
    canal = RuntimeCanalWhatsAppV1(factory, runtime=fake, handoff=HandoffFake())

    def entrada(msg_id, message):
        body = json.dumps(
            {
                "instance": instancia,
                "event": "messages.upsert",
                "data": {
                    "key": {
                        "id": msg_id,
                        "remoteJid": "5511999999999@s.whatsapp.net",
                        "fromMe": False,
                    },
                    "message": message,
                    "messageTimestamp": 1,
                },
            }
        ).encode()
        return adapter.extrair_mensagens_whatsapp(
            payload_bruto=body, assinatura="w" * 32
        )[0]

    def processar(msg_id, message):
        return canal.processar_mensagem(
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            mensagem=entrada(msg_id, message),
            adapter=adapter,
        )

    processar("in-1", {"conversation": "quero uma pizza"})
    with ThreadPoolExecutor(max_workers=1) as executor:
        futuro_a = executor.submit(
            processar, "in-2", {"conversation": "99999-000 número 123"}
        )
        assert envio_a_iniciado.wait(timeout=10)
        proposta_b = processar("in-3", {"conversation": "na verdade é 124"})
        assert proposta_b.outbound_id == "evo:proposta-b"
        assert fake.cotacoes == []
        liberar_a.set()
        resultado_a = futuro_a.result(timeout=10)
    if retorno_a == "sucesso":
        assert resultado_a.outbound_id == "evo:proposta-a"
    else:
        assert resultado_a.outbound_id is None

    # B continua vigente, vinculada à própria mensagem, sem pendência de A.
    db = factory()
    try:
        contexto = _Ctx(
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            usuario_id="agente-ficticio",
            papeis=frozenset(),
            permissoes=frozenset(),
            correlation_id="corr-ficticia",
            solicitado_em=datetime.now(timezone.utc),
            origem="teste.ficticio",
            unidades_permitidas=frozenset({UNIDADE}),
        )
        persistido = EncryptedSQLAlchemyChannelStateStore(db).obter(
            contexto=contexto,
            canal="whatsapp",
            recipient="5511999999999",
        )
    finally:
        db.close()
    assert persistido is not None
    assert persistido.ultimo_inbound_id == "evo:in-3"
    assert persistido.ultimo_outbound_id == "evo:proposta-b"
    sugerido = persistido.state["resultado"]["carrinho"]["endereco_sugerido"]
    assert sugerido["place_id"] == "place-ficticio-b"
    assert sugerido["mensagem_proposta_id"] == "evo:proposta-b"
    auditoria = dict(persistido.state["resultado"]["auditoria"])
    assert auditoria.get("envio_pendente") != "1"
    assert fake.cotacoes == []

    stanza, rotulo = (
        ("proposta-b", imovel_b.rotulo_confirmacao)
        if citada == "atual"
        else ("proposta-a", imovel_a.rotulo_confirmacao)
    )
    citacao = {
        "stanzaId": stanza,
        "quotedMessage": {"conversation": f"Encontrei: {rotulo}"},
    }
    message = (
        {"extendedTextMessage": {"text": "sim", "contextInfo": citacao}}
        if tipo == "text"
        else {
            "audioMessage": {
                "mimetype": "audio/ogg; codecs=opus",
                "contextInfo": citacao,
            }
        }
    )
    resultado = processar("in-4", message)
    if citada == "atual":
        assert len(fake.cotacoes) == 1
        assert fake.cotacoes[0][2] == "place-ficticio-b"
        assert resultado.estado == (
            EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO.value
        )
    else:
        assert fake.cotacoes == []
        assert resultado.estado == (
            EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA.value
        )


@pytest.mark.parametrize("cep_malformado", ["9999900", "999990000"])
def test_cep_malformado_nao_e_mascarado_por_cep_pendente(cep_malformado):
    """Tentativa malformada avisa antes de consultar; nunca usa o antigo."""
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000")
    assert "número do imóvel" in atual.resultado.mensagem

    atual = _avancar(canal, atual, f"{cep_malformado} número 123")

    assert fake.consultas == []
    assert fake.cotacoes == []
    assert f"{len(cep_malformado)} dígitos" in atual.resultado.mensagem
    assert "00000-000" in atual.resultado.mensagem
    assert atual.resultado.carrinho.endereco_cep_solicitado is None
    assert atual.resultado.carrinho.endereco_numero_solicitado == NUMERO
    assert ("cep_invalido_digitos", str(len(cep_malformado))) in (
        atual.resultado.auditoria
    )

    # Corrigido o CEP, o número preservado completa a consulta.
    atual = _avancar(canal, atual, "99999-000")
    assert fake.consultas == [(CEP, NUMERO, None)]


def test_cep_valido_divergente_substitui_pendente_e_consulta_o_novo():
    fake = RuntimeFake(
        sugestoes=[replace(_sugestao(), cep="88888000")]
    )
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000")
    atual = _avancar(canal, atual, "88888-000 número 123")

    assert fake.consultas == [("88888000", NUMERO, None)]


def test_correcao_cep_malformado_na_confirmacao_nao_reusa_sugestao():
    fake = RuntimeFake()
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000 número 123")
    assert len(fake.consultas) == 1

    atual = _avancar(canal, atual, "8888800 número 456")

    assert len(fake.consultas) == 1
    assert fake.cotacoes == []
    assert "7 dígitos" in atual.resultado.mensagem
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    assert atual.resultado.carrinho.endereco_sugerido is None
    assert atual.resultado.carrinho.endereco_cep_solicitado is None
    assert atual.resultado.carrinho.endereco_numero_solicitado == "456"


def test_frase_meta_nao_vira_rua_nem_pergunta_bairro():
    """'Não sei o nome da rua, puxa pelo CEP' não é logradouro."""
    fake = RuntimeFake(erro_consulta="endereco_maps_parcial")
    runtime = _runtime(
        mensagem="Já tenho o CEP e o número. Qual é a rua?",
        carrinho=_carrinho(
            endereco_cep_solicitado=CEP,
            endereco_numero_solicitado=NUMERO,
        ),
    )
    atual = _avancar(
        _canal(fake),
        runtime,
        "vou enviar o cep pois não sei o nome da rua, puxa pelo cep",
    )

    # Reconsulta limpa só CEP+número; a frase não é guardada como rua.
    assert fake.consultas == [(CEP, NUMERO, None)]
    assert "bairro" not in atual.resultado.mensagem
    assert atual.resultado.carrinho.endereco_solicitado is None


def test_estado_poluido_cep_valido_limpa_parcial_e_reconsulta_maps():
    """Rua guardada que é frase do cliente não contamina a reconsulta."""
    fake = RuntimeFake()
    runtime = _runtime(
        mensagem="Já tenho o CEP, o número e a rua. Qual é o bairro?",
        carrinho=_carrinho(
            endereco_solicitado="não sei o nome da rua, puxa pelo cep",
            endereco_cep_solicitado=CEP,
            endereco_numero_solicitado=NUMERO,
        ),
    )
    atual = _avancar(_canal(fake), runtime, "99999-000")

    assert fake.consultas == [(CEP, NUMERO, None)]
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )


def test_cep_novo_descarta_rua_guardada_do_endereco_anterior():
    fake = RuntimeFake(sugestoes=[replace(_sugestao(), cep="88888000")])
    runtime = _runtime(
        carrinho=_carrinho(
            endereco_solicitado="Rua Antiga Fictícia",
            endereco_cep_solicitado=CEP,
            endereco_numero_solicitado=NUMERO,
        ),
    )
    atual = _avancar(_canal(fake), runtime, "88888-000")

    assert fake.consultas == [("88888000", NUMERO, None)]
    assert atual.resultado.carrinho.endereco_solicitado is None


def test_rua_legitima_apos_falha_consulta_com_rua_e_numero():
    fake = RuntimeFake(erro_consulta="endereco_maps_parcial")
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000 número 123")
    assert "Qual é a rua?" in atual.resultado.mensagem

    fake.erro_consulta = None
    atual = _avancar(canal, atual, "Rua das Palmeiras Fictícia")
    assert fake.consultas[-1][0:2] == (CEP, NUMERO)
    assert "Rua das Palmeiras Fictícia" in (fake.consultas[-1][2] or "")
    assert atual.resultado.estado is (
        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    )


def test_anti_loop_mesma_consulta_falha_escala_para_humano():
    fake = RuntimeFake(erro_consulta="endereco_maps_parcial")
    canal = _canal(fake)
    atual = _avancar(canal, _runtime(), "99999-000 número 123")
    assert "Qual é a rua?" in atual.resultado.mensagem

    atual = _avancar(canal, atual, "puxa pelo cep")
    # Segunda falha igual: mensagem muda, pede rua+bairro ou conferir CEP.
    assert "rua e o bairro" in atual.resultado.mensagem
    assert atual.resultado.estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA

    atual = _avancar(canal, atual, "puxa pelo cep")
    assert len(fake.consultas) == 3
    assert atual.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO
    assert fake.cotacoes == []


def test_estado_endereco_expira_apos_duas_horas_mas_checkout_nao():
    from datetime import timedelta

    from application.assistente_channel_runtime import _estado_conversa_expirado

    agora = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)
    antigo = agora - timedelta(hours=6)
    recente = agora - timedelta(minutes=30)
    assert _estado_conversa_expirado(
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA, antigo, agora
    )
    assert not _estado_conversa_expirado(
        EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA, recente, agora
    )
    assert not _estado_conversa_expirado(
        EstadoAtendimento.CHECKOUT_REGISTRADO, antigo, agora
    )
    assert not _estado_conversa_expirado(
        EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE, antigo, agora
    )
    # Handoff tem regra própria de reabertura preservando o carrinho.
    assert not _estado_conversa_expirado(
        EstadoAtendimento.HANDOFF_HUMANO, antigo, agora
    )
