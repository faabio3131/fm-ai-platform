"""Entrada de estoque por XML de NF-e: prévia, lançamento, idempotência e escopo."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from infra.estoque_nfe_entradas import ENTRADAS_NFE_ESTOQUE
from infra.fiscal.perfis_sqlalchemy import FiscalIssuerProfileStoreSQLAlchemy
from kordena_fiscal.domain import (
    BrazilianJurisdiction,
    CnaeCode,
    Cnpj,
    ElectronicInvoiceModel,
    ExecutionScope,
    FiscalAddress,
    FiscalEnvironment,
    FiscalProfile,
    StateRegistration,
    TaxRegimeCode,
)
from kordena_fiscal.xml import AccessKeyInput, build_access_key
from tests.api.test_estoque_http_contract import (
    TENANT,
    UNIDADE_A,
    _infra,
    _login,
    _step_up,
)

NOW = datetime.now(timezone.utc)
LOJA_CNPJ = Cnpj("11222333000181")
FORNECEDOR_CNPJ = Cnpj("11444777000161")


def _perfil_fiscal(engine) -> None:
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    scope = ExecutionScope(
        tenant_id=TENANT,
        unit_id=UNIDADE_A,
        environment=FiscalEnvironment.PRODUCTION,
        correlation_id="corr-nfe",
    )
    FiscalIssuerProfileStoreSQLAlchemy(factory).save(
        FiscalProfile(
            profile_id="issuer-nfe-1",
            scope=scope,
            cnpj=LOJA_CNPJ,
            legal_name="Loja Teste Ltda",
            tax_regime=TaxRegimeCode.SIMPLES_NACIONAL,
            state_registration=StateRegistration(state_code="SP", number="110042490114"),
            primary_cnae=CnaeCode("5611201"),
            address=FiscalAddress(
                street="Rua Teste",
                number="100",
                district="Centro",
                municipality_name="Sao Paulo",
                jurisdiction=BrazilianJurisdiction("SP", "3550308"),
                postal_code="01001000",
            ),
            effective_from=NOW - timedelta(days=10),
            version=1,
            trade_name="Loja Teste",
        ),
        certificate_reference="vault://fiscal/cert-nfe",
        provider_config_id="integration:fiscal:nfe",
    )


def _xml(numero: int = 1, *, destinatario: Cnpj = LOJA_CNPJ) -> bytes:
    chave = build_access_key(
        AccessKeyInput(
            state_ibge_code="35",
            issued_at=NOW,
            issuer_cnpj=FORNECEDOR_CNPJ,
            model=ElectronicInvoiceModel.NFE,
            series=1,
            invoice_number=numero,
            emission_type=1,
            numeric_code=numero,
        )
    ).value
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"><NFe>
<infNFe Id="NFe{chave}" versao="4.00">
<ide><dhEmi>2026-11-28T10:00:00-03:00</dhEmi></ide>
<emit><CNPJ>{FORNECEDOR_CNPJ.value}</CNPJ><xNome>Distribuidora Serra</xNome></emit>
<dest><CNPJ>{destinatario.value}</CNPJ><xNome>Loja Teste</xNome></dest>
<det nItem="1"><prod><cProd>C-10</cProd><xProd>CARNE MOIDA BOVINA</xProd><NCM>02013000</NCM><uCom>KG</uCom><qCom>5.0000</qCom><vUnCom>34.0000</vUnCom><vProd>170.00</vProd></prod></det>
<det nItem="2"><prod><cProd>P-20</cProd><xProd>PAO BRIOCHE</xProd><NCM>19059090</NCM><uCom>CX</uCom><qCom>2.0000</qCom><vUnCom>12.0000</vUnCom><vProd>24.00</vProd></prod></det>
<det nItem="3"><prod><cProd>Q-30</cProd><xProd>QUEIJO PRATO</xProd><NCM>04069020</NCM><uCom>KG</uCom><qCom>1.0000</qCom><vUnCom>40.0000</vUnCom><vProd>40.00</vProd></prod></det>
</infNFe></NFe></nfeProc>""".encode()


def _ficha(engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO produtos (id, loja_id, nome, categoria, preco_venda, ativo) "
                "VALUES (501, 71, 'Hambúrguer da casa', 'Lanches', 32.0, TRUE)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO fichas_tecnicas (id, produto_id, insumo_id, quantidade_utilizada) "
                "VALUES (901, 501, 11, 0.2), (902, 501, 12, 1)"
            )
        )


