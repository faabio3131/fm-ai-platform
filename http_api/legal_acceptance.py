"""Aceite jurídico autenticado: consultar pendências e registrar o aceite."""

from __future__ import annotations

import os
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from application.legal_acceptance import (
    AplicacaoAceiteJuridicoV1,
    SituacaoAceiteJuridico,
)
from core.comercial.erros import DadoComercialInvalido
from core.seguranca.erros import CredenciaisInvalidas, ErroSeguranca
from http_api.auth import AuthSessionRuntime
from http_api.client_ip import client_ip


class LegalClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=16)
    sha256: str = Field(min_length=64, max_length=64)


class LegalAcceptanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool
    legal_documents: dict[str, LegalClaimIn]


ENFORCEMENT_ENV = "FM_LEGAL_ACCEPTANCE_ENFORCEMENT"


def legal_acceptance_enforced() -> bool:
    """Liga a exigência do aceite (API e tela).

    Desligado por padrão: só se liga depois que os textos forem revisados por
    advogado e publicados. Desligado, o aceite continua disponível e gravado,
    mas ninguém é bloqueado.
    """

    return os.getenv(ENFORCEMENT_ENV, "0").strip().casefold() in {
        "1",
        "true",
        "on",
        "yes",
    }


def _payload(situacao: SituacaoAceiteJuridico, *, enforced: bool) -> dict[str, Any]:
    return {
        "enforced": enforced,
        "required": situacao.required,
        "blocked": situacao.blocked,
        "pending": [
            {
                "document_type": documento.document_type.value,
                "version": documento.version,
                "sha256": documento.content_sha256,
                "public_path": documento.public_path,
                "acceptance_action": documento.acceptance_action.value,
            }
            for documento in situacao.pending
        ],
    }


def build_legal_acceptance_router(
    *,
    session_factory,
    auth_runtime: AuthSessionRuntime,
    enforced: bool = False,
) -> APIRouter:
    router = APIRouter(prefix="/v1/legal", tags=["legal-acceptance"])
    app = AplicacaoAceiteJuridicoV1(session_factory)

    def _identity(request: Request):
        identity = auth_runtime.resolver_identidade(request)
        if identity is None:
            raise CredenciaisInvalidas("credenciais invalidas")
        return identity

    def _error(exc: Exception) -> JSONResponse:
        if isinstance(exc, ErroSeguranca):
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"erro": getattr(exc, "codigo", "credenciais_invalidas")},
            )
        if isinstance(exc, DadoComercialInvalido):
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"erro": str(exc)},
            )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"erro": "legal_acceptance_internal_error"},
        )

    @router.get("/acceptance", response_model=None)
    def acceptance_status(request: Request) -> dict[str, Any] | JSONResponse:
        try:
            return _payload(app.situacao(_identity(request)), enforced=enforced)
        except Exception as exc:  # noqa: BLE001 - convertido em erro HTTP estável
            return _error(exc)

    @router.post("/acceptance", response_model=None)
    def accept(
        payload: LegalAcceptanceIn,
        request: Request,
    ) -> dict[str, Any] | JSONResponse:
        try:
            identity = _identity(request)
            if not payload.accepted:
                raise DadoComercialInvalido("legal_acceptance_required")
            situacao = app.aceitar(
                identity,
                claims={
                    key: claim.model_dump()
                    for key, claim in payload.legal_documents.items()
                },
                ip_address=client_ip(request),
                user_agent=request.headers.get("user-agent"),
                correlation_id=(
                    request.headers.get("x-correlation-id", "").strip()
                    or f"legal-acceptance:{uuid4()}"
                ),
            )
            return _payload(situacao, enforced=enforced)
        except Exception as exc:  # noqa: BLE001 - convertido em erro HTTP estável
            return _error(exc)

    return router
