"""Registro do aceite jurídico feito por um usuário autenticado do Kordena.

Cada linha prova que um usuário aceitou (ou declarou ciência de) uma versão
exata de um documento jurídico: tipo, versão, SHA-256 do texto publicado,
data, IP e navegador. Linhas nunca são alteradas; uma nova versão gera uma
nova linha.
"""

from __future__ import annotations

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    MetaData,
    String,
    Table,
    UniqueConstraint,
)

ACEITE_JURIDICO_METADATA = MetaData()

ACEITES_JURIDICOS = Table(
    "fm_legal_acceptances_v1",
    ACEITE_JURIDICO_METADATA,
    Column("acceptance_id", String(64), primary_key=True),
    Column("subject_id", String(160), nullable=False),
    Column("tenant_id", String(64), nullable=False),
    Column("usuario_id", String(64), nullable=False),
    Column("document_type", String(32), nullable=False),
    Column("document_version", String(16), nullable=False),
    Column("document_sha256", String(64), nullable=False),
    Column("acceptance_action", String(32), nullable=False),
    Column("channel", String(32), nullable=False),
    Column("accepted_at", DateTime(timezone=True), nullable=False),
    Column("ip_address", String(64), nullable=True),
    Column("user_agent", String(512), nullable=True),
    Column("correlation_id", String(128), nullable=False),
    UniqueConstraint(
        "subject_id",
        "document_type",
        "document_version",
        "document_sha256",
        name="uq_legal_acceptance_subject_document",
    ),
    Index("ix_legal_acceptance_subject", "subject_id"),
    Index("ix_legal_acceptance_tenant", "tenant_id"),
)
