"""Adaptador HTTP session-aware do Gerente IA V1 para a Web."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from traceback import extract_tb
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from application.gerente_ia_web import AplicacaoGerenteIAWebV1
from core.ai_router import ErroAIRouter
from core.gerente_ia.erros import ErroGerenteIA
from core.gerente_ia.modelos import ChamadaTool
from core.integracoes.modelos import ErroConfiguracaoServico
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.erros import CredenciaisInvalidas, ErroSeguranca
from core.seguranca.permissoes import Permissao
from core.seguranca.segredos import SecretStore
from http_api.auth import AuthSessionRuntime
from infra.gerente_ia.modelos_orm import PreviewGerenteIAORM

logger = logging.getLogger(__name__)


class PerguntaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pergunta: str = Field(min_length=1, max_length=4000)


class ToolIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(min_length=1, max_length=80)
    argumentos: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    request_id: str | None = Field(default=None, max_length=192)


class ConfirmacaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: str = Field(min_length=1, max_length=192)
    fingerprint: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=192)


def _jsonavel(valor: Any) -> Any:
    if is_dataclass(valor) and not isinstance(valor, type):
        return _jsonavel(asdict(valor))
    if isinstance(valor, Enum):
        return valor.value
    if isinstance(valor, datetime):
        return valor.isoformat()
    if isinstance(valor, Mapping):
        return {str(chave): _jsonavel(item) for chave, item in valor.items()}
    if isinstance(valor, (tuple, list, set, frozenset)):
        return [_jsonavel(item) for item in valor]
    if isinstance(valor, (str, int, float, bool, type(None))):
        return valor
    return str(valor)


def _erro(status_code: int, codigo: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"erro": codigo})


def _tratar_erro(exc: Exception) -> JSONResponse:
    if isinstance(exc, CredenciaisInvalidas):
        return _erro(401, "credenciais_invalidas")
    if isinstance(exc, ErroGerenteIA):
        codigo = exc.codigo
        if codigo in {
            "fingerprint_divergente",
            "conflito_idempotencia",
            "preview_ja_consumido",
            "preview_expirado",
        }:
            return _erro(409, codigo)
        if "permiss" in codigo or "confirmacao_humana" in codigo:
            return _erro(403, codigo)
        if codigo == "recurso_indisponivel":
            return _erro(404, codigo)
        return _erro(400, codigo)
    if isinstance(exc, (ErroSeguranca, PermissionError)):
        return _erro(403, str(getattr(exc, "codigo", str(exc) or "seguranca.permissao_insuficiente")))
    if isinstance(exc, ErroAIRouter):
        return _erro(503, exc.codigo)
    if isinstance(exc, ErroConfiguracaoServico):
        return _erro(503, str(exc))
    if isinstance(exc, (ValueError, TypeError)):
        return _erro(400, "gerente_ia.requisicao_invalida")
    logger.error(
        "gerente_ia.failure exception_type=%s origin=%s",
        type(exc).__name__,
        [(Path(frame.filename).name, frame.name, frame.lineno)
         for frame in extract_tb(exc.__traceback__)[-3:]],
    )
    return _erro(503, "gerente_ia.indisponivel")


def _contexto(
    request: Request,
    *,
    auth_runtime: AuthSessionRuntime,
    permissao: Permissao,
) -> ContextoExecucao:
    identidade = auth_runtime.resolver_identidade(request)
    if identidade is None:
        raise CredenciaisInvalidas("credenciais invalidas")
    if permissao not in identidade.permissoes:
        raise PermissionError("seguranca.gerente_ia_permissao_exigida")
    return identidade.contexto(
        origem="gerente_ia_web_v1",
        correlation_id=request.headers.get("x-correlation-id") or None,
    )


def _resultado(tipo: str, valor: Any, **extras: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"tipo": tipo, "resultado": _jsonavel(valor)}
    payload.update({chave: _jsonavel(item) for chave, item in extras.items()})
    return payload


def build_gerente_ia_web_router(
    *,
    session_factory: Callable[[], Session],
    auth_runtime: AuthSessionRuntime,
    secret_store: SecretStore | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/v1/gerente-ia", tags=["gerente-ia-web"])
    app = AplicacaoGerenteIAWebV1(session_factory, secret_store=secret_store)

    @router.get("/metricas", response_model=None)
    def metricas(request: Request, dias: int = 30) -> dict[str, Any] | JSONResponse:
        """Ações que o Core propôs e quantas a equipe aprovou, na unidade ativa."""
        try:
            contexto = _contexto(
                request,
                auth_runtime=auth_runtime,
                permissao=Permissao.GERENTE_IA_CONSULTAR,
            )
            janela = max(1, min(int(dias), 365))
            agora = datetime.now(timezone.utc)
            desde = agora - timedelta(days=janela)
            with session_factory() as session:
                linhas = session.execute(
                    select(
                        PreviewGerenteIAORM.tool,
                        PreviewGerenteIAORM.status,
                        PreviewGerenteIAORM.expira_em,
                    ).where(
                        PreviewGerenteIAORM.tenant_id == contexto.tenant_id,
                        PreviewGerenteIAORM.unidade_id == contexto.unidade_id,
                        PreviewGerenteIAORM.criado_em >= desde,
                    )
                ).all()
            contagem = {"propostas": 0, "executadas": 0, "pendentes": 0, "nao_aproveitadas": 0}
            por_tool: dict[str, dict[str, int]] = {}
            for tool, status_preview, expira_em in linhas:
                expira = expira_em if expira_em.tzinfo else expira_em.replace(tzinfo=timezone.utc)
                if status_preview == "executado":
                    chave = "executadas"
                elif status_preview in {"pendente", "executando"} and expira > agora:
                    chave = "pendentes"
                else:
                    chave = "nao_aproveitadas"
                contagem["propostas"] += 1
                contagem[chave] += 1
                item = por_tool.setdefault(str(tool), {"propostas": 0, "executadas": 0})
                item["propostas"] += 1
                if chave == "executadas":
                    item["executadas"] += 1
            decididas = contagem["executadas"] + contagem["nao_aproveitadas"]
            return {
                "dias": janela,
                **contagem,
                "taxa_aprovacao": (
                    round(contagem["executadas"] / decididas, 4) if decididas else None
                ),
                "por_acao": [
                    {"acao": acao, **valores}
                    for acao, valores in sorted(
                        por_tool.items(), key=lambda par: par[1]["propostas"], reverse=True
                    )
                ],
            }
        except Exception as exc:  # noqa: BLE001 - boundary HTTP fail-closed
            return _tratar_erro(exc)

    @router.post("/perguntar", response_model=None)
    def perguntar(payload: PerguntaIn, request: Request) -> dict[str, Any] | JSONResponse:
        try:
            contexto = _contexto(
                request,
                auth_runtime=auth_runtime,
                permissao=Permissao.GERENTE_IA_CONSULTAR,
            )
            identidade, chamada, resultado = app.perguntar(
                contexto=contexto,
                pergunta=payload.pergunta,
            )
            return _resultado(
                type(resultado).__name__,
                resultado,
                nome_assistente=identidade.nome_publico,
                chamada=chamada,
            )
        except Exception as exc:  # noqa: BLE001 - boundary HTTP fail-closed
            return _tratar_erro(exc)

    @router.post("/transcrever", response_model=None)
    async def transcrever(request: Request) -> dict[str, str] | JSONResponse:
        try:
            contexto = _contexto(
                request,
                auth_runtime=auth_runtime,
                permissao=Permissao.GERENTE_IA_CONSULTAR,
            )
            mime_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            permitidos = {
                "audio/webm",
                "audio/ogg",
                "audio/mp4",
                "audio/mpeg",
                "audio/wav",
                "audio/x-wav",
            }
            if mime_type not in permitidos:
                return _erro(415, "gerente_ia.audio_formato_nao_suportado")
            audio = await request.body()
            if not audio or len(audio) > 10 * 1024 * 1024:
                return _erro(413, "gerente_ia.audio_tamanho_invalido")
            texto = app.transcrever_audio(
                contexto=contexto,
                audio=audio,
                mime_type=mime_type,
                request_id=(
                    request.headers.get("x-correlation-id")
                    or f"gerente-ia-voz:{uuid4()}"
                ),
            )
            return {"transcricao": texto}
        except Exception as exc:  # noqa: BLE001 - boundary HTTP fail-closed
            return _tratar_erro(exc)

    @router.post("/tools", response_model=None)
    def executar_tool(payload: ToolIn, request: Request) -> dict[str, Any] | JSONResponse:
        try:
            contexto = _contexto(
                request,
                auth_runtime=auth_runtime,
                permissao=Permissao.GERENTE_IA_CONSULTAR,
            )
            chamada = ChamadaTool.de_dict(
                payload.tool,
                payload.argumentos,
                request_id=payload.request_id,
            )
            resultado = app.executar_tool(contexto=contexto, chamada=chamada)
            return _resultado(type(resultado).__name__, resultado, chamada=chamada)
        except Exception as exc:  # noqa: BLE001 - boundary HTTP fail-closed
            return _tratar_erro(exc)

    @router.post("/confirmar", response_model=None)
    def confirmar(payload: ConfirmacaoIn, request: Request) -> dict[str, Any] | JSONResponse:
        try:
            contexto = _contexto(
                request,
                auth_runtime=auth_runtime,
                permissao=Permissao.GERENTE_IA_EXECUTAR_ACAO,
            )
            resultado = app.confirmar_acao(
                contexto=contexto,
                preview_id=payload.preview_id,
                fingerprint=payload.fingerprint,
                idempotency_key=payload.idempotency_key,
            )
            return _resultado(type(resultado).__name__, resultado)
        except Exception as exc:  # noqa: BLE001 - boundary HTTP fail-closed
            return _tratar_erro(exc)

    return router
