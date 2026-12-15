from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.comercial.legal import active_legal_documents
from http_api.public_legal import build_public_legal_router


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(build_public_legal_router())
    return TestClient(app)


def test_public_legal_lista_versoes_ativas() -> None:
    response = _client().get("/v1/public/legal/documents")
    assert response.status_code == 200
    documents = response.json()["documents"]
    assert {
        document["document_type"]: document["version"] for document in documents
    } == {d.document_type.value: d.version for d in active_legal_documents()}
    assert all(len(document["sha256"]) == 64 for document in documents)


def test_public_legal_entrega_conteudo_exato_para_leitura() -> None:
    response = _client().get("/v1/public/legal/documents/terms")
    assert response.status_code == 200
    payload = response.json()
    assert payload["version"] == {d.document_type.value: d.version for d in active_legal_documents()}["terms"]
    assert payload["public_path"] == "/legal/termos"
    assert payload["content"].startswith("# TERMOS DE USO DO KORDENA")


def test_public_legal_rejeita_tipo_desconhecido() -> None:
    response = _client().get("/v1/public/legal/documents/desconhecido")
    assert response.status_code == 404


def test_public_legal_entrega_reembolso_e_cookies() -> None:
    client = _client()
    refund = client.get("/v1/public/legal/documents/refund").json()
    assert refund["public_path"] == "/legal/reembolso"
    assert refund["acceptance_action"] == "accepted"
    assert refund["content"].startswith("# POLÍTICA DE REEMBOLSO E CANCELAMENTO")
    cookies = client.get("/v1/public/legal/documents/cookies").json()
    assert cookies["public_path"] == "/legal/cookies"
    assert cookies["acceptance_action"] == "acknowledged"
