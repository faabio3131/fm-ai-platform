"""Aceite jurídico no primeiro acesso do Kordena.

Quem compra direto no checkout da Cakto recebe a conta sem passar pelo
cadastro público e, portanto, sem ter aceitado os documentos jurídicos. Este
caso de uso exige, de quem administra a conta (papel ADMINISTRADOR), o aceite
de todas as versões vigentes antes do uso operacional, e grava a prova em
``fm_legal_acceptances_v1``: tipo, versão, SHA-256, data, IP e navegador.

O aceite é por pessoa (identity_user_id) e por versão exata. Quando um
documento muda de versão, o texto novo volta a ser pedido. Repetir o mesmo
aceite não cria linha nova.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.comercial.erros import DadoComercialInvalido
from core.comercial.legal import (
    LegalDocumentSnapshot,
    active_legal_documents,
    validate_legal_acceptance_claims,
)
from core.seguranca.autenticacao import IdentidadeUsuario
from core.seguranca.permissoes import Papel
from infra.comercial.aceite_juridico_tabelas import ACEITES_JURIDICOS
from infra.comercial.modelos_orm import CommercialAuditORM

SessionFactory = Callable[[], Session]

CANAL_PRIMEIRO_ACESSO = "first_access"
_USER_AGENT_MAX = 512
_IP_MAX = 64


def _now() -> datetime:
    return datetime.now(UTC)


def sujeito_do_aceite(identidade: IdentidadeUsuario) -> str:
    """Pessoa que aceita: a identidade global quando existe."""

    if identidade.identity_user_id:
        return identidade.identity_user_id
    return f"legacy:{identidade.tenant_id}:{identidade.usuario_id}"


def exige_aceite(identidade: IdentidadeUsuario) -> bool:
    """Quem contrata e administra a conta precisa aceitar antes de operar."""

    return Papel.ADMINISTRADOR in identidade.papeis


@dataclass(frozen=True, kw_only=True)
class SituacaoAceiteJuridico:
    required: bool
    pending: tuple[LegalDocumentSnapshot, ...]

    @property
    def blocked(self) -> bool:
        return self.required and bool(self.pending)


class AplicacaoAceiteJuridicoV1:
    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock

    @staticmethod
    def _chaves_aceitas(session: Session, subject_id: str) -> set[tuple[str, str, str]]:
        rows = session.execute(
            select(
                ACEITES_JURIDICOS.c.document_type,
                ACEITES_JURIDICOS.c.document_version,
                ACEITES_JURIDICOS.c.document_sha256,
            ).where(ACEITES_JURIDICOS.c.subject_id == subject_id)
        )
        return {(row[0], row[1], row[2]) for row in rows}

    @staticmethod
    def _pendentes(
        ativos: tuple[LegalDocumentSnapshot, ...],
        aceitos: set[tuple[str, str, str]],
    ) -> tuple[LegalDocumentSnapshot, ...]:
        return tuple(
            documento
            for documento in ativos
            if (
                documento.document_type.value,
                documento.version,
                documento.content_sha256,
            )
            not in aceitos
        )

    def situacao(self, identidade: IdentidadeUsuario) -> SituacaoAceiteJuridico:
        ativos = active_legal_documents(at=self._clock())
        subject_id = sujeito_do_aceite(identidade)
        with self._session_factory() as session:
            aceitos = self._chaves_aceitas(session, subject_id)
        return SituacaoAceiteJuridico(
            required=exige_aceite(identidade),
            pending=self._pendentes(ativos, aceitos),
        )

    def aceitar(
        self,
        identidade: IdentidadeUsuario,
        *,
        claims: Mapping[str, Mapping[str, str]],
        ip_address: str | None,
        user_agent: str | None,
        correlation_id: str,
    ) -> SituacaoAceiteJuridico:
        corr = correlation_id.strip()
        if not corr or len(corr) > 128:
            raise DadoComercialInvalido("legal_acceptance_correlation_invalid")
        agora = self._clock()
        try:
            documentos = validate_legal_acceptance_claims(claims, at=agora)
        except DadoComercialInvalido as exc:
            # Mesmas regras do cadastro público, com código próprio deste fluxo.
            codigo = str(exc).replace("signup_legal_", "legal_acceptance_")
            raise DadoComercialInvalido(codigo) from exc

        subject_id = sujeito_do_aceite(identidade)
        ip = (ip_address or "").strip()[:_IP_MAX] or None
        agente = (user_agent or "").strip()[:_USER_AGENT_MAX] or None

        try:
            with self._session_factory() as session, session.begin():
                aceitos = self._chaves_aceitas(session, subject_id)
                for documento in self._pendentes(documentos, aceitos):
                    acceptance_id = str(uuid4())
                    session.execute(
                        insert(ACEITES_JURIDICOS).values(
                            acceptance_id=acceptance_id,
                            subject_id=subject_id,
                            tenant_id=identidade.tenant_id,
                            usuario_id=identidade.usuario_id,
                            document_type=documento.document_type.value,
                            document_version=documento.version,
                            document_sha256=documento.content_sha256,
                            acceptance_action=documento.acceptance_action.value,
                            channel=CANAL_PRIMEIRO_ACESSO,
                            accepted_at=agora,
                            ip_address=ip,
                            user_agent=agente,
                            correlation_id=corr,
                        )
                    )
                    session.add(
                        CommercialAuditORM(
                            audit_id=str(uuid4()),
                            actor_user_id=identidade.usuario_id,
                            action=(
                                "commercial.legal."
                                f"{documento.acceptance_action.value}"
                            ),
                            aggregate_type="legal_acceptance",
                            aggregate_id=(
                                identidade.identity_user_id or identidade.usuario_id
                            ),
                            result="success",
                            reason="Kordena legal acceptance at first access",
                            correlation_id=corr,
                            causation_id=acceptance_id,
                            metadata_safe={
                                "document_type": documento.document_type.value,
                                "document_version": documento.version,
                                "document_sha256": documento.content_sha256,
                                "public_path": documento.public_path,
                                "acceptance_action": documento.acceptance_action.value,
                                "channel": CANAL_PRIMEIRO_ACESSO,
                                "tenant_id": identidade.tenant_id,
                            },
                            timestamp=agora,
                        )
                    )
        except IntegrityError:
            # Outro pedido do mesmo usuário gravou o mesmo aceite ao mesmo
            # tempo; a situação abaixo reflete o que ficou gravado.
            pass
        return self.situacao(identidade)
