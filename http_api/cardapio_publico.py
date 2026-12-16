"""HTTP do Cardapio Digital publico e sua configuracao administrativa V1."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from application.administracao_proprietario import AplicacaoAdministracaoProprietarioV1
from application.cardapio_publico import (
    ItemAutosservicoV1,
    consultar_status_pedido_publico,
    executar_autosservico_publico,
    resolver_cardapio_publico,
    trocar_forma_pedido_publico,
)
from application.cardapio_publico import (
    configurar_publicacao as configurar_publicacao_application,
)
from application.cardapio_publico import (
    consultar_publicacao as consultar_publicacao_application,
)
from core.assistente_atendimento.atendimento_modelos import (
    MomentoPagamentoAtendimento,
    PagadorAtendimento,
)
from core.pagamentos.modelos import MetodoPagamento
from core.seguranca.erros import ErroSeguranca
from http_api.admin_backoffice import contexto_backoffice
from http_api.admin_dashboard import _tratar_erro
from http_api.auth import AuthSessionRuntime
from infra.cardapio_publico.repositorio_sqlalchemy import PublicacaoCardapioPersistida


class PublicacaoCardapioIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=3, max_length=120)
    publicada: bool
    versao: int = Field(ge=0)


class ItemAutosservicoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    produto_id: str = Field(min_length=1, max_length=160)
    quantidade: int = Field(ge=1, le=100)


class PagadorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nome: str = Field(min_length=2, max_length=100)
    email: str = Field(min_length=5, max_length=160)
    documento: str = Field(min_length=11, max_length=18)


class CheckoutAutosservicoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    itens: list[ItemAutosservicoIn] = Field(min_length=1, max_length=100)
    metodo_pagamento: MetodoPagamento
    idempotency_key: str = Field(min_length=8, max_length=120)
    # D4: quando paga x como paga; troco/pagador só quando aplicável.
    momento_pagamento: MomentoPagamentoAtendimento | None = None
    troco_para: Decimal | None = Field(default=None, gt=0)
    pagador: PagadorIn | None = None


class TrocaFormaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metodo_pagamento: MetodoPagamento
    momento_pagamento: MomentoPagamentoAtendimento
    idempotency_key: str = Field(min_length=8, max_length=120)
    troco_para: Decimal | None = Field(default=None, gt=0)
    pagador: PagadorIn | None = None


def _pagador(payload: PagadorIn | None) -> PagadorAtendimento | None:
    if payload is None:
        return None
    try:
        return PagadorAtendimento(
            nome=payload.nome, email=payload.email, documento=payload.documento
        )
    except ValueError as exc:
        raise ValueError("cardapio_publico.dados_pagador_invalidos") from exc


def _cobranca_out(cobranca) -> dict[str, Any] | None:
    if cobranca is None:
        return None
    return {
        "provedor": cobranca.provedor,
        "status_provedor": cobranca.status_provedor,
        "pix_copia_cola": cobranca.pix_copia_cola,
        "qr_code_url": cobranca.qr_code_url,
        "qr_code_base64": cobranca.qr_code_base64,
        "pagamento_url": cobranca.pagamento_url,
        "expira_em": cobranca.expira_em,
    }


def _publicacao_out(
    *, unidade_id: str, publicacao: PublicacaoCardapioPersistida | None
) -> dict[str, Any]:
    if publicacao is None:
        return {
            "unidade_id": unidade_id,
            "public_id": None,
            "slug": None,
            "publicada": False,
            "url_publica": None,
            "versao": 0,
        }
    return {
        "unidade_id": unidade_id,
        "public_id": publicacao.public_id,
        "slug": publicacao.slug,
        "publicada": publicacao.publicada,
        "url_publica": f"/cardapio/{publicacao.public_id}/{publicacao.slug}",
        "versao": publicacao.versao,
    }


def _erro_admin(exc: Exception) -> JSONResponse:
    if isinstance(exc, (ErroSeguranca, PermissionError)):
        return _tratar_erro(exc)
    if isinstance(exc, LookupError):
        return JSONResponse(status_code=404, content={"erro": str(exc)})
    if isinstance(exc, RuntimeError) and "concorrente" in str(exc).casefold():
        return JSONResponse(status_code=409, content={"erro": str(exc)})
    if isinstance(exc, (ValueError, TypeError)):
        return JSONResponse(status_code=400, content={"erro": str(exc)})
    return _tratar_erro(exc)


def build_cardapio_publico_router(
    *, session_factory: Callable[[], Session], auth_runtime: AuthSessionRuntime
) -> APIRouter:
    router = APIRouter(tags=["cardapio-publico"])
    admin = AplicacaoAdministracaoProprietarioV1(session_factory)

    @router.get("/v1/admin/cardapio-publico/{unidade_id}", response_model=None)
    def consultar_publicacao(
        unidade_id: str, request: Request
    ) -> dict[str, Any] | JSONResponse:
        try:
            contexto = contexto_backoffice(
                request,
                auth_runtime=auth_runtime,
                origem="cardapio_publico_http_v1.consultar",
            )
            escopo = admin.obter_configuracao(
                contexto=contexto,
                unidade_id=unidade_id,
            )
            with session_factory() as session:
                publicacao = consultar_publicacao_application(
                    session=session,
                    tenant_id=escopo.tenant_id,
                    unidade_id=escopo.unidade_id,
                )
            return _publicacao_out(unidade_id=unidade_id, publicacao=publicacao)
        except Exception as exc:  # noqa: BLE001 - boundary fail-closed
            return _erro_admin(exc)

    @router.put("/v1/admin/cardapio-publico/{unidade_id}", response_model=None)
    def configurar_publicacao(
        unidade_id: str,
        payload: PublicacaoCardapioIn,
        request: Request,
    ) -> dict[str, Any] | JSONResponse:
        try:
            contexto = contexto_backoffice(
                request,
                auth_runtime=auth_runtime,
                origem="cardapio_publico_http_v1.configurar",
            )
            escopo = admin.obter_configuracao(
                contexto=contexto,
                unidade_id=unidade_id,
            )
            publicacao = configurar_publicacao_application(
                session_factory=session_factory,
                tenant_id=escopo.tenant_id,
                unidade_id=escopo.unidade_id,
                slug=payload.slug,
                publicada=payload.publicada,
                versao_esperada=payload.versao,
            )
            return _publicacao_out(unidade_id=unidade_id, publicacao=publicacao)
        except Exception as exc:  # noqa: BLE001 - boundary fail-closed
            return _erro_admin(exc)

    @router.get("/v1/publico/cardapio/{public_id}", response_model=None)
    def consultar_cardapio(public_id: str) -> dict[str, Any] | JSONResponse:
        try:
            with session_factory() as session:
                cardapio = resolver_cardapio_publico(
                    session=session,
                    public_id=public_id,
                )
            if cardapio is None:
                return JSONResponse(
                    status_code=status.HTTP_404_NOT_FOUND,
                    content={"erro": "cardapio_publico_indisponivel"},
                )
            opcoes = cardapio.opcoes_pagamento
            return {
                "public_id": cardapio.publicacao.public_id,
                "slug": cardapio.publicacao.slug,
                "empresa": cardapio.nome_empresa,
                "unidade": cardapio.nome_unidade,
                "tipo_unidade": cardapio.tipo_unidade,
                # D4: só opções que a unidade cobra de verdade.
                "pagamento": {
                    "pix_agora_disponivel": opcoes.pix_agora_disponivel,
                    "cartao_agora_disponivel": opcoes.cartao_agora_disponivel,
                    "pagador_exigido_pix": opcoes.pagador_exigido_pix,
                    "pagador_exigido_cartao": opcoes.pagador_exigido_cartao,
                    "na_entrega": ["dinheiro", "maquininha_credito",
                                   "maquininha_debito"],
                },
                "itens": [
                    {
                        "produto_id": produto.produto_id,
                        "nome": produto.nome,
                        "preco": str(produto.preco),
                        "estoque_disponivel": str(produto.estoque_disponivel),
                        "versao": produto.versao,
                    }
                    for produto in cardapio.catalogo
                ],
            }
        except Exception:  # noqa: BLE001 - superficie publica nao vaza detalhes internos
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"erro": "cardapio_publico_indisponivel"},
            )

    @router.post("/v1/publico/cardapio/{public_id}/checkout", response_model=None)
    def checkout_publico(
        public_id: str, payload: CheckoutAutosservicoIn
    ) -> dict[str, Any] | JSONResponse:
        try:
            resultado = executar_autosservico_publico(
                session_factory=session_factory,
                public_id=public_id,
                itens=tuple(
                    ItemAutosservicoV1(
                        produto_id=item.produto_id,
                        quantidade=item.quantidade,
                    )
                    for item in payload.itens
                ),
                metodo_pagamento=payload.metodo_pagamento,
                idempotency_key=payload.idempotency_key,
                momento_pagamento=payload.momento_pagamento,
                troco_para=payload.troco_para,
                pagador=_pagador(payload.pagador),
            )
            pedido = resultado.checkout.aguardando_confirmacao.pedido
            pagamento = resultado.checkout.pagamento
            return {
                "pedido_id": str(pedido.id),
                "status": pedido.status.value,
                "total": str(pedido.total.valor),
                "pagamento_id": (
                    pagamento.pagamento.id if pagamento is not None else None
                ),
                "pagamento_status": (
                    pagamento.pagamento.status.value if pagamento is not None else None
                ),
                "metodo_pagamento": (
                    resultado.metodo_pagamento.value
                    if resultado.metodo_pagamento is not None
                    else None
                ),
                "momento_pagamento": (
                    resultado.momento_pagamento.value
                    if resultado.momento_pagamento is not None
                    else None
                ),
                "cobranca": _cobranca_out(resultado.cobranca),
                "cobranca_erro": resultado.cobranca_erro,
            }
        except LookupError:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"erro": "cardapio_publico_indisponivel"},
            )
        except (ValueError, TypeError) as exc:
            return JSONResponse(status_code=400, content={"erro": str(exc)})
        except Exception:  # noqa: BLE001 - boundary publica nao vaza detalhes internos
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"erro": "checkout_publico_indisponivel"},
            )

    @router.get(
        "/v1/publico/cardapio/{public_id}/pedidos/{pedido_id}",
        response_model=None,
    )
    def status_pedido_publico(
        public_id: str, pedido_id: str
    ) -> dict[str, Any] | JSONResponse:
        try:
            status_pedido = consultar_status_pedido_publico(
                session_factory=session_factory,
                public_id=public_id,
                pedido_id=pedido_id,
            )
            return {
                "pedido_id": status_pedido.pedido_id,
                "status": status_pedido.pedido_status,
                "total": str(status_pedido.total),
                "pagamento_id": status_pedido.pagamento_id,
                "pagamento_status": status_pedido.pagamento_status,
                "metodo_pagamento": status_pedido.metodo_pagamento,
                "momento_pagamento": status_pedido.momento_pagamento,
                "forma_rotulo": status_pedido.forma_rotulo,
                "troco_para": status_pedido.troco_para,
                "status_cobranca": status_pedido.status_cobranca,
            }
        except LookupError:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"erro": "pedido_publico_indisponivel"},
            )
        except Exception:  # noqa: BLE001 - superficie publica
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"erro": "pedido_publico_indisponivel"},
            )

    @router.post(
        "/v1/publico/cardapio/{public_id}/pedidos/{pedido_id}/pagamento",
        response_model=None,
    )
    def trocar_forma_publico(
        public_id: str, pedido_id: str, payload: TrocaFormaIn
    ) -> dict[str, Any] | JSONResponse:
        try:
            troca = trocar_forma_pedido_publico(
                session_factory=session_factory,
                public_id=public_id,
                pedido_id=pedido_id,
                metodo_pagamento=payload.metodo_pagamento,
                momento_pagamento=payload.momento_pagamento,
                idempotency_key=payload.idempotency_key,
                troco_para=payload.troco_para,
                pagador=_pagador(payload.pagador),
            )
            return {
                "pedido_id": troca.pedido_id,
                "status": troca.pedido_status,
                "pagamento_id": troca.pagamento_id,
                "pagamento_status": troca.pagamento_status,
                "metodo_pagamento": troca.metodo.value,
                "momento_pagamento": troca.momento.value,
                "cobranca": _cobranca_out(troca.cobranca),
                "cobranca_erro": troca.cobranca_erro,
            }
        except LookupError:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"erro": "pedido_publico_indisponivel"},
            )
        except (ValueError, TypeError) as exc:
            return JSONResponse(status_code=400, content={"erro": str(exc)})
        except Exception:  # noqa: BLE001 - superficie publica
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"erro": "troca_forma_indisponivel"},
            )

    return router
