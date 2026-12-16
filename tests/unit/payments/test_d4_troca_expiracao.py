"""Regressões D4 (Codex PR #283 itens 1, 3 e 4), gate offline.

1. P1 troca de forma: cobrança antiga é cancelada no gateway quando
   há API (Asaas DELETE); sem cancelamento, liquidação tardia não
   confirma o pedido de novo e gera alerta auditável (Central lê
   divergência/liquidação tardia) para conferir/estornar.
2. P2 retry da troca (cardápio): repetir a mesma chave devolve o
   sucesso original, sem conflito de idempotência.
3. P2 nova cobrança pós-expiração: nova obrigação/referência, nunca
   a cobrança morta reapresentada com validade inventada.
"""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from application.cobranca_online import (
    ErroCobrancaOnline,
    detalhes_pagamento_pedido,
    iniciar_cobranca_online,
    regerar_cobranca_online,
    trocar_forma_pagamento,
    verificar_cobranca_online,
)
from application.pdv_asaas import receber_webhook_asaas
from core.assistente_atendimento.atendimento_modelos import (
    MomentoPagamentoAtendimento,
    PreferenciaPagamentoAtendimento,
)
from core.dominio.dinheiro import Dinheiro
from core.pagamentos.adapters import CobrancaProvedor
from core.pagamentos.asaas import AdapterAsaas, CheckoutAsaas, ConfiguracaoAsaas
from core.pagamentos.modelos import MetodoPagamento
from core.pagamentos.modelos_orm import PagamentoORM, TransacaoPagamentoORM
from core.pagamentos.pagarme import AdapterPagarMe, ConfiguracaoPagarMe
from core.pedidos.modelos_orm import PedidoORM
from tests.unit.payments.test_d4_cobranca_online import (
    PAGADOR,
    TENANT,
    UNIDADE,
    FakeAsaasFactory,
    _checkout,
    _contexto,
    _factory,
    _seed,
    _webhook_payload,
)


class FakeAsaasTroca:
    """Asaas falso com cobrança por referência e cancelamento."""

    def __init__(self) -> None:
        self.status_por_id: dict[str, str] = {}
        self.id_por_referencia: dict[str, str] = {}
        self.canceladas: list[str] = []
        self.cancelamento_falha = False
        self.criadas = 0

    def obter_ou_criar_cliente(self, pagador, *, reference):
        return "cus_fake"

    def criar_cobranca(self, *, reference, customer_id, valor, metodo, vencimento):
        if reference not in self.id_por_referencia:
            self.criadas += 1
            id_externo = f"pay_fake{self.criadas}"
            self.id_por_referencia[reference] = id_externo
            self.status_por_id.setdefault(id_externo, "pendente")
        id_externo = self.id_por_referencia[reference]
        return CheckoutAsaas(
            id_externo=id_externo,
            status=self.status_por_id[id_externo],
            valor=valor,
            metodo=metodo,
            url_fatura=f"https://fatura.example/{id_externo}",
            pix_copia_cola=(
                f"000201pix-{id_externo}" if metodo == "PIX" else None
            ),
            pix_qr_base64="qr-falso" if metodo == "PIX" else None,
        )

    def consultar_cobranca(self, *, id_externo, reference, metodo, valor):
        return CheckoutAsaas(
            id_externo=id_externo,
            status=self.status_por_id.get(id_externo, "pendente"),
            valor=valor,
            metodo=metodo,
            url_fatura=f"https://fatura.example/{id_externo}",
            pix_copia_cola=f"000201pix-{id_externo}",
        )

    def cancelar_cobranca(self, *, id_externo):
        if self.cancelamento_falha:
            raise RuntimeError("asaas_http_400")
        self.canceladas.append(id_externo)
        self.status_por_id[id_externo] = "cancelado"
        return True

    def autenticar_webhook(self, *, recebido, payload):
        from core.pagamentos.asaas import EventoAsaas

        payment = payload["payment"]
        return EventoAsaas(
            payload["id"],
            payment["id"],
            payment["externalReference"],
            payload["event"],
            Dinheiro(Decimal(str(payment["value"]))),
            str(payment["status"]).upper(),
        )


