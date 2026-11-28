"""HTTP do caixa do turno: abertura, sangria/suprimento e fechamento conferido."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from application.caixa_turno import AplicacaoCaixaTurno, ErroCaixaTurno
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.erros import CredenciaisInvalidas, ErroSeguranca
from http_api.auth import AuthSessionRuntime
from http_api.operational_auth import obter_identidade_operacional

SessionFactory = Callable[[], Session]
_MAX_IDEMPOTENCY_KEY = 128


class AbrirTurnoIn(BaseModel):
    fundo_troco: str = Field(min_length=1, max_length=20)


class MovimentoIn(BaseModel):
    tipo: str = Field(pattern="^(sangria|suprimento)$")
    valor: str = Field(min_length=1, max_length=20)
    motivo: str = Field(default="", max_length=240)


class FecharTurnoIn(BaseModel):
    valor_contado: str = Field(min_length=1, max_length=20)
    versao_esperada: int = Field(ge=1)
    observacao: str = Field(default="", max_length=500)


def _erro(http_status: int, codigo: str) -> JSONResponse:
    return JSONResponse(status_code=http_status, content={"erro": codigo})


def _idempotency_key(request: Request) -> str:
    chave = request.headers.get("idempotency-key", "").strip()
    if not chave or len(chave) > _MAX_IDEMPOTENCY_KEY:
        raise ErroCaixaTurno("caixa.idempotency_key_obrigatoria", 400)
    return chave


def build_caixa_router(
    *,
    session_factory: SessionFactory,
    auth_runtime: AuthSessionRuntime,
) -> APIRouter:
    router = APIRouter(prefix="/v1/caixa", tags=["caixa"])
    aplicacao = AplicacaoCaixaTurno(session_factory)

    def _contexto(request: Request) -> ContextoExecucao:
        with session_factory() as session:
            identidade = obter_identidade_operacional(
                request,
                session,
                auth_runtime=auth_runtime,
            ).identidade
        return identidade.contexto(
            origem="caixa_http_v1",
            correlation_id=request.headers.get("x-correlation-id") or None,
        )

    def _tratar(exc: Exception) -> JSONResponse:
        if isinstance(exc, ErroCaixaTurno):
            return _erro(exc.http_status, exc.codigo)
        if isinstance(exc, CredenciaisInvalidas):
            return _erro(status.HTTP_401_UNAUTHORIZED, CredenciaisInvalidas.codigo)
        if isinstance(exc, (PermissionError, ErroSeguranca)):
            return _erro(status.HTTP_403_FORBIDDEN, str(exc) or "seguranca.permissao_insuficiente")
        return _erro(status.HTTP_503_SERVICE_UNAVAILABLE, "caixa.indisponivel")

    @router.get("/turno", response_model=None)
    def situacao(request: Request) -> dict[str, Any] | JSONResponse:
        try:
            return aplicacao.situacao(_contexto(request))
        except Exception as exc:  # noqa: BLE001 - fronteira HTTP fail-closed
            return _tratar(exc)

    @router.post("/turno/abrir", response_model=None)
    def abrir(payload: AbrirTurnoIn, request: Request) -> dict[str, Any] | JSONResponse:
        try:
            return aplicacao.abrir(
                _contexto(request),
                fundo_troco=payload.fundo_troco,
                idempotency_key=_idempotency_key(request),
            )
        except Exception as exc:  # noqa: BLE001 - fronteira HTTP fail-closed
            return _tratar(exc)

    @router.post("/turno/movimentos", response_model=None)
    def movimento(payload: MovimentoIn, request: Request) -> dict[str, Any] | JSONResponse:
        try:
            return aplicacao.registrar_movimento(
                _contexto(request),
                tipo=payload.tipo,
                valor=payload.valor,
                motivo=payload.motivo,
                idempotency_key=_idempotency_key(request),
            )
        except Exception as exc:  # noqa: BLE001 - fronteira HTTP fail-closed
            return _tratar(exc)

    @router.post("/turno/fechar", response_model=None)
    def fechar(payload: FecharTurnoIn, request: Request) -> dict[str, Any] | JSONResponse:
        try:
            return aplicacao.fechar(
                _contexto(request),
                valor_contado=payload.valor_contado,
                versao_esperada=payload.versao_esperada,
                observacao=payload.observacao,
            )
        except Exception as exc:  # noqa: BLE001 - fronteira HTTP fail-closed
            return _tratar(exc)

    return router
