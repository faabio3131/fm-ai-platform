"""Contrato HTTP do aceite jurídico no primeiro acesso."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.runtime.config import RuntimeEnvironment, RuntimeSettings
from core.seguranca.permissoes import Papel
from http_api.frontend_app import build_frontend_http_app
from infra.comercial.aceite_juridico_tabelas import ACEITES_JURIDICOS
from infra.seguranca.adaptador_sqlalchemy import RepositorioIdentidadesSQLAlchemy
from migrations.runner import run_migrations

SESSION_SECRET = "legal-accept-http-session-secret-0123456789"
PASSWORD = "Senha-Segura-Aceite-123"
TENANT = "tenant-aceite-http"
UNIT = "unit-aceite-http"


def _client(monkeypatch, *, enforcement: bool, papel: Papel = Papel.ADMINISTRADOR):
    monkeypatch.setenv("FM_AI_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("FM_LEGAL_ACCEPTANCE_ENFORCEMENT", "1" if enforcement else "0")
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    run_migrations(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        RepositorioIdentidadesSQLAlchemy(session).criar_usuario(
            usuario_id="dono-http",
            email="dono-http@example.com",
            password=PASSWORD,
            tenant_id=TENANT,
            unidade_padrao_id=UNIT,
            papeis=(papel,),
            unidades_permitidas=(UNIT,),
        )
        session.commit()
    app = build_frontend_http_app(
        settings=RuntimeSettings(
            environment=RuntimeEnvironment.TEST,
            database_url="sqlite://",
            tenant_id=TENANT,
            unidade_id=UNIT,
        ),
        engine=engine,
        session_factory=factory,
    )
    # Simula o nginx local na frente da API, como no servidor.
    client = TestClient(app, client=("127.0.0.1", 50000))
    response = client.post(
        "/v1/auth/login",
        json={"email": "dono-http@example.com", "senha": PASSWORD},
    )
    assert response.status_code == 200
    return client, factory


def _sem_bloqueio_juridico(response) -> bool:
    # A rota pode negar por outro motivo (permissão); aqui só importa que não
    # foi o bloqueio do aceite jurídico.
    try:
        erro = response.json().get("erro")
    except ValueError:
        erro = None
    return erro != "legal_acceptance_required"


def _claims(pending: list[dict]) -> dict:
    return {
        doc["document_type"]: {"version": doc["version"], "sha256": doc["sha256"]}
        for doc in pending
    }


def test_sem_sessao_o_aceite_pede_login(monkeypatch) -> None:
    client, _ = _client(monkeypatch, enforcement=True)
    client.cookies.clear()
    assert client.get("/v1/legal/acceptance").status_code == 401


def test_dono_aceita_no_primeiro_acesso_e_libera_a_operacao(monkeypatch) -> None:
    client, factory = _client(monkeypatch, enforcement=True)

    status = client.get("/v1/legal/acceptance")
    assert status.status_code == 200
    body = status.json()
    assert body["enforced"] is True
    assert body["required"] is True
    assert body["blocked"] is True
    assert {doc["document_type"] for doc in body["pending"]} == {
        "terms",
        "privacy",
        "dpa",
        "refund",
        "cookies",
    }

    bloqueado = client.get("/v1/pdv/produtos")
    assert bloqueado.status_code == 403
    assert bloqueado.json()["erro"] == "legal_acceptance_required"

    recusado = client.post(
        "/v1/legal/acceptance",
        json={"accepted": False, "legal_documents": _claims(body["pending"])},
    )
    assert recusado.status_code == 400

    aceito = client.post(
        "/v1/legal/acceptance",
        json={"accepted": True, "legal_documents": _claims(body["pending"])},
        headers={
            "User-Agent": "teste-aceite/1.0",
            "X-Correlation-ID": "corr-http-1",
            "X-Forwarded-For": "203.0.113.50",
        },
    )
    assert aceito.status_code == 200
    assert aceito.json()["blocked"] is False
    assert aceito.json()["pending"] == []

    liberado = client.get("/v1/pdv/produtos")
    assert _sem_bloqueio_juridico(liberado)

    with factory() as session:
        rows = session.execute(select(ACEITES_JURIDICOS)).mappings().all()
    assert len(rows) == 5
    assert {row["user_agent"] for row in rows} == {"teste-aceite/1.0"}
    assert {row["correlation_id"] for row in rows} == {"corr-http-1"}
    assert {row["ip_address"] for row in rows} == {"203.0.113.50"}


def test_hash_diferente_do_vigente_e_recusado(monkeypatch) -> None:
    client, _ = _client(monkeypatch, enforcement=True)
    pending = client.get("/v1/legal/acceptance").json()["pending"]
    claims = _claims(pending)
    claims["terms"]["sha256"] = "0" * 64

    response = client.post(
        "/v1/legal/acceptance",
        json={"accepted": True, "legal_documents": claims},
    )
    assert response.status_code == 400
    assert response.json()["erro"] == "legal_acceptance_document_hash_invalid"


def test_bloqueio_desligado_por_padrao_nao_muda_a_operacao(monkeypatch) -> None:
    client, _ = _client(monkeypatch, enforcement=False)
    body = client.get("/v1/legal/acceptance").json()
    assert body["enforced"] is False
    assert body["blocked"] is True
    assert _sem_bloqueio_juridico(client.get("/v1/pdv/produtos"))


def test_quem_nao_administra_nao_e_bloqueado(monkeypatch) -> None:
    client, _ = _client(monkeypatch, enforcement=True, papel=Papel.GERENTE)
    body = client.get("/v1/legal/acceptance").json()
    assert body["required"] is False
    assert body["blocked"] is False
    assert _sem_bloqueio_juridico(client.get("/v1/pdv/produtos"))