def _saldos(engine) -> dict[int, tuple[float, float]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT id, saldo_atual, custo_unitario FROM insumos ORDER BY id")
        ).all()
    return {int(row[0]): (float(row[1]), float(row[2])) for row in rows}


def _post_xml(client, conteudo: bytes):
    return client.post(
        "/v1/estoque/nfe/previa",
        content=conteudo,
        headers={"content-type": "application/xml"},
    )


def test_previa_sugere_insumos_e_mostra_impacto_sem_gravar(monkeypatch) -> None:
    engine, client = _infra(monkeypatch)
    _perfil_fiscal(engine)
    _ficha(engine)
    _login(client)
    antes = _saldos(engine)

    resposta = _post_xml(client, _xml())

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["fornecedor_nome"] == "Distribuidora Serra"
    assert corpo["ja_lancada"] is False
    sugestoes = {item["linha"]: item["insumo_sugerido"] for item in corpo["itens"]}
    assert sugestoes[1]["id"] == "11"  # Carne
    assert sugestoes[2]["id"] == "12"  # Pão (sem acento na nota)
    # Queijo de outra unidade nunca é sugerido.
    assert sugestoes[3] is None
    impacto = corpo["impacto_fichas"]
    assert impacto == [
        {
            "produto_id": "501",
            "produto_nome": "Hambúrguer da casa",
            "preco": 32.0,
            # 0,2 kg × 30 + 1 × 1,50 = 7,50 → 0,2 × 34 + 1 × 12 = 18,80
            "cmv_atual": 7.5,
            "cmv_novo": 18.8,
        }
    ]
    assert _saldos(engine) == antes


def test_lancamento_soma_saldo_atualiza_custo_e_e_idempotente(monkeypatch) -> None:
    engine, client = _infra(monkeypatch)
    _perfil_fiscal(engine)
    _login(client)
    xml = _xml(7).decode()
    payload = {
        "xml": xml,
        # Caixa de pão convertida pelo operador: 2 cx = 24 unidades.
        "linhas": [
            {"linha": 1, "insumo_id": 11, "quantidade": 5},
            {"linha": 2, "insumo_id": 12, "quantidade": 24},
        ],
    }

    sem_step_up = client.post("/v1/estoque/nfe/entrada", json=payload)
    assert sem_step_up.status_code == 403

    _step_up(client)
    resposta = client.post("/v1/estoque/nfe/entrada", json=payload)
    assert resposta.status_code == 200, resposta.text
    saldos = _saldos(engine)
    assert saldos[11] == (15.0, 34.0)
    assert saldos[12] == (29.0, 1.0)
    assert saldos[21] == (5.0, 40.0)  # outra unidade intocada

    repetida = client.post("/v1/estoque/nfe/entrada", json=payload)
    assert repetida.status_code == 409
    assert repetida.json() == {"erro": "estoque.nfe_ja_lancada"}
    assert _saldos(engine) == saldos
    assert _post_xml(client, xml.encode()).json()["ja_lancada"] is True

    with engine.connect() as connection:
        registros = connection.execute(select(ENTRADAS_NFE_ESTOQUE)).all()
    assert len(registros) == 1
    assert registros[0]._mapping["unidade_id"] == UNIDADE_A


def test_nfe_de_outro_destinatario_insumo_de_outra_unidade_e_sem_cnpj_falham_fechado(
    monkeypatch,
) -> None:
    engine, client = _infra(monkeypatch)
    _login(client)

    sem_perfil = _post_xml(client, _xml())
    assert sem_perfil.status_code == 409
    assert sem_perfil.json() == {"erro": "estoque.nfe_cnpj_unidade_nao_configurado"}

    _perfil_fiscal(engine)
    outro = _post_xml(client, _xml(destinatario=FORNECEDOR_CNPJ))
    assert outro.status_code == 422
    assert outro.json() == {"erro": "estoque.nfe_de_outro_destinatario"}

    invalido = _post_xml(client, b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY a 'b'>]><x>&a;</x>")
    assert invalido.status_code == 422
    assert invalido.json() == {"erro": "estoque.nfe_invalida"}

    _step_up(client)
    antes = _saldos(engine)
    cruzado = client.post(
        "/v1/estoque/nfe/entrada",
        json={"xml": _xml(9).decode(), "linhas": [{"linha": 3, "insumo_id": 21, "quantidade": 1}]},
    )
    assert cruzado.status_code == 404
    assert _saldos(engine) == antes
    with engine.connect() as connection:
        assert connection.execute(select(ENTRADAS_NFE_ESTOQUE)).all() == []
