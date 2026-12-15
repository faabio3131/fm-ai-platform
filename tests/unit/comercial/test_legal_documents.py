from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from itertools import pairwise

import pytest

from core.comercial.erros import DadoComercialInvalido
from core.comercial.legal import (
    LEGAL_DOCUMENT_VERSIONS,
    active_legal_acceptance_claims,
    active_legal_documents,
    validate_legal_acceptance_claims,
)


def test_versao_vigente_expoe_cinco_documentos_com_hash_do_conteudo() -> None:
    documents = active_legal_documents(at=datetime(2026, 12, 20, tzinfo=timezone.utc))
    by_type = {document.document_type.value: document for document in documents}
    assert set(by_type) == {"terms", "privacy", "dpa", "refund", "cookies"}
    assert by_type["terms"].version == "1.2"
    assert by_type["privacy"].version == "1.2"
    assert by_type["dpa"].version == "1.1"
    assert by_type["refund"].version == "1.1"
    assert by_type["cookies"].version == "1.1"
    assert all(len(document.content_sha256) == 64 for document in documents)
    assert all(document.content.startswith("#") for document in documents)
    assert {document.public_path for document in documents} == {
        "/legal/termos",
        "/legal/privacidade",
        "/legal/dpa",
        "/legal/reembolso",
        "/legal/cookies",
    }


def test_versoes_vigentes_trazem_dados_cadastrais_da_prestadora() -> None:
    documents = active_legal_documents(at=datetime(2026, 12, 20, tzinfo=timezone.utc))
    for document in documents:
        assert "FM TECNOLOGIA IA LTDA" in document.content
        assert "09.107.283/0001-40" in document.content
        assert "Avenida Angélica, 2045" in document.content
        assert "01227-200" in document.content
        assert "contato@fmtecnologiaia.com.br" in document.content
        assert "em processo de formalização" not in document.content


def test_conjunto_v1_continua_reproduzivel_antes_da_v1_1() -> None:
    antes = datetime(2026, 12, 1, tzinfo=timezone.utc)
    documents = active_legal_documents(at=antes)
    assert {d.document_type.value: d.version for d in documents} == {
        "terms": "1.0",
        "privacy": "1.0",
        "dpa": "1.0",
    }


def test_versoes_de_um_mesmo_documento_nao_deixam_janela_nem_sobreposicao() -> None:
    por_tipo: dict[str, list] = {}
    for definition in LEGAL_DOCUMENT_VERSIONS:
        por_tipo.setdefault(definition.document_type.value, []).append(definition)
    for definitions in por_tipo.values():
        ordenadas = sorted(definitions, key=lambda d: d.effective_at)
        for anterior, seguinte in pairwise(ordenadas):
            assert anterior.expires_at == seguinte.effective_at
        assert ordenadas[-1].expires_at is None


def test_politica_de_reembolso_traz_arrependimento_e_fim_do_ciclo() -> None:
    by_type = {d.document_type.value: d for d in active_legal_documents(at=datetime(2026, 12, 20, tzinfo=timezone.utc))}
    reembolso = by_type["refund"].content
    assert "7 (sete) dias corridos" in reembolso
    assert "art. 49 do Código de Defesa do Consumidor" in reembolso
    assert "mantém o acesso até o último dia do período já pago" in reembolso
    assert "Cakto" in reembolso
    assert "Política de Reembolso e Cancelamento" in by_type["terms"].content
    assert "fm_ai_session" in by_type["cookies"].content
    assert "endereço IP" in by_type["privacy"].content


def test_claim_exato_da_versao_ativa_e_aceito() -> None:
    claims = active_legal_acceptance_claims(at=datetime(2026, 12, 20, tzinfo=timezone.utc))
    validated = validate_legal_acceptance_claims(claims, at=datetime(2026, 12, 20, tzinfo=timezone.utc))
    assert len(validated) == 5


@pytest.mark.parametrize("field,value,error", [
    ("version", "0.9", "signup_legal_document_version_invalid"),
    ("sha256", "0" * 64, "signup_legal_document_hash_invalid"),
])
def test_claim_divergente_falha_fechado(field: str, value: str, error: str) -> None:
    claims = active_legal_acceptance_claims(at=datetime(2026, 12, 20, tzinfo=timezone.utc))
    claims["terms"][field] = value
    with pytest.raises(DadoComercialInvalido, match=error):
        validate_legal_acceptance_claims(claims, at=datetime(2026, 12, 20, tzinfo=timezone.utc))


def test_claim_incompleto_falha_fechado() -> None:
    claims = active_legal_acceptance_claims(at=datetime(2026, 12, 20, tzinfo=timezone.utc))
    claims.pop("privacy")
    with pytest.raises(DadoComercialInvalido, match="signup_legal_documents_required"):
        validate_legal_acceptance_claims(claims, at=datetime(2026, 12, 20, tzinfo=timezone.utc))


def test_definicao_expirada_deixa_de_ser_ativa() -> None:
    now = datetime.now(timezone.utc)
    definition = replace(
        LEGAL_DOCUMENT_VERSIONS[0],
        effective_at=now - timedelta(days=2),
        expires_at=now - timedelta(days=1),
    )
    assert definition.is_active(now) is False
