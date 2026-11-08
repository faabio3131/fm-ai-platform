from __future__ import annotations

import base64
from datetime import UTC, datetime
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from application.kds_runtime_core import ServicoKDSCanonico
from core.estoque.modelos_orm import ReservaEstoqueORM
from core.pagamentos.modelos_orm import PagamentoORM, VendaFinanceiraORM
from core.pedidos.modelos_orm import PedidoORM
from core.runtime.config import RuntimeEnvironment, RuntimeSettings
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import MATRIZ_PADRAO, Papel
from http_api.app import build_http_app
from infra.seguranca.adaptador_sqlalchemy import RepositorioIdentidadesSQLAlchemy
from migrations.runner import run_migrations

SENHA = "Senha-Segura-PDV-123"
TENANT = "tenant-pdv-http"
UNIDADE = "unidade-pdv-http"


def _infra(*, pagarme_factory=None):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    run_migrations(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO fm_unidade_loja_legacy_v1
                    (tenant_id, unidade_id, loja_id, ativo)
                VALUES
                    (:tenant, :unidade, 71, TRUE)
                """
            ),
            {"tenant": TENANT, "unidade": UNIDADE},
        )
        conn.execute(
            text(
                """
                INSERT INTO produtos
                    (id, loja_id, nome, categoria, preco_venda)
                VALUES
                    (1, '71', 'X-Bacon', 'Lanches', 30.00),
                    (2, '71', 'Produto sem preco', 'Lanches', NULL),
                    (3, '99', 'Outro escopo', 'Lanches', 99.00)
                """
            )
        )

    with factory() as session:
        RepositorioIdentidadesSQLAlchemy(session).criar_usuario(
            email="caixa-pdv@example.com",
            password=SENHA,
            tenant_id=TENANT,
            unidade_padrao_id=UNIDADE,
            papeis=(Papel.CAIXA,),
        )
        session.commit()

    settings = RuntimeSettings(
        environment=RuntimeEnvironment.TEST,
        database_url="sqlite://",
        tenant_id=TENANT,
        unidade_id=UNIDADE,
    )
    app = build_http_app(
        settings=settings,
        engine=engine,
        session_factory=factory,
        pagarme_factory=pagarme_factory,
    )
    return engine, factory, TestClient(app)


def _headers(
    key: str = "4cdf75a2-80e1-4db8-a02c-25fd996be7e9",
) -> dict[str, str]:
    auth = base64.b64encode(
        f"caixa-pdv@example.com:{SENHA}".encode()
    ).decode()
    return {
        "Authorization": f"Basic {auth}",
        "X-Tenant-ID": TENANT,
        "X-Unit-ID": UNIDADE,
        "Idempotency-Key": key,
        "X-Correlation-ID": "corr-pdv-http-contract",
    }


def _payload(quantidade: int = 1) -> dict[str, object]:
    return {
        "itens": [
            {
                "produto_id": "legacy:produto:1",
                "quantidade": quantidade,
                "observacoes": "sem cebola",
            }
        ],
        "metodo_pagamento": "dinheiro",
        "desconto": "0.00",
    }


def _count(session: Session, model) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def test_catalogo_pdv_lista_somente_produtos_ativos_do_escopo() -> None:
    _, _, client = _infra()

    response = client.get("/v1/pdv/produtos", headers=_headers())

    assert response.status_code == 200
    assert response.json() == {
        "produtos": [
            {
                "id": "legacy:produto:1",
                "nome": "X-Bacon",
                "categoria": "Lanches",
                "preco": "30.00",
                "disponivel": True,
            }
        ]
    }


def test_checkout_pdv_cria_pedido_e_pagamento() -> None:
    engine, _, client = _infra()

    response = client.post(
        "/v1/pdv/checkout",
        headers=_headers(),
        json=_payload(),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["idempotente"] is False
    assert body["comanda"]["status"] == "aguardando_confirmacao"
    assert body["comanda"]["total"] == "30.00"
    assert body["comanda"]["itens"][0]["produto_id"] == "legacy:produto:1"
    assert body["pagamento"]["metodo"] == "dinheiro"
    assert body["pagamento"]["valor_previsto"] == "30.00"

    with Session(engine) as session:
        assert _count(session, PedidoORM) == 1
        assert _count(session, PagamentoORM) == 1


def test_checkout_pdv_replay_exato_retorna_200_sem_duplicar() -> None:
    engine, _, client = _infra()
    headers = _headers("b3877434-abd6-4684-9cd5-baa900572231")

    primeiro = client.post(
        "/v1/pdv/checkout",
        headers=headers,
        json=_payload(),
    )
    replay = client.post(
        "/v1/pdv/checkout",
        headers=headers,
        json=_payload(),
    )

    assert primeiro.status_code == 201
    assert replay.status_code == 200
    assert replay.json()["idempotente"] is True
    assert (
        replay.json()["comanda"]["pedido_id"]
        == primeiro.json()["comanda"]["pedido_id"]
    )
    assert replay.json()["pagamento"]["id"] == primeiro.json()["pagamento"]["id"]

    with Session(engine) as session:
        assert _count(session, PedidoORM) == 1
        assert _count(session, PagamentoORM) == 1


def test_checkout_pdv_rejeita_payload_divergente_na_mesma_chave() -> None:
    _, _, client = _infra()
    headers = _headers("a1c0b7da-c510-4948-b181-1e3f62d34360")

    primeiro = client.post(
        "/v1/pdv/checkout",
        headers=headers,
        json=_payload(1),
    )
    conflito = client.post(
        "/v1/pdv/checkout",
        headers=headers,
        json=_payload(2),
    )

    assert primeiro.status_code == 201
    assert conflito.status_code == 409
    assert conflito.json() == {"erro": "conflito_transacional"}


def test_pdv_rejeita_tenant_ou_unidade_fora_do_contexto_autenticado() -> None:
    _, _, client = _infra()
    headers = _headers()
    headers["X-Unit-ID"] = "unidade-nao-autorizada"

    response = client.post(
        "/v1/pdv/checkout",
        headers=headers,
        json=_payload(),
    )

    assert response.status_code == 401
    assert response.json() == {"erro": "seguranca.credenciais_invalidas"}


def test_checkout_pdv_consulta_apenas_itens_pedidos_em_vez_do_cardapio_inteiro() -> None:
    engine, _, client = _infra()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO produtos (id, loja_id, nome, categoria, preco_venda) "
                "VALUES (:id, '71', :nome, 'Lanches', 30.00)"
            ),
            [{"id": n, "nome": f"Extra {n}"} for n in range(100, 700)],
        )

    sqls: list[str] = []

    def registrar(conn, cursor, statement, parameters, context, executemany):
        sqls.append(statement)

    event.listen(engine, "before_cursor_execute", registrar)
    try:
        response = client.post(
            "/v1/pdv/checkout", headers=_headers(), json=_payload()
        )
    finally:
        event.remove(engine, "before_cursor_execute", registrar)

    assert response.status_code == 201, response.text
    assert response.json()["comanda"]["total"] == "30.00"
    product_sql = [
        sql for sql in sqls
        if "FROM produtos" in sql and "SELECT" in sql
    ]
    assert len(product_sql) == 1
    assert "produtos.id IN" in product_sql[0]
    assert "produtos.loja_id" in product_sql[0]

    # Listagem completa continua exibindo todos os itens válidos do escopo.
    catalog = client.get("/v1/pdv/produtos", headers=_headers())
    assert catalog.status_code == 200
    assert len(catalog.json()["produtos"]) == 601


def test_checkout_pdv_outro_escopo_ou_id_nao_canonico_rejeitado() -> None:
    engine, _, client = _infra()
    payload = _payload()
    for produto_id in (
        "legacy:produto:3",  # produto pertence a outra loja
        "legacy:produto:01",  # antes também não correspondia ao ID canônico
        "legacy:produto:999999999999999999999999999999",
        "produto:1",
    ):
        payload["itens"][0]["produto_id"] = produto_id
        response = client.post(
            "/v1/pdv/checkout",
            headers=_headers("idempotente-invalido-" + produto_id),
            json=payload,
        )
        assert response.status_code == 400
        assert response.json() == {"erro": "produto_indisponivel_ou_fora_do_escopo"}
    with Session(engine) as session:
        assert _count(session, PedidoORM) == 0
        assert _count(session, PagamentoORM) == 0


def _ficha_de_teste(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO insumos
                (id, loja_id, nome, unidade_medida, saldo_atual, estoque_minimo,
                 custo_unitario, dias_alerta_vencimento)
            VALUES (11, '71', 'Insumo QA', 'un', 20, 10, 1, 15)
        """))
        conn.execute(text("""
            INSERT INTO fichas_tecnicas (id, produto_id, insumo_id, quantidade_utilizada)
            VALUES (31, 1, 11, 1)
        """))


