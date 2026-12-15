"""Aceite jurídico no primeiro acesso: prova gravada por versão exata."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from application.legal_acceptance import (
    AplicacaoAceiteJuridicoV1,
    sujeito_do_aceite,
)
from core.comercial.erros import DadoComercialInvalido
from core.comercial.legal import active_legal_acceptance_claims
from core.seguranca.autenticacao import IdentidadeUsuario
from core.seguranca.permissoes import Papel
from infra.comercial.aceite_juridico_tabelas import ACEITES_JURIDICOS
from infra.comercial.modelos_orm import CommercialAuditORM
from migrations.runner import run_migrations

DEPOIS_V1_1 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
ANTES_V1_1 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    run_migrations(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _identidade(*, papel: Papel = Papel.ADMINISTRADOR) -> IdentidadeUsuario:
    return IdentidadeUsuario(
        usuario_id="dono-1",
        email="dono@example.com",
        senha_hash="hash-nao-usado",
        tenant_id="tenant-aceite",
        unidade_id="unit-aceite",
        papeis=frozenset({papel}),
        unidades_permitidas=frozenset({"unit-aceite"}),
        identity_user_id="identity-dono-1",
    )


def _app(factory, at: datetime = DEPOIS_V1_1) -> AplicacaoAceiteJuridicoV1:
    return AplicacaoAceiteJuridicoV1(factory, clock=lambda: at)


def test_dono_sem_aceite_fica_bloqueado_com_os_cinco_documentos() -> None:
    situacao = _app(_factory()).situacao(_identidade())

    assert situacao.required is True
    assert situacao.blocked is True
    assert {doc.document_type.value for doc in situacao.pending} == {
        "terms",
        "privacy",
        "dpa",
        "refund",
        "cookies",
    }


def test_quem_nao_administra_a_conta_nao_e_bloqueado() -> None:
    situacao = _app(_factory()).situacao(_identidade(papel=Papel.GERENTE))

    assert situacao.required is False
    assert situacao.blocked is False


def test_aceite_grava_versao_hash_ip_navegador_e_auditoria() -> None:
    factory = _factory()
    app = _app(factory)

    situacao = app.aceitar(
        _identidade(),
        claims=active_legal_acceptance_claims(at=DEPOIS_V1_1),
        ip_address="203.0.113.7",
        user_agent="Mozilla/5.0 teste",
        correlation_id="corr-aceite-1",
    )

    assert situacao.blocked is False
    with factory() as session:
        rows = session.execute(select(ACEITES_JURIDICOS)).mappings().all()
        audits = session.scalars(
            select(CommercialAuditORM).where(
                CommercialAuditORM.aggregate_type == "legal_acceptance"
            )
        ).all()

    assert {(r["document_type"], r["document_version"]) for r in rows} == {
        ("terms", "1.2"),
        ("privacy", "1.2"),
        ("dpa", "1.1"),
        ("refund", "1.1"),
        ("cookies", "1.1"),
    }
    for row in rows:
        assert row["subject_id"] == "identity-dono-1"
        assert row["tenant_id"] == "tenant-aceite"
        assert row["ip_address"] == "203.0.113.7"
        assert row["user_agent"] == "Mozilla/5.0 teste"
        assert row["channel"] == "first_access"
        assert len(row["document_sha256"]) == 64
    assert len(audits) == 5
    assert all("203.0.113.7" not in str(a.metadata_safe) for a in audits)


def test_repetir_o_mesmo_aceite_nao_duplica() -> None:
    factory = _factory()
    app = _app(factory)
    claims = active_legal_acceptance_claims(at=DEPOIS_V1_1)

    for _ in range(2):
        app.aceitar(
            _identidade(),
            claims=claims,
            ip_address=None,
            user_agent=None,
            correlation_id="corr-repetido",
        )

    with factory() as session:
        assert len(session.execute(select(ACEITES_JURIDICOS)).all()) == 5


@pytest.mark.parametrize(
    ("campo", "valor", "codigo"),
    [
        ("sha256", "0" * 64, "legal_acceptance_document_hash_invalid"),
        ("version", "9.9", "legal_acceptance_document_version_invalid"),
    ],
)
def test_aceite_de_texto_diferente_do_vigente_e_recusado(
    campo: str, valor: str, codigo: str
) -> None:
    factory = _factory()
    claims = active_legal_acceptance_claims(at=DEPOIS_V1_1)
    claims["terms"][campo] = valor

    with pytest.raises(DadoComercialInvalido, match=codigo):
        _app(factory).aceitar(
            _identidade(),
            claims=claims,
            ip_address=None,
            user_agent=None,
            correlation_id="corr-invalido",
        )
    with factory() as session:
        assert session.execute(select(ACEITES_JURIDICOS)).all() == []


def test_aceite_parcial_e_recusado() -> None:
    claims = active_legal_acceptance_claims(at=DEPOIS_V1_1)
    claims.pop("refund")

    with pytest.raises(
        DadoComercialInvalido, match="legal_acceptance_documents_required"
    ):
        _app(_factory()).aceitar(
            _identidade(),
            claims=claims,
            ip_address=None,
            user_agent=None,
            correlation_id="corr-parcial",
        )


def test_versao_nova_volta_a_pedir_aceite() -> None:
    factory = _factory()
    _app(factory, ANTES_V1_1).aceitar(
        _identidade(),
        claims=active_legal_acceptance_claims(at=ANTES_V1_1),
        ip_address=None,
        user_agent=None,
        correlation_id="corr-v1",
    )
    assert _app(factory, ANTES_V1_1).situacao(_identidade()).blocked is False

    depois = _app(factory).situacao(_identidade())
    assert depois.blocked is True
    assert {doc.document_type.value for doc in depois.pending} == {
        "terms",
        "privacy",
        "dpa",
        "refund",
        "cookies",
    }


def test_sujeito_sem_identidade_global_usa_chave_legada() -> None:
    identidade = IdentidadeUsuario(
        usuario_id="u1",
        email="u1@example.com",
        senha_hash="x",
        tenant_id="t1",
        unidade_id="un1",
        papeis=frozenset({Papel.ADMINISTRADOR}),
        unidades_permitidas=frozenset({"un1"}),
    )
    assert sujeito_do_aceite(identidade) == "legacy:t1:u1"
