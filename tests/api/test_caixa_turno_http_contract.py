"""Caixa do turno: abertura, sangria/suprimento, dinheiro do ledger e fechamento."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.orm import sessionmaker

from core.pagamentos.modelos_orm import (
    ObrigacaoPagamentoORM,
    PagamentoORM,
    TransacaoPagamentoORM,
)
from tests.api.test_estoque_http_contract import (
    COZINHA_EMAIL,
    TENANT,
    UNIDADE_A,
    UNIDADE_B,
    _infra,
    _login,
)


def _transacao(engine, ident: str, *, metodo: str, tipo: str, valor: str, unidade: str = UNIDADE_A,
               quando: datetime | None = None) -> None:
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    momento = quando or datetime.now(timezone.utc)
    with factory() as session:
        if session.get(ObrigacaoPagamentoORM, (f"pay-{ident}", TENANT, unidade)) is None:
            session.add(ObrigacaoPagamentoORM(
                id=f"pay-{ident}", tenant_id=TENANT, unidade_id=unidade, pedido_id=f"ped-{ident}",
                comanda_id=None, valor_previsto=Decimal(valor), moeda="BRL", criado_em=momento, versao=1,
                correlation_id=f"c-{ident}", idempotency_key=f"ob-{ident}", request_hash="h"))
            session.add(PagamentoORM(
                id=f"pay-{ident}", tenant_id=TENANT, unidade_id=unidade, pedido_id=f"ped-{ident}",
                comanda_id=None, status="pago", metodo=metodo, valor_previsto=Decimal(valor),
                valor_pago=Decimal(valor), valor_estornado=Decimal(0), saldo=Decimal(0), moeda="BRL",
                recebimento_posterior=False, provedor=None, criado_em=momento, atualizado_em=momento,
                versao=1, correlation_id=f"c-{ident}", idempotency_key=f"pg-{ident}", request_hash="h"))
            session.flush()
        session.add(TransacaoPagamentoORM(
            transacao_id=f"tx-{ident}-{tipo}", tenant_id=TENANT, unidade_id=unidade,
            pagamento_id=f"pay-{ident}", tipo=tipo, status="confirmada", valor=Decimal(valor),
            metodo=metodo, provedor=None, id_externo=None, idempotency_key=f"tx-{ident}-{tipo}",
            request_hash="h", occurred_at=momento, processada_em=momento, correlation_id=f"c-{ident}",
            causation_id=None, payload_resumo={}, erro_normalizado=None))
        session.commit()


def _post(client, path: str, body: dict, key: str | None = None):
    headers = {"Idempotency-Key": key} if key else {}
    return client.post(path, json=body, headers=headers)


def test_turno_completo_com_ledger_sangria_suprimento_e_fechamento(monkeypatch) -> None:
    engine, client = _infra(monkeypatch)
    _login(client)

    vazio = client.get("/v1/caixa/turno")
    assert vazio.status_code == 200
    assert vazio.json() == {"turno_aberto": None, "ultimo_fechado": None}

    # Venda em dinheiro antes da abertura não entra no turno.
    _transacao(engine, "antes", metodo="dinheiro", tipo="confirmacao", valor="999.00",
               quando=datetime.now(timezone.utc) - timedelta(hours=3))

    sem_chave = _post(client, "/v1/caixa/turno/abrir", {"fundo_troco": "200"})
    assert sem_chave.status_code == 400
    aberto = _post(client, "/v1/caixa/turno/abrir", {"fundo_troco": "200"}, "abre-1")
    assert aberto.status_code == 200, aberto.text
    assert aberto.json()["esperado"] == "200.00"
    replay = _post(client, "/v1/caixa/turno/abrir", {"fundo_troco": "200"}, "abre-1")
    assert replay.status_code == 200 and replay.json()["turno_id"] == aberto.json()["turno_id"]
    segundo = _post(client, "/v1/caixa/turno/abrir", {"fundo_troco": "50"}, "abre-2")
    assert segundo.status_code == 409 and segundo.json() == {"erro": "caixa.turno_ja_aberto"}

    _transacao(engine, "a", metodo="dinheiro", tipo="confirmacao", valor="94.00")
    _transacao(engine, "b", metodo="dinheiro", tipo="confirmacao", valor="31.00")
    _transacao(engine, "b", metodo="dinheiro", tipo="estorno", valor="11.00")
    _transacao(engine, "c", metodo="pix", tipo="confirmacao", valor="500.00")
    _transacao(engine, "d", metodo="dinheiro", tipo="confirmacao", valor="700.00", unidade=UNIDADE_B)

    situacao = client.get("/v1/caixa/turno").json()["turno_aberto"]
    assert situacao["dinheiro_vendas"] == "114.00"
    assert situacao["esperado"] == "314.00"

    sup = _post(client, "/v1/caixa/turno/movimentos", {"tipo": "suprimento", "valor": "50"}, "mov-1")
    assert sup.status_code == 200 and sup.json()["esperado"] == "364.00"
    assert sup.json()["versao"] == situacao["versao"] + 1
    conferida_antes_do_suprimento = _post(
        client, "/v1/caixa/turno/fechar",
        {"valor_contado": "314", "versao_esperada": situacao["versao"]},
    )
    assert conferida_antes_do_suprimento.status_code == 409
    assert conferida_antes_do_suprimento.json() == {"erro": "caixa.versao_divergente"}
    muito = _post(client, "/v1/caixa/turno/movimentos", {"tipo": "sangria", "valor": "1000"}, "mov-2")
    assert muito.status_code == 422 and muito.json() == {"erro": "caixa.sangria_maior_que_saldo"}
    sang = _post(client, "/v1/caixa/turno/movimentos",
                 {"tipo": "sangria", "valor": "150", "motivo": "Cofre"}, "mov-3")
    assert sang.status_code == 200
    assert sang.json()["esperado"] == "214.00"
    assert sang.json()["versao"] == sup.json()["versao"] + 1
    conferida_antes_da_sangria = _post(
        client, "/v1/caixa/turno/fechar",
        {"valor_contado": "364", "versao_esperada": sup.json()["versao"]},
    )
    assert conferida_antes_da_sangria.status_code == 409
    assert conferida_antes_da_sangria.json() == {"erro": "caixa.versao_divergente"}
    assert [m["tipo"] for m in sang.json()["movimentos"]] == ["suprimento", "sangria"]
    repetida = _post(client, "/v1/caixa/turno/movimentos",
                     {"tipo": "sangria", "valor": "150", "motivo": "Cofre"}, "mov-3")
    assert repetida.status_code == 200
    assert repetida.json()["sangrias"] == "150.00"
    assert repetida.json()["versao"] == sang.json()["versao"]
    assert repetida.json()["movimentos"] == sang.json()["movimentos"]

    versao = sang.json()["versao"]
    fechado = _post(client, "/v1/caixa/turno/fechar",
                    {"valor_contado": "210", "versao_esperada": versao, "observacao": "faltou troco"})
    assert fechado.status_code == 200, fechado.text
    corpo = fechado.json()
    assert corpo["status"] == "fechado"
    assert corpo["versao"] == versao + 1
    assert corpo["esperado"] == "214.00" and corpo["contado"] == "210.00"
    assert corpo["diferenca"] == "-4.00"

    # Venda depois do fechamento não muda o turno fechado.
    _transacao(engine, "e", metodo="dinheiro", tipo="confirmacao", valor="80.00")
    final = client.get("/v1/caixa/turno").json()
    assert final["turno_aberto"] is None
    assert final["ultimo_fechado"]["esperado"] == "214.00"
    assert final["ultimo_fechado"]["dinheiro_vendas"] == "114.00"

    de_novo = _post(client, "/v1/caixa/turno/fechar", {"valor_contado": "1", "versao_esperada": 2})
    assert de_novo.status_code == 409 and de_novo.json() == {"erro": "caixa.turno_nao_aberto"}


def test_caixa_exige_sessao_e_permissao(monkeypatch) -> None:
    _, client = _infra(monkeypatch)
    assert client.get("/v1/caixa/turno").status_code == 401
    _login(client, COZINHA_EMAIL)
    assert client.get("/v1/caixa/turno").status_code == 403
    negado = _post(client, "/v1/caixa/turno/abrir", {"fundo_troco": "10"}, "x")
    assert negado.status_code == 403


def test_valores_invalidos_falham_fechado(monkeypatch) -> None:
    _, client = _infra(monkeypatch)
    _login(client)
    for valor in ("-1", "abc", "99999999"):
        resposta = _post(client, "/v1/caixa/turno/abrir", {"fundo_troco": valor}, f"k-{valor}")
        assert resposta.status_code == 422, valor
    assert client.get("/v1/caixa/turno").json()["turno_aberto"] is None