def test_checkout_dinheiro_confirma_venda_e_reserva_sem_repetir_efeitos() -> None:
    engine, _, client = _infra()
    _ficha_de_teste(engine)
    payload = {**_payload(), "valor_recebido": "35.00"}
    primeiro = client.post("/v1/pdv/checkout", headers=_headers(), json=payload)
    assert primeiro.status_code == 201, primeiro.text
    assert primeiro.json()["pagamento"]["status"] == "pago"
    assert primeiro.json()["pagamento"]["valor_pago"] == "30.00"
    assert primeiro.json()["comanda"]["status"] == "confirmado"

    replay = client.post("/v1/pdv/checkout", headers=_headers(), json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotente"] is True
    assert replay.json()["pagamento"]["status"] == "pago"

    divergente = client.post(
        "/v1/pdv/checkout", headers=_headers(),
        json={**payload, "valor_recebido": "40.00"},
    )
    assert divergente.status_code == 409
    with Session(engine) as session:
        assert _count(session, PedidoORM) == 1
        assert _count(session, VendaFinanceiraORM) == 1
        assert _count(session, ReservaEstoqueORM) == 1
        assert session.scalar(text("SELECT saldo_atual FROM insumos WHERE id = 11")) == 20

        pedido = session.scalar(select(PedidoORM))
        assert pedido is not None
        papel = Papel.ADMINISTRADOR
        contexto = ContextoExecucao(
            tenant_id=TENANT, unidade_id=UNIDADE, usuario_id="qa-cozinha",
            papeis=frozenset({papel}), permissoes=MATRIZ_PADRAO[papel],
            correlation_id="qa-pdv-kds", solicitado_em=datetime.now(UTC),
            origem="teste", unidades_permitidas=frozenset({UNIDADE}),
        )
        kds = ServicoKDSCanonico(session)
        setor = kds.kds.criar_setor(
            contexto, codigo="qa", nome="Cozinha QA", ordem=1, sla_segundos=600
        )
        roteado = kds.rotear_item(
            contexto, pedido_id=pedido.id, pedido_item_id=pedido.itens[0].id,
            setor_id=setor.setor_id, quantidade=Decimal(1), idempotency_key="qa-rotear",
        )
        aceito = kds.transicionar(
            contexto, producao_id=roteado.item.producao_id, destino="aceita",
            versao_esperada=roteado.item.versao, idempotency_key="qa-aceitar",
            precondicoes={"setor_correto": True},
        )
        for _ in range(2):
            kds.transicionar(
                contexto, producao_id=roteado.item.producao_id, destino="em_preparo",
                versao_esperada=aceito.item.versao, idempotency_key="qa-iniciar",
                precondicoes={"estoque_resolvido": True, "estacao_apta": True},
            )
        session.commit()
        assert session.scalar(text("SELECT saldo_atual FROM insumos WHERE id = 11")) == 19


def test_checkout_dinheiro_insuficiente_nao_grava_pedido() -> None:
    engine, _, client = _infra()
    response = client.post(
        "/v1/pdv/checkout", headers=_headers(),
        json={**_payload(), "valor_recebido": "29.99"},
    )
    assert response.status_code == 400
    assert response.json()["erro"] == "valor_recebido_insuficiente"
    with Session(engine) as session:
        assert _count(session, PedidoORM) == 0
        assert _count(session, PagamentoORM) == 0


def test_pdv_pix_pagbank_gera_cobranca_real_no_adapter_e_consulta_status(monkeypatch) -> None:
    import application.pdv_pix_pagbank as modulo_pix
    from core.dominio.dinheiro import Dinheiro
    from core.pagamentos.adapters import CobrancaProvedor
    from core.pagamentos.modelos_orm import TransacaoPagamentoORM

    chamadas = []

    class AdapterFake:
        def criar_pix(self, *, pagamento_id, valor, idempotency_key, cliente):
            chamadas.append(("criar", pagamento_id, idempotency_key))
            assert cliente.para_payload()["tax_id"] == "12345678909"
            return CobrancaProvedor(
                "ORDE_PDV_PIX_1", "pendente", valor,
                (("pix_copia_cola", "PIX-COPIA-COLA-TESTE"),),
            )

        def consultar_transacao(self, order_id):
            chamadas.append(("consultar", order_id))
            return CobrancaProvedor(
                order_id, "pendente", Dinheiro("30.00"),
                (("pix_copia_cola", "PIX-COPIA-COLA-TESTE"),),
            )

    adapter = AdapterFake()

    class FactoryFake:
        def __init__(self, **kwargs):
            del kwargs

        def construir(self, *, session, tenant_id, unidade_id):
            assert session is not None
            assert tenant_id == TENANT and unidade_id == UNIDADE
            return adapter

    monkeypatch.setattr(modulo_pix, "PagBankAdapterFactory", FactoryFake)
    _, factory, client = _infra()
    checkout = client.post(
        "/v1/pdv/checkout",
        headers=_headers(key="e138dc5e-8ce0-42cf-bad1-ef459830be54"),
        json={**_payload(), "metodo_pagamento": "pix"},
    )
    assert checkout.status_code == 201
    assert checkout.json()["pagamento"]["status"] == "pendente"
    pagamento_id = checkout.json()["pagamento"]["id"]
    destino = f"/v1/pdv/pagamentos/{pagamento_id}/iniciar-pix-pagbank"
    pagador = {
        "nome": "Cliente Teste",
        "email": "cliente@example.com",
        "documento": "12345678909",
    }
    primeira = client.post(destino, headers=_headers(), json=pagador)
    assert primeira.status_code == 201, primeira.text
    assert primeira.json()["pix_copia_cola"] == "PIX-COPIA-COLA-TESTE"
    assert primeira.json()["order_id"] == "ORDE_PDV_PIX_1"
    assert primeira.json()["status_pagamento"] == "pendente"
    assert primeira.json()["idempotente"] is False

    repetida = client.post(destino, headers=_headers(), json=pagador)
    assert repetida.status_code == 200, repetida.text
    assert repetida.json()["idempotente"] is True
    assert len([evento for evento in chamadas if evento[0] == "criar"]) == 1

    consulta = client.post(
        f"/v1/pdv/pagamentos/{pagamento_id}/verificar-pix-pagbank",
        headers=_headers(),
    )
    assert consulta.status_code == 200, consulta.text
    assert consulta.json()["status_pagamento"] == "pendente"
    with factory() as session:
        assert session.scalar(
            select(func.count()).select_from(TransacaoPagamentoORM)
            .where(TransacaoPagamentoORM.pagamento_id == pagamento_id)
            .where(TransacaoPagamentoORM.id_externo == "ORDE_PDV_PIX_1")
        ) == 1




def test_pix_pagbank_pago_reconcilia_e_finaliza_venda_sem_confirmacao_manual(
    monkeypatch,
) -> None:
    import application.pdv_pix_pagbank as modulo_pix
    from core.dominio.dinheiro import Dinheiro
    from core.pagamentos.adapters import CobrancaProvedor

    class AdapterPago:
        def criar_pix(self, *, pagamento_id, valor, idempotency_key, cliente):
            return CobrancaProvedor("ORDE_PDV_PIX_PAID", "pendente", valor)

        def consultar_transacao(self, order_id):
            return CobrancaProvedor(order_id, "pago", Dinheiro("30.00"))

    class FactoryPago:
        def __init__(self, **kwargs):
            del kwargs

        def construir(self, *, session, tenant_id, unidade_id):
            assert tenant_id == TENANT
            assert unidade_id == UNIDADE
            return AdapterPago()

    monkeypatch.setattr(modulo_pix, "PagBankAdapterFactory", FactoryPago)
    _, factory, client = _infra()
    checkout = client.post(
        "/v1/pdv/checkout",
        headers=_headers(key="9a9f4111-a76f-4780-b152-3e7157d888c8"),
        json={**_payload(), "metodo_pagamento": "pix"},
    )
    assert checkout.status_code == 201, checkout.text
    pagamento_id = checkout.json()["pagamento"]["id"]
    with factory() as session:
        p = session.get(PagamentoORM, (pagamento_id, TENANT, UNIDADE))
        assert p is not None
        assert p.provedor == "pagbank"
        assert p.status == "pendente"
    criado = client.post(
        f"/v1/pdv/pagamentos/{pagamento_id}/iniciar-pix-pagbank",
        headers=_headers(),
        json={
            "nome": "Cliente Teste",
            "email": "cliente@example.com",
            "documento": "12345678909",
        },
    )
    assert criado.status_code == 201, criado.text
    conferido = client.post(
        f"/v1/pdv/pagamentos/{pagamento_id}/verificar-pix-pagbank",
        headers=_headers(),
    )
    assert conferido.status_code == 200, conferido.text
    assert conferido.json()["status_pagamento"] == "pago"
    with factory() as session:
        p = session.get(PagamentoORM, (pagamento_id, TENANT, UNIDADE))
        assert p is not None
        assert p.status == "pago"
        assert p.valor_pago == Decimal("30.00")
        assert session.scalar(
            select(func.count()).select_from(VendaFinanceiraORM)
            .where(VendaFinanceiraORM.pagamento_id == pagamento_id)
        ) == 1
    repetido = client.post(
        f"/v1/pdv/pagamentos/{pagamento_id}/verificar-pix-pagbank",
        headers=_headers(),
    )
    assert repetido.status_code == 200, repetido.text
    with factory() as session:
        assert session.scalar(
            select(func.count()).select_from(VendaFinanceiraORM)
            .where(VendaFinanceiraORM.pagamento_id == pagamento_id)
        ) == 1

def test_pdv_pix_nao_gera_cobranca_para_outro_metodo_ou_pagamento_ausente(
    monkeypatch,
) -> None:
    import application.pdv_pix_pagbank as modulo_pix

    class FactoryFake:
        def __init__(self, **kwargs):
            raise AssertionError("não deve construir adapter")

    monkeypatch.setattr(modulo_pix, "PagBankAdapterFactory", FactoryFake)
    _, _, client = _infra()
    destino = "/v1/pdv/pagamentos/pagamento-de-outro-restaurante/iniciar-pix-pagbank"
    pagador = {
        "nome": "Cliente Teste",
        "email": "cliente@example.com",
        "documento": "12345678909",
    }
    response = client.post(destino, headers=_headers(), json=pagador)
    assert response.status_code == 404
    assert response.json()["erro"] == "pagamento_nao_encontrado"


def test_pdv_pix_pagbank_falha_fechado_sem_credencial(monkeypatch) -> None:
    import application.pdv_pix_pagbank as modulo_pix
    from infra.pagamentos.pagbank_runtime import CredencialPagBankNaoConfigurada

    class FactorySemCredencial:
        def __init__(self, **kwargs):
            del kwargs

        def construir(self, **kwargs):
            del kwargs
            raise CredencialPagBankNaoConfigurada("sem credencial")

    monkeypatch.setattr(modulo_pix, "PagBankAdapterFactory", FactorySemCredencial)
    _, _, client = _infra()
    checkout = client.post(
        "/v1/pdv/checkout",
        headers=_headers(key="9b46eb65-e220-4e0d-8a0f-2fc2c6ac6dc0"),
        json={**_payload(), "metodo_pagamento": "pix"},
    )
    assert checkout.status_code == 201
    pagamento_id = checkout.json()["pagamento"]["id"]
    response = client.post(
        f"/v1/pdv/pagamentos/{pagamento_id}/iniciar-pix-pagbank",
        headers=_headers(),
        json={
            "nome": "Cliente Teste",
            "email": "cliente@example.com",
            "documento": "12345678909",
        },
    )
    assert response.status_code == 503
    assert response.json()["erro"] == "pagbank_nao_configurado"

def test_cartao_presencial_so_liquida_com_aprovacao_nsu_e_atualiza_ledger() -> None:
    _, factory, client = _infra()
    pedido = client.post(
        "/v1/pdv/checkout",
        headers=_headers(key="7caecf55-8937-4944-bbd5-3d826506d0d6"),
        json={**_payload(), "metodo_pagamento": "cartao_credito"},
    )
    assert pedido.status_code == 201
    pagamento = pedido.json()["pagamento"]
    assert pagamento["status"] == "pendente"
    alvo = (
        f"/v1/pdv/pagamentos/{pagamento['id']}/"
        "confirmar-cartao-terminal"
    )
    sem_aprovacao = client.post(
        alvo,
        headers=_headers(),
        json={"referencia_terminal": "NSU-12345678", "autorizado_no_terminal": False},
    )
    assert sem_aprovacao.status_code == 409
    confirmado = client.post(
        alvo,
        headers=_headers(),
        json={"referencia_terminal": "NSU-12345678", "autorizado_no_terminal": True},
    )
    assert confirmado.status_code == 200, confirmado.text
    assert confirmado.json()["status"] == "pago"
    assert confirmado.json()["idempotente"] is False
    repetido = client.post(
        alvo,
        headers=_headers(),
        json={"referencia_terminal": "NSU-12345678", "autorizado_no_terminal": True},
    )
    assert repetido.status_code == 200
    assert repetido.json()["idempotente"] is True
    divergente = client.post(
        alvo,
        headers=_headers(),
        json={"referencia_terminal": "NSU-87654321", "autorizado_no_terminal": True},
    )
    assert divergente.status_code == 409
    with factory() as session:
        resultado = session.get(PagamentoORM, (pagamento["id"], TENANT, UNIDADE))
        assert resultado is not None
        assert resultado.status == "pago"
        assert resultado.valor_pago == Decimal("30.00")


def test_cartao_presencial_nao_liquida_pix_e_nao_cruza_tenants() -> None:
    _, _, client = _infra()
    pedido = client.post(
        "/v1/pdv/checkout",
        headers=_headers(key="0586f7ca-d312-45f9-b7dc-7c918a6dd757"),
        json={**_payload(), "metodo_pagamento": "pix"},
    )
    pagamento = pedido.json()["pagamento"]
    alvo = f"/v1/pdv/pagamentos/{pagamento['id']}/confirmar-cartao-terminal"
    resposta = client.post(
        alvo,
        headers=_headers(),
        json={"referencia_terminal": "NSU-12345678", "autorizado_no_terminal": True},
    )
    assert resposta.status_code == 409
    fora = client.post(
        "/v1/pdv/pagamentos/pay-outro-tenant/confirmar-cartao-terminal",
        headers=_headers(),
        json={"referencia_terminal": "NSU-12345678", "autorizado_no_terminal": True},
    )
    assert fora.status_code == 404



def test_checkout_cartao_pagbank_pago_por_consulta_cria_venda_uma_vez(
    monkeypatch,
) -> None:
    import application.pdv_cartao_pagbank_checkout as modulo_checkout
    from core.pagamentos.pagbank import CheckoutCartaoPagBank

    consultas = []

    class AdapterFake:
        def criar_checkout_cartao(
            self, *, pagamento_id, valor, metodo, idempotency_key
        ):
            assert metodo == "cartao_credito"
            assert valor.valor == Decimal("30.00")
            return CheckoutCartaoPagBank(
                "CHEC_TESTE_PDV_CARTAO",
                "https://pagamento.pagbank.com.br/pagamento?code=teste",
                "pendente",
            )

        def consultar_checkout_cartao(
            self, *, checkout_id, pagamento_id, valor, metodo
        ):
            assert checkout_id == "CHEC_TESTE_PDV_CARTAO"
            assert metodo == "cartao_credito"
            consultas.append(checkout_id)
            return CheckoutCartaoPagBank(
                checkout_id,
                "https://pagamento.pagbank.com.br/pagamento?code=teste",
                "pago",
            )

    class FactoryFake:
        def __init__(self, **kwargs):
            del kwargs

        def construir(self, *, session, tenant_id, unidade_id):
            assert tenant_id == TENANT and unidade_id == UNIDADE
            return AdapterFake()

    monkeypatch.setattr(modulo_checkout, "PagBankAdapterFactory", FactoryFake)
    _, factory, client = _infra()
    pedido = client.post(
        "/v1/pdv/checkout",
        headers=_headers(key="f7f7d2bd-8fe9-4da5-a5c0-8bf9bf0d70e3"),
        json={**_payload(), "metodo_pagamento": "cartao_credito"},
    )
    assert pedido.status_code == 201, pedido.text
    pid = pedido.json()["pagamento"]["id"]
    path = f"/v1/pdv/pagamentos/{pid}/criar-checkout-cartao-pagbank"
    primeiro = client.post(path, headers=_headers())
    assert primeiro.status_code == 201, primeiro.text
    assert primeiro.json()["checkout_id"] == "CHEC_TESTE_PDV_CARTAO"
    assert primeiro.json()["status_pagamento"] == "pendente"
    segundo = client.post(path, headers=_headers())
    assert segundo.status_code == 200, segundo.text
    assert segundo.json()["idempotente"] is True

    # Não é permitido emitir recibo de maquininha se já existe cobrança online.
    nsu = client.post(
        f"/v1/pdv/pagamentos/{pid}/confirmar-cartao-terminal",
        headers=_headers(),
        json={"referencia_terminal": "NSU-12345678", "autorizado_no_terminal": True},
    )
    assert nsu.status_code == 409

    consulta = client.post(
        f"/v1/pdv/pagamentos/{pid}/verificar-checkout-cartao-pagbank",
        headers=_headers(),
    )
    assert consulta.status_code == 200, consulta.text
    assert consulta.json()["status_pagamento"] == "pago"
    with factory() as session:
        p = session.get(PagamentoORM, (pid, TENANT, UNIDADE))
        assert p is not None and p.status == "pago"
        assert session.scalar(
            select(func.count()).select_from(VendaFinanceiraORM)
            .where(VendaFinanceiraORM.pagamento_id == pid)
        ) == 1
    replay = client.post(
        f"/v1/pdv/pagamentos/{pid}/verificar-checkout-cartao-pagbank",
        headers=_headers(),
    )
    assert replay.status_code == 200, replay.text
    with factory() as session:
        assert session.scalar(
            select(func.count()).select_from(VendaFinanceiraORM)
            .where(VendaFinanceiraORM.pagamento_id == pid)
        ) == 1


def test_checkout_cartao_pagbank_bloqueia_outro_metodo_e_outra_unidade(
    monkeypatch,
) -> None:
    import application.pdv_cartao_pagbank_checkout as modulo_checkout

    class FactoryFake:
        def __init__(self, **kwargs):
            raise AssertionError("não pode construir adapter sem pagamento cartão")

    monkeypatch.setattr(modulo_checkout, "PagBankAdapterFactory", FactoryFake)
    _, _, client = _infra()
    outro = client.post(
        "/v1/pdv/pagamentos/pagamento-sem-escopo/criar-checkout-cartao-pagbank",
        headers=_headers(),
    )
    assert outro.status_code == 404
    pix = client.post(
        "/v1/pdv/checkout",
        headers=_headers(key="245f065c-561f-48f3-a5cc-f9f9911426d0"),
        json={**_payload(), "metodo_pagamento": "pix"},
    )
    assert pix.status_code == 201
    pid = pix.json()["pagamento"]["id"]
    resposta = client.post(
        f"/v1/pdv/pagamentos/{pid}/criar-checkout-cartao-pagbank",
        headers=_headers(),
    )
    assert resposta.status_code == 409