def _checkout_pix(factory, fake, chave):
    preferencia = PreferenciaPagamentoAtendimento(
        metodo=MetodoPagamento.PIX,
        momento=MomentoPagamentoAtendimento.AGORA,
        pagador=PAGADOR,
    )
    return _checkout(factory, preferencia, chave=chave, fake=fake)


def _pagamentos(engine):
    with Session(engine) as session:
        return session.scalars(
            select(PagamentoORM).order_by(PagamentoORM.criado_em.asc())
        ).all()


def _payload_troca(engine, pagamento_id):
    with Session(engine) as session:
        transacao = session.scalar(
            select(TransacaoPagamentoORM).where(
                TransacaoPagamentoORM.pagamento_id == pagamento_id,
                TransacaoPagamentoORM.idempotency_key.like("troca:%:obrigacao"),
            )
        )
        return dict(transacao.payload_resumo or {}) if transacao else {}


def test_p1_troca_cancela_cobranca_antiga_no_gateway_asaas():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasTroca()
    checkout = _checkout_pix(factory, fake, "p1-cancel")
    troca = trocar_forma_pagamento(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id_atual=checkout.pagamento_id,
        metodo=MetodoPagamento.DINHEIRO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
        idempotency_key="troca-p1-cancel",
        troco_para=Decimal("100.00"),
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    assert fake.canceladas == ["pay_fake1"]
    payload = _payload_troca(engine, troca.pagamento_id)
    assert payload["substitui_pagamento_id"] == checkout.pagamento_id
    assert payload["cobranca_anterior_gateway"] == "cancelada_no_gateway"


def test_p1_liquidacao_tardia_nao_confirma_e_alerta():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasTroca()
    fake.cancelamento_falha = True  # gateway não cancelou: segue pagável
    checkout = _checkout_pix(factory, fake, "p1-tardia")
    troca = trocar_forma_pagamento(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id_atual=checkout.pagamento_id,
        metodo=MetodoPagamento.DINHEIRO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
        idempotency_key="troca-p1-tardia",
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    assert (
        _payload_troca(engine, troca.pagamento_id)[
            "cobranca_anterior_gateway"
        ]
        == "cancelamento_gateway_falhou"
    )
    # Cliente pagou a cobrança antiga depois da troca; webhook chega.
    fake.status_por_id["pay_fake1"] = "pago"
    payload = _webhook_payload(factory, checkout.pagamento_id)
    payload["payment"]["id"] = "pay_fake1"
    for _ in range(2):  # repetido: um alerta só, ack sempre
        assert receber_webhook_asaas(
            payload=payload,
            header_token="token-falso",
            session_factory=factory,
            adapter_factory=FakeAsaasFactory(fake),
        )
    pagamentos = _pagamentos(engine)
    antigo = next(p for p in pagamentos if p.id == checkout.pagamento_id)
    novo = next(p for p in pagamentos if p.id == troca.pagamento_id)
    assert antigo.status == "cancelado"  # nunca vira pago
    assert novo.status == "aguardando_entrega"
    with Session(engine) as session:
        pedido = session.scalar(select(PedidoORM))
        confirmacoes = session.scalar(
            select(func.count())
            .select_from(TransacaoPagamentoORM)
            .where(TransacaoPagamentoORM.tipo == "confirmacao")
        )
        alertas = session.scalars(
            select(TransacaoPagamentoORM).where(
                TransacaoPagamentoORM.pagamento_id == checkout.pagamento_id
            )
        ).all()
        detalhes = detalhes_pagamento_pedido(
            session=session,
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            pedido_id=checkout.pedido_id,
        )
    assert pedido.status == "aguardando_confirmacao"  # fora da cozinha
    assert confirmacoes == 0
    tardias = [
        t
        for t in alertas
        if dict(t.payload_resumo or {}).get("liquidacao_tardia") == "1"
    ]
    assert len(tardias) == 1
    assert (
        dict(tardias[0].payload_resumo)["acao_requerida"]
        == "conferir_e_estornar_no_gateway"
    )
    # Central lê o alerta pelo pedido (obrigação substituída incluída).
    assert detalhes["liquidacao_tardia"] is True
    assert detalhes["divergencia_valor"] is True


def test_p1_troca_bloqueada_se_cobranca_antiga_ja_liquidou():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasTroca()
    checkout = _checkout_pix(factory, fake, "p1-pago")
    fake.status_por_id["pay_fake1"] = "pago"  # webhook ainda não chegou
    with pytest.raises(ErroCobrancaOnline, match="pagamento_ja_liquidado"):
        trocar_forma_pagamento(
            session_factory=factory,
            contexto=_contexto(),
            pedido_id=checkout.pedido_id,
            pagamento_id_atual=checkout.pagamento_id,
            metodo=MetodoPagamento.DINHEIRO,
            momento=MomentoPagamentoAtendimento.NA_ENTREGA,
            idempotency_key="troca-p1-pago",
            adapter_factories={"asaas": FakeAsaasFactory(fake)},
        )
    pagamentos = _pagamentos(engine)
    assert len(pagamentos) == 1  # nenhuma segunda obrigação cobrável
    assert pagamentos[0].status == "pago"


def test_p2_retry_troca_cardapio_devolve_sucesso_original():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasTroca()
    checkout = _checkout_pix(factory, fake, "p2-retry")
    troca = trocar_forma_pagamento(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id_atual=checkout.pagamento_id,
        metodo=MetodoPagamento.DINHEIRO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
        idempotency_key="troca-p2-retry-123",
        troco_para=Decimal("100.00"),
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    # Cardápio resolve o vigente (já o novo) e repete o mesmo pedido.
    with Session(engine) as session:
        detalhes = detalhes_pagamento_pedido(
            session=session,
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            pedido_id=checkout.pedido_id,
        )
    assert detalhes["pagamento_id"] == troca.pagamento_id
    retry = trocar_forma_pagamento(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id_atual=str(detalhes["pagamento_id"]),
        metodo=MetodoPagamento.DINHEIRO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
        idempotency_key="troca-p2-retry-123",
        troco_para=Decimal("100.00"),
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    assert retry.idempotente is True
    assert retry.pagamento_id == troca.pagamento_id
    assert len(_pagamentos(engine)) == 2
    # Mesma chave com forma diferente continua divergência, não sucesso.
    with pytest.raises(
        ErroCobrancaOnline, match="troca_idempotencia_divergente"
    ):
        trocar_forma_pagamento(
            session_factory=factory,
            contexto=_contexto(),
            pedido_id=checkout.pedido_id,
            pagamento_id_atual=troca.pagamento_id,
            metodo=MetodoPagamento.CARTAO_CREDITO,
            momento=MomentoPagamentoAtendimento.NA_ENTREGA,
            idempotency_key="troca-p2-retry-123",
            adapter_factories={"asaas": FakeAsaasFactory(fake)},
        )


def test_p2_regerar_pos_expiracao_cria_nova_referencia():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasTroca()
    checkout = _checkout_pix(factory, fake, "p2-expira")
    fake.status_por_id["pay_fake1"] = "cancelado"  # expirou no gateway
    regerada = regerar_cobranca_online(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id=checkout.pagamento_id,
        metodo=MetodoPagamento.PIX,
        pagador=PAGADOR,
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    assert regerada.nova_obrigacao is True
    assert regerada.pagamento_id != checkout.pagamento_id
    assert regerada.cobranca.pix_copia_cola == "000201pix-pay_fake2"
    assert fake.criadas == 2
    pagamentos = _pagamentos(engine)
    antigo = next(p for p in pagamentos if p.id == checkout.pagamento_id)
    assert antigo.status == "cancelado"
    # Retry da regeração (resposta perdida) devolve a mesma nova.
    retry = regerar_cobranca_online(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id=checkout.pagamento_id,
        metodo=MetodoPagamento.PIX,
        pagador=PAGADOR,
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    assert retry.pagamento_id == regerada.pagamento_id
    assert fake.criadas == 2


def test_p2_regerar_pendente_devolve_mesma_sem_validade_inventada():
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasTroca()
    checkout = _checkout_pix(factory, fake, "p2-pendente")
    regerada = regerar_cobranca_online(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id=checkout.pagamento_id,
        metodo=MetodoPagamento.PIX,
        pagador=PAGADOR,
        adapter_factories={"asaas": FakeAsaasFactory(fake)},
    )
    assert regerada.nova_obrigacao is False
    assert regerada.pagamento_id == checkout.pagamento_id
    assert regerada.cobranca.expira_em is None
    assert fake.criadas == 1
    # Iniciar de novo obrigação cancelada é erro honesto, não reuso.
    fake.status_por_id["pay_fake1"] = "cancelado"
    with pytest.raises(ErroCobrancaOnline, match="cobranca_encerrada"):
        iniciar_cobranca_online(
            session_factory=factory,
            contexto=_contexto(),
            pagamento_id=checkout.pagamento_id,
            pagador=PAGADOR,
            adapter_factories={"asaas": FakeAsaasFactory(fake)},
        )


def test_asaas_adapter_cancelar_cobranca_delete():
    requisicoes = []

    def handler(request: httpx.Request) -> httpx.Response:
        requisicoes.append((request.method, request.url.path))
        return httpx.Response(200, json={"deleted": True, "id": "pay_123"})

    adapter = AdapterAsaas(
        ConfiguracaoAsaas(
            api_key="chave-teste",
            ambiente="sandbox",
            webhook_token="t" * 32,
        ),
        transporte=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert adapter.cancelar_cobranca(id_externo="pay_123") is True
    assert requisicoes == [("DELETE", "/v3/payments/pay_123")]


def test_pagarme_link_expirado_nao_volta_como_pendente():
    adapter = AdapterPagarMe(
        ConfiguracaoPagarMe(
            api_key="sk_test_x", webhook_token="t" * 32, ambiente="sandbox"
        ),
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(500, json={})
            )
        ),
    )
    raw = {
        "id": "pl_12345678",
        "order_code": "kd-referencia",
        "status": "expired",
        "url": "https://payment-link.pagar.me/pl_12345678",
        "payment_settings": {"accepted_payment_methods": ["pix"]},
        "cart_settings": {
            "items": [{"amount": 5000, "default_quantity": 1}]
        },
    }
    link = adapter._link(
        raw, reference="kd-referencia", amount=Dinheiro(Decimal("50.00")),
        method="pix",
    )
    assert link.status == "expirado"


def test_p1_troca_recusada_sem_pagador_nao_cancela_asaas():
    """Revisão #287 P1: substituta inviável não mata a cobrança antiga."""
    engine, factory = _factory()
    _seed(engine)
    fake = FakeAsaasTroca()
    checkout = _checkout_pix(factory, fake, "p1-sem-pagador")
    # Cartão agora via Asaas exige pagador; sem ele a troca é recusada
    # e a cobrança Pix anterior NÃO pode ter sido cancelada no gateway.
    with pytest.raises(
        ErroCobrancaOnline, match="dados_pagador_obrigatorios"
    ):
        trocar_forma_pagamento(
            session_factory=factory,
            contexto=_contexto(),
            pedido_id=checkout.pedido_id,
            pagamento_id_atual=checkout.pagamento_id,
            metodo=MetodoPagamento.CARTAO_CREDITO,
            momento=MomentoPagamentoAtendimento.AGORA,
            idempotency_key="troca-p1-sem-pagador",
            pagador=None,
            adapter_factories={"asaas": FakeAsaasFactory(fake)},
        )
    assert fake.canceladas == []
    assert fake.status_por_id["pay_fake1"] == "pendente"
    pagamentos = _pagamentos(engine)
    assert len(pagamentos) == 1  # nenhuma substituta, antiga ativa
    assert pagamentos[0].status != "cancelado"


class FakePagBankTroca:
    """PagBank falso: só consulta (sem cancelamento no adapter)."""

    def __init__(self) -> None:
        self.status = "pendente"

    def consultar_transacao(self, order_id):
        return CobrancaProvedor(order_id, self.status, Dinheiro("50.00"))


class FakePagBankFactory:
    def __init__(self, adapter):
        self.adapter = adapter

    def construir(self, **_kwargs):
        return self.adapter


def test_p2_pagbank_liquidado_tarde_bloqueia_troca_e_avisa():
    """Revisão #287 P2: liquidação tardia PagBank chega à verificação."""
    engine, factory = _factory()
    _seed(engine)
    fake_asaas = FakeAsaasTroca()
    checkout = _checkout_pix(factory, fake_asaas, "p2-pagbank-tardia")
    # Reaponta a obrigação para PagBank (mesma forma do vínculo real:
    # provedor no pagamento + transação de iniciação com a ORDE).
    with Session(engine) as session:
        pagamento = session.scalar(
            select(PagamentoORM).where(
                PagamentoORM.id == checkout.pagamento_id
            )
        )
        pagamento.provedor = "pagbank"
        iniciacao = session.scalar(
            select(TransacaoPagamentoORM).where(
                TransacaoPagamentoORM.pagamento_id == checkout.pagamento_id,
                TransacaoPagamentoORM.tipo == "iniciacao",
            )
        )
        iniciacao.provedor = "pagbank"
        iniciacao.id_externo = "ORDE_TARDIA_1"
        session.commit()
    fake = FakePagBankTroca()
    factories = {"pagbank": FakePagBankFactory(fake)}
    troca = trocar_forma_pagamento(
        session_factory=factory,
        contexto=_contexto(),
        pedido_id=checkout.pedido_id,
        pagamento_id_atual=checkout.pagamento_id,
        metodo=MetodoPagamento.DINHEIRO,
        momento=MomentoPagamentoAtendimento.NA_ENTREGA,
        idempotency_key="troca-p2-pagbank",
        adapter_factories=factories,
    )
    assert troca.pagamento_id != checkout.pagamento_id
    # Cliente pagou a cobrança PagBank antiga depois da troca.
    fake.status = "pago"
    # Nova troca a partir da antiga: bloqueada, sem segunda obrigação.
    with pytest.raises(ErroCobrancaOnline, match="pagamento_ja_liquidado"):
        trocar_forma_pagamento(
            session_factory=factory,
            contexto=_contexto(),
            pedido_id=checkout.pedido_id,
            pagamento_id_atual=checkout.pagamento_id,
            metodo=MetodoPagamento.DINHEIRO,
            momento=MomentoPagamentoAtendimento.NA_ENTREGA,
            idempotency_key="troca-p2-pagbank-2",
            adapter_factories=factories,
        )
    assert len(_pagamentos(engine)) == 2
    # Verificação reporta liquidação tardia (aviso "não pague de novo"
    # da atendente), nunca "pendente".
    verificacao = verificar_cobranca_online(
        session_factory=factory,
        contexto=_contexto(),
        pagamento_id=checkout.pagamento_id,
        adapter_factories=factories,
    )
    assert verificacao.status_cobranca == "liquidacao_tardia"
    pagamentos = _pagamentos(engine)
    antigo = next(p for p in pagamentos if p.id == checkout.pagamento_id)
    assert antigo.status == "cancelado"  # nunca vira pago
