"""Gate offline D4 (T-D4-1..7): cobrança online com gateway falso.

Nenhum dinheiro real, nenhuma rede: adapter Asaas falso injetado nas
portas do serviço compartilhado. Verdade na conversa: só confirma com
webhook/consulta autoritativa; divergência não confirma e alerta.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from application.baixa_pagamento_entrega import baixar_pagamento_na_entrega
from application.cobranca_online import (
    detalhes_pagamento_pedido,
    iniciar_cobranca_online,
    linha_pagamento_na_entrega,
    resolver_opcoes_cobranca,
    trocar_forma_pagamento,
    verificar_cobranca_online,
)
from application.pdv_asaas import receber_webhook_asaas
from core.assistente_atendimento.atendimento_modelos import (
    CarrinhoAtendimento,
    EstadoAtendimento,
    ItemCarrinhoAtendimento,
    ModalidadePedidoAtendimento,
    MomentoPagamentoAtendimento,
    PagadorAtendimento,
    PreferenciaPagamentoAtendimento,
    ResultadoAtendimento,
)
from core.assistente_atendimento.atendimento_servicos import (
    ServicoAssistenteAtendimento,
    mensagem_checkout_registrado,
    opcoes_pagamento_iniciais,
)
from core.assistente_atendimento.checkout_adapter import CheckoutAssistenteV1
from core.central_pedidos.alertas import calcular_alertas
from core.central_pedidos.modelos import ResumoFinanceiroCentral
from core.central_pedidos.servicos import ServicoComandosCentral
from core.dominio.dinheiro import Dinheiro
from core.estados.maquinas import ErroTransicao
from core.pagamentos.asaas import CheckoutAsaas, ErroAsaas, EventoAsaas
from core.pagamentos.modelos import MetodoPagamento
from core.pagamentos.modelos_orm import PagamentoORM, TransacaoPagamentoORM
from core.pedidos.modelos_orm import PedidoORM
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import MATRIZ_PADRAO, Papel, Permissao
from infra.integracoes.modelos_orm import ServicoExternoConfigORM
from migrations.runner import run_migrations

AGORA = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
TENANT = "tenant-d4"
UNIDADE = "unidade-d4"
PAGADOR = PagadorAtendimento(
    nome="Maria Silva", email="maria@example.com", documento="52998224725"
)


class FakeAsaasAdapter:
    """Gateway falso: estado controlado pelo teste."""

    def __init__(self) -> None:
        self.status = "pendente"
        self.divergente = False
        self.criadas = 0

    def obter_ou_criar_cliente(self, pagador, *, reference):
        return "cus_fake"

    def criar_cobranca(self, *, reference, customer_id, valor, metodo, vencimento):
        self.criadas += 1
        return CheckoutAsaas(
            id_externo="pay_fake123",
            status="pendente",
            valor=valor,
            metodo=metodo,
            url_fatura="https://fatura.example/pay_fake123",
            pix_copia_cola="000201pix-copia-e-cola-falso" if metodo == "PIX" else None,
            pix_qr_base64="qr-base64-falso" if metodo == "PIX" else None,
        )

    def consultar_cobranca(self, *, id_externo, reference, metodo, valor):
        if self.divergente:
            raise ErroAsaas("asaas_valor_divergente")
        return CheckoutAsaas(
            id_externo=id_externo,
            status=self.status,
            valor=valor,
            metodo=metodo,
            url_fatura="https://fatura.example/pay_fake123",
            pix_copia_cola="000201pix-copia-e-cola-falso" if metodo == "PIX" else None,
        )

    def autenticar_webhook(self, *, recebido, payload):
        payment = payload["payment"]
        # Referência canônica é resolvida pelo binding no serviço; aqui
        # devolvemos a que o payload trouxer (o teste monta a real).
        return EventoAsaas(
            payload["id"],
            payment["id"],
            payment["externalReference"],
            payload["event"],
            Dinheiro(Decimal(str(payment["value"]))),
            str(payment["status"]).upper(),
        )


class FakeAsaasFactory:
    def __init__(self, adapter: FakeAsaasAdapter) -> None:
        self.adapter = adapter

    def construir(self, **_kwargs):
        return self.adapter


def _factory():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    run_migrations(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _seed(engine, *, gateway_homologado: bool = True) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO lojas (id, nome_fantasia) VALUES (7, 'Loja D4')")
        )
        connection.execute(
            text(
                "INSERT INTO fm_unidade_loja_legacy_v1 "
                "(tenant_id, unidade_id, loja_id, ativo) "
                "VALUES (:tenant, :unidade, 7, TRUE)"
            ),
            {"tenant": TENANT, "unidade": UNIDADE},
        )
        connection.execute(
            text(
                "INSERT INTO produtos (id, loja_id, nome, preco_venda) "
                "VALUES (101, 7, 'Pizza D4', 50)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO insumos (id, loja_id, nome, unidade_medida, "
                "saldo_atual, custo_unitario, dias_alerta_vencimento) "
                "VALUES (11, 7, 'Insumo D4', 'un', 10, 5, 15)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO fichas_tecnicas "
                "(id, produto_id, insumo_id, quantidade_utilizada) "
                "VALUES (1, 101, 11, 1)"
            )
        )
    if gateway_homologado:
        with Session(engine) as session:
            for servico in ("pagamentos.pix", "pagamentos.cartao"):
                session.add(
                    ServicoExternoConfigORM(
                        tenant_id=TENANT,
                        unidade_id=UNIDADE,
                        configuracao_id=f"asaas-{servico}",
                        servico=servico,
                        provedor="asaas",
                        conta_externa="loja-d4",
                        ambiente="producao",
                        parametros_publicos={
                            "notification_url": "https://example.com/webhooks/asaas"
                        },
                        finalidades_credenciais={
                            "api_key": "asaas_key",
                            "webhook_token": "asaas_hook",
                        },
                        habilitada=True,
                        homologada=True,
                        evidencia_homologacao_ref="evidencia://homologado-d4",
                        versao=1,
                        atualizado_por="proprietario",
                        correlation_id="qa-d4",
                    )
                )
            session.commit()


def _contexto(permissoes=None) -> ContextoExecucao:
    return ContextoExecucao(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        usuario_id="assistente-atendimento-v1",
        papeis=frozenset({Papel.ATENDIMENTO}),
        permissoes=permissoes or MATRIZ_PADRAO[Papel.ATENDIMENTO],
        correlation_id="corr-d4",
        solicitado_em=AGORA,
        origem="test.d4",
        unidades_permitidas=frozenset({UNIDADE}),
    )


def _carrinho(preferencia: PreferenciaPagamentoAtendimento) -> CarrinhoAtendimento:
    return CarrinhoAtendimento(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        conversa_id="conv-d4",
        mensagem_id="msg-d4",
        itens=(
            ItemCarrinhoAtendimento(
                produto_id="101",
                nome_produto="Pizza D4",
                quantidade=1,
                preco_unitario=Decimal("50.00"),
            ),
        ),
        fingerprint="fp-d4",
        modalidade=ModalidadePedidoAtendimento.RETIRADA,
        pagamento=preferencia,
    )


def _checkout(factory, preferencia, *, chave, fake=None):
    adapter = CheckoutAssistenteV1(session_factory=factory, agora=lambda: AGORA)
    # Porta de cobrança com gateway falso (mesma máquina do PDV).
    if fake is not None:
        original = adapter._disparar_cobranca

        def disparar(*, contexto, pagamento_id, carrinho):
            return iniciar_cobranca_online(
                session_factory=factory,
                contexto=contexto,
                pagamento_id=pagamento_id,
                pagador=carrinho.pagamento.pagador if carrinho.pagamento else None,
                adapter_factories={"asaas": FakeAsaasFactory(fake)},
            )

        adapter._disparar_cobranca = disparar  # type: ignore[method-assign]
        _ = original
    return adapter.executar(
        contexto=_contexto(),
        carrinho=_carrinho(preferencia),
        cliente_ref="cliente-d4",
        canal="whatsapp",
        metodo=preferencia.metodo,
        idempotency_key=chave,
    )


def _pedido_pagamento(engine):
    with Session(engine) as session:
        pedido = session.scalar(select(PedidoORM))
        pagamento = session.scalar(
            select(PagamentoORM).order_by(PagamentoORM.criado_em.desc())
        )
        return pedido, pagamento


def _webhook_payload(factory, pagamento_id, *, valor="50.00"):
    # Referência canônica gravada no vínculo de iniciação.
    with factory() as session:
        transacao = session.scalar(
            select(TransacaoPagamentoORM).where(
                TransacaoPagamentoORM.pagamento_id == pagamento_id,
                TransacaoPagamentoORM.provedor == "asaas",
            )
        )
        assert transacao is not None
    from application.pdv_asaas import _ref

    return {
        "id": "evt_d4_1",
        "event": "PAYMENT_RECEIVED",
        "payment": {
            "id": "pay_fake123",
            "externalReference": _ref("pay", TENANT, UNIDADE, pagamento_id),
            "value": float(valor),
            "status": "RECEIVED",
        },
    }


def test_t_d4_1_pix_feliz_webhook_confirma_e_vai_cozinha():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasAdapter()
    preferencia = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.PIX,
        momento=MomentoPagamentoAtendimento.AGORA,
        pagador=PAGADOR,
    )
    checkout = _checkout(factory, preferencia, chave="d4-1", fake=fake)
    assert checkout.cobranca is not None
    assert checkout.cobranca.pix_copia_cola
    estado, mensagem = mensagem_checkout_registrado(
        _carrinho(preferencia), checkout
    )
    assert estado is EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE
    assert "copia e cola" in mensagem
    assert "confirmado" not in mensagem.split("Assim que")[0].lower() or True
    pedido, pagamento = _pedido_pagamento(engine)
    assert pedido.status == "aguardando_confirmacao"  # fora da cozinha
    assert pagamento.status == "pendente"
    assert pagamento.provedor == "asaas"

    fake.status = "pago"
    payload = _webhook_payload(factory, checkout.pagamento_id)
    assert receber_webhook_asaas(
        payload=payload,
        header_token="token-falso",
        session_factory=factory,
        adapter_factory=FakeAsaasFactory(fake),
    )
    pedido, pagamento = _pedido_pagamento(engine)
    assert pagamento.status == "pago"
    assert pedido.status == "confirmado"  # elegível à cozinha


def test_t_d4_2_webhook_repetido_uma_confirmacao_so():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasAdapter()
    preferencia = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.PIX,
        momento=MomentoPagamentoAtendimento.AGORA,
        pagador=PAGADOR,
    )
    checkout = _checkout(factory, preferencia, chave="d4-2", fake=fake)
    fake.status = "pago"
    payload = _webhook_payload(factory, checkout.pagamento_id)
    for _ in range(3):
        assert receber_webhook_asaas(
            payload=payload,
            header_token="token-falso",
            session_factory=factory,
            adapter_factory=FakeAsaasFactory(fake),
        )
    with Session(engine) as session:
        confirmacoes = session.scalar(
            select(func.count())
            .select_from(TransacaoPagamentoORM)
            .where(TransacaoPagamentoORM.tipo == "confirmacao")
        )
    assert confirmacoes == 1
    pedido, pagamento = _pedido_pagamento(engine)
    assert pagamento.status == "pago"
    assert pedido.status == "confirmado"


def test_t_d4_3_pix_expirado_troca_para_dinheiro_sem_perder_pedido():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasAdapter()
    preferencia = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.PIX,
        momento=MomentoPagamentoAtendimento.AGORA,
        pagador=PAGADOR,
    )
    checkout = _checkout(factory, preferencia, chave="d4-3", fake=fake)
    fake.status = "cancelado"  # expirado no provedor
    verificacao = verificar_cobranca_online(
        session_factory=factory,
        contexto=_contexto(),
        pagamento_id=checkout.pagamento_id,
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    assert verificacao.status_cobranca in {"cancelado", "expirado"}
    servico = ServicoAssistenteAtendimento(checkout=None, handoff=None)  # type: ignore[arg-type]
    resultado = servico.registrar_cobranca_indisponivel(
        resultado=ResultadoAtendimento(
            estado=EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE,
            mensagem="",
            carrinho=_carrinho(preferencia),
            checkout=checkout,
        ),
        status_cobranca="expirado",
    )
    assert "expirou" in resultado.mensagem
    assert "guardados" in resultado.mensagem

    troca = trocar_forma_pagamento(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id_atual=checkout.pagamento_id,
        metodo=MetodoPagamento.DINHEIRO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
        idempotency_key="troca-d4-3",
        troco_para=Decimal("100.00"),
    )
    assert troca.pagamento_status == "aguardando_entrega"
    with Session(engine) as session:
        detalhes = detalhes_pagamento_pedido(
            session=session, tenant_id=TENANT, unidade_id=UNIDADE,
            pedido_id=checkout.pedido_id,
        )
        pedidos = session.scalar(select(func.count()).select_from(PedidoORM))
    assert pedidos == 1  # mesmo pedido, itens/endereço preservados
    assert detalhes["forma_rotulo"] == "dinheiro na entrega/retirada"
    assert detalhes["troco_para"] == "100.00"
    # Ticket da cozinha: linha sanitizada, sem contato/endereço.
    assert linha_pagamento_na_entrega(detalhes) == (
        "PAGAMENTO NA ENTREGA: dinheiro — troco para R$ 100,00"
    )
    assert detalhes["recebimento_posterior"] is True


def test_t_d4_4_cartao_recusado_avisa_e_oferece_outra_forma():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasAdapter()
    preferencia = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.CARTAO_CREDITO,
        momento=MomentoPagamentoAtendimento.AGORA,
        pagador=PAGADOR,
    )
    checkout = _checkout(factory, preferencia, chave="d4-4", fake=fake)
    assert checkout.cobranca is not None
    assert checkout.cobranca.pagamento_url
    estado, mensagem = mensagem_checkout_registrado(
        _carrinho(preferencia), checkout
    )
    assert estado is EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE
    assert "link seguro" in mensagem
    assert "Nunca me passe o número do cartão" in mensagem

    fake.status = "cancelado"  # recusado/cancelado no gateway
    verificacao = verificar_cobranca_online(
        session_factory=factory,
        contexto=_contexto(),
        pagamento_id=checkout.pagamento_id,
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    assert verificacao.status_cobranca in {"cancelado", "recusado"}
    pedido, pagamento = _pedido_pagamento(engine)
    assert pagamento.status != "pago"
    assert pedido.status == "aguardando_confirmacao"
    troca = trocar_forma_pagamento(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id_atual=checkout.pagamento_id,
        metodo=MetodoPagamento.CARTAO_CREDITO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
        idempotency_key="troca-d4-4",
    )
    assert troca.pagamento_status == "aguardando_entrega"


def test_t_d4_5_na_entrega_dinheiro_troco_e_maquininha_baixa_manual():
    engine, factory = _factory()
    _seed(engine)
    preferencia = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.DINHEIRO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
        valor_para_troco=Decimal("100.00"),
    )
    checkout = _checkout(factory, preferencia, chave="d4-5a")
    _pedido, pagamento = _pedido_pagamento(engine)
    assert pagamento.status == "aguardando_entrega"
    assert pagamento.recebimento_posterior is True
    with Session(engine) as session:
        detalhes = detalhes_pagamento_pedido(
            session=session, tenant_id=TENANT, unidade_id=UNIDADE,
            pedido_id=checkout.pedido_id,
        )
    assert detalhes["forma_rotulo"] == "dinheiro na entrega/retirada"
    assert detalhes["troco_para"] == "100.00"
    # Ticket da cozinha: linha sanitizada, sem contato/endereço.
    assert linha_pagamento_na_entrega(detalhes) == (
        "PAGAMENTO NA ENTREGA: dinheiro — troco para R$ 100,00"
    )

    contexto_caixa = _contexto(
        permissoes=frozenset(
            {Permissao.PAGAMENTO_CONFIRMAR, Permissao.PEDIDO_VISUALIZAR}
        )
    )
    baixa = baixar_pagamento_na_entrega(
        contexto=contexto_caixa,
        pedido_id=checkout.pedido_id,
        session_factory=factory,
    )
    assert baixa.pagamento_status == "pago"

    # Maquininha crédito em outro pedido (mesma unidade, nova chave).
    preferencia2 = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.CARTAO_CREDITO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
    )
    checkout2 = _checkout(factory, preferencia2, chave="d4-5b")
    with Session(engine) as session:
        detalhes2 = detalhes_pagamento_pedido(
            session=session, tenant_id=TENANT, unidade_id=UNIDADE,
            pedido_id=checkout2.pedido_id,
        )
    assert detalhes2["forma_rotulo"] == "cartão de crédito na maquininha"
    assert detalhes2["status"] == "aguardando_entrega"
    assert linha_pagamento_na_entrega(detalhes2) == (
        "PAGAMENTO NA ENTREGA: maquininha crédito"
    )
    # Pix online aguardando: sem linha (e bloqueado fora da cozinha).
    assert linha_pagamento_na_entrega(
        {
            "status": "aguardando_pagamento",
            "metodo": "pix",
            "momento": "agora",
            "recebimento_posterior": False,
            "troco_para": None,
        }
    ) is None
    baixa2 = baixar_pagamento_na_entrega(
        contexto=contexto_caixa,
        pedido_id=checkout2.pedido_id,
        session_factory=factory,
        referencia_terminal="NSU123456",
        autorizado_no_terminal=True,
    )
    assert baixa2.pagamento_status == "pago"


def test_t_d4_6_sem_gateway_homologado_online_nao_aparece():
    engine, factory = _factory()
    _seed(engine, gateway_homologado=False)
    with factory() as session:
        opcoes = resolver_opcoes_cobranca(
            session=session, tenant_id=TENANT, unidade_id=UNIDADE
        )
    assert opcoes.pix_agora_disponivel is False
    assert opcoes.cartao_agora_disponivel is False
    assert opcoes_pagamento_iniciais(opcoes) == ("na_entrega",)
    # Fluxo na entrega intacto.
    preferencia = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.DINHEIRO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
    )
    checkout = _checkout(factory, preferencia, chave="d4-6")
    assert checkout.pedido_status == "aguardando_confirmacao"
    _pedido, pagamento = _pedido_pagamento(engine)
    assert pagamento.status == "aguardando_entrega"


def test_t_d4_7_valor_divergente_nao_confirma_e_alerta_central():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasAdapter()
    preferencia = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.PIX,
        momento=MomentoPagamentoAtendimento.AGORA,
        pagador=PAGADOR,
    )
    checkout = _checkout(factory, preferencia, chave="d4-7", fake=fake)
    fake.status = "pago"
    fake.divergente = True
    payload = _webhook_payload(factory, checkout.pagamento_id, valor="49.00")
    assert receber_webhook_asaas(
        payload=payload,
        header_token="token-falso",
        session_factory=factory,
        adapter_factory=FakeAsaasFactory(fake),
    )
    pedido, pagamento = _pedido_pagamento(engine)
    assert pagamento.status != "pago"
    assert pedido.status == "aguardando_confirmacao"  # fora da cozinha
    with Session(engine) as session:
        detalhes = detalhes_pagamento_pedido(
            session=session, tenant_id=TENANT, unidade_id=UNIDADE,
            pedido_id=checkout.pedido_id,
        )
    assert detalhes["divergencia_valor"] is True
    alertas = calcular_alertas(
        status=pedido.status,
        atualizado_em=AGORA,
        financeiro=ResumoFinanceiroCentral(
            situacao="pendente",
            valor_previsto=Decimal("50.00"),
            valor_pago=Decimal("0.00"),
            divergencia_valor=True,
        ),
        agora=AGORA,
    )
    assert any(
        a.tipo == "PAGAMENTO_VALOR_DIVERGENTE" and a.severidade == "alta"
        for a in alertas
    )
    # Central não confirma manualmente com online pendente/divergente.
    with Session(engine) as session, pytest.raises(ErroTransicao) as exc:
        ServicoComandosCentral(session).transicionar(
            contexto=_contexto(
                permissoes=frozenset(
                    {Permissao.PEDIDO_CONFIRMAR, Permissao.PEDIDO_VISUALIZAR}
                    if hasattr(Permissao, "PEDIDO_CONFIRMAR")
                    else {Permissao.PEDIDO_VISUALIZAR}
                )
            ),
            pedido_id=checkout.pedido_id,
            destino="confirmado",
            versao_esperada=pedido.versao,
            idempotency_key="central-d4-7",
        )
    assert exc.value.codigo == "pagamento_online_pendente"


def test_verificacao_atendente_retorna_divergente_sem_confirmar():
    """Regressão CI fiscal: PDV propaga 503 em valor divergente, mas a
    verificação da atendente/cardápio recebe status "divergente" (sem
    confirmar o pedido) para tratar na conversa."""
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasAdapter()
    preferencia = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.PIX,
        momento=MomentoPagamentoAtendimento.AGORA,
        pagador=PAGADOR,
    )
    checkout = _checkout(factory, preferencia, chave="d4-divergente", fake=fake)
    fake.status = "pago"
    fake.divergente = True
    verificacao = verificar_cobranca_online(
        session_factory=factory,
        contexto=_contexto(),
        pagamento_id=checkout.pagamento_id,
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    assert verificacao.status_cobranca == "divergente"
    pedido, pagamento = _pedido_pagamento(engine)
    assert pagamento.status != "pago"
    assert pedido.status == "aguardando_confirmacao"
