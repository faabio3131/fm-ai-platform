"""FastAPI factory para o frontend enterprise desacoplado da V1.

Mantém o ``build_http_app`` como autoridade das rotas já promovidas e adiciona
as fronteiras WEB-PARITY em certificação usando exatamente o mesmo engine,
session factory, secret store e runtime de sessão autenticada. A política CORS
local continua restrita a desenvolvimento/teste; ambientes comerciais permanecem
fail-closed para origens localhost.
"""

from __future__ import annotations

import logging
import os
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DisconnectionError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from application.commercial_access import AplicacaoAcessoComercialV1
from application.commercial_billing import BillingProviderAdapterRegistryV1
from application.legal_acceptance import AplicacaoAceiteJuridicoV1
from core.comercial.billing_config import BillingEnvironment
from core.runtime import build_engine, load_runtime_settings
from core.runtime.config import RuntimeEnvironment, RuntimeSettings
from core.seguranca.erros import ErroSeguranca
from core.seguranca.segredos import ReferenceSecretStore
from http_api.admin_assistente_atendimento import (
    build_admin_assistente_atendimento_router,
)
from http_api.admin_auditoria import build_admin_auditoria_router
from http_api.admin_backoffice import build_admin_backoffice_router
from http_api.admin_comercial import build_admin_comercial_router
from http_api.admin_configuracao import build_admin_configuracao_router
from http_api.admin_dashboard import build_admin_dashboard_router
from http_api.admin_empresa import build_admin_empresa_router
from http_api.admin_fiscal import build_admin_fiscal_router
from http_api.admin_impressao import build_admin_impressao_router
from http_api.admin_integracoes import build_admin_integracoes_router
from http_api.admin_notificacoes import build_admin_notificacoes_router
from http_api.admin_usuarios import build_admin_usuarios_router
from http_api.ai_finops import build_ai_finops_router
from http_api.app import build_http_app
from http_api.auth import AuthSessionRuntime
from http_api.caixa import build_caixa_router
from http_api.campanhas_web import build_campanhas_web_router
from http_api.cardapio_publico import build_cardapio_publico_router
from http_api.central_pedidos import build_central_pedidos_router
from http_api.commercial_access import build_commercial_access_router
from http_api.crm import build_crm_router
from http_api.delivery import build_delivery_router
from http_api.entrega import build_entrega_router
from http_api.fmcc_billing_control import build_fmcc_billing_control_router
from http_api.fmcc_commercial_control import build_fmcc_commercial_control_router
from http_api.fmcc_platform_integrations import (
    build_fmcc_platform_integrations_router,
)
from http_api.garcom_web import build_garcom_web_router
from http_api.gerente_ia_web import build_gerente_ia_web_router
from http_api.legal_acceptance import (
    build_legal_acceptance_router,
    legal_acceptance_enforced,
)
from http_api.marketplaces_web import build_marketplaces_web_router
from http_api.operational_auth import obter_identidade_operacional
from http_api.pagamentos_web import build_pagamentos_web_router
from http_api.public_legal import build_public_legal_router
from http_api.public_signup import VerificationDispatcher, build_public_signup_router
from infra.comercial.cakto_kordena import CaktoKordenaBillingProvider
from infra.comercial.mercado_pago_subscriptions import (
    MercadoPagoSubscriptionsBillingProvider,
)
from infra.comercial.transactional_email import (
    build_password_recovery_dispatcher_from_env,
    build_verification_dispatcher_from_env,
)
from infra.fiscal.nfcore_bridge_runtime import create_nfcore_fiscal_gateway
from infra.legacy_product_scope import reconciliar_lojas_legadas_unidades_admin
from infra.seguranca.session_guard import build_session_factory

_LOGGER = logging.getLogger(__name__)


DEV_FRONTEND_ORIGINS: tuple[str, ...] = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)

FRONTEND_CORS_HEADERS: tuple[str, ...] = (
    "Authorization",
    "Content-Type",
    "X-Tenant-ID",
    "X-Unit-ID",
    "Idempotency-Key",
    "X-Correlation-ID",
)

FRONTEND_CORS_METHODS: tuple[str, ...] = (
    "GET",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "OPTIONS",
)


def _configure_frontend_cors(
    app: FastAPI,
    *,
    settings: RuntimeSettings,
) -> FastAPI:
    """Adiciona CORS local somente fora de staging/production."""

    if settings.commercial:
        return app

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(DEV_FRONTEND_ORIGINS),
        allow_credentials=True,
        allow_methods=list(FRONTEND_CORS_METHODS),
        allow_headers=list(FRONTEND_CORS_HEADERS),
    )
    return app


def build_frontend_http_app(
    *,
    settings: RuntimeSettings | None = None,
    fiscal_operations_gateway_factory: Any | None = None,
    public_signup_enabled: bool | None = None,
    signup_verification_dispatcher: VerificationDispatcher | None = None,
    signup_credential_secret_reference: str = "env:FM_AI_SIGNUP_SECRET_KEY",
    commercial_access_gate_enabled: bool | None = None,
    **kwargs: Any,
) -> FastAPI:
    """Constrói o HTTP ingress canônico + fronteiras WEB-PARITY para Next.js."""

    resolved_settings = settings or load_runtime_settings()

    engine = kwargs.get("engine") or build_engine(resolved_settings)
    session_factory = kwargs.get("session_factory") or build_session_factory(
        engine=engine,
        commercial=resolved_settings.commercial,
    )

    with session_factory() as session, session.begin():
        reconciliar_lojas_legadas_unidades_admin(session)
    secret_store = kwargs.get("secret_store") or ReferenceSecretStore()
    auth_runtime = kwargs.get("auth_runtime") or AuthSessionRuntime(
        session_factory=session_factory,
        secret_store=secret_store,
    )

    # Enabled only by platform infrastructure, never implicitly from HTTP claims.
    # If unset, keep legacy fail-closed semantics for fiscal event routes.
    if (
        fiscal_operations_gateway_factory is None
        and os.getenv("FM_AI_NFCORE_BRIDGE_ENABLED", "").strip().lower()
        in {"1", "true", "yes"}
    ):
        fiscal_operations_gateway_factory = create_nfcore_fiscal_gateway

    billing_adapter_registry = kwargs.get(
        "commercial_billing_adapter_registry"
    ) or BillingProviderAdapterRegistryV1(
        (
            MercadoPagoSubscriptionsBillingProvider(
                default_back_url=os.getenv(
                    "FM_AI_PUBLIC_WEB_BASE_URL",
                    "",
                ).strip()
                or None,
            ),
            CaktoKordenaBillingProvider(),
        )
    )

    kwargs["engine"] = engine
    kwargs["session_factory"] = session_factory
    kwargs["secret_store"] = secret_store
    kwargs["auth_runtime"] = auth_runtime
    kwargs["commercial_billing_adapter_registry"] = billing_adapter_registry

    app = build_http_app(settings=resolved_settings, **kwargs)
    gate_enabled = (
        resolved_settings.commercial_access_gate_enabled
        if commercial_access_gate_enabled is None
        else commercial_access_gate_enabled
    )
    commercial_access_app = AplicacaoAcessoComercialV1(
        session_factory,
        enforcement_enabled=gate_enabled,
    )
    signup_enabled = (
        resolved_settings.public_signup_enabled
        if public_signup_enabled is None
        else public_signup_enabled
    )
    verification_dispatcher = signup_verification_dispatcher
    if signup_enabled and verification_dispatcher is None:
        try:
            verification_dispatcher = build_verification_dispatcher_from_env(
                secret_store=secret_store
            )
        except RuntimeError as exc:
            if str(exc) != "transactional_email_runtime_not_configured":
                raise

    legal_acceptance_app = AplicacaoAceiteJuridicoV1(session_factory)
    # Desligado por padrão: só liga (FM_LEGAL_ACCEPTANCE_ENFORCEMENT=1) depois
    # que os textos forem revisados por advogado e publicados.
    legal_gate_enabled = legal_acceptance_enforced()

    @app.middleware("http")
    async def legal_acceptance_gate(request: Request, call_next):
        # Quem administra a conta aceita os documentos jurídicos vigentes
        # antes de usar a operação. Vale só para sessão web: integrações por
        # credencial técnica não representam uma pessoa aceitando termos.
        if not legal_gate_enabled or not request.url.path.startswith("/v1/"):
            return await call_next(request)
        if request.url.path.startswith(
            (
                "/v1/auth",
                "/v1/public",
                "/v1/legal",
                "/v1/commercial",
                "/v1/admin/commercial",
                "/v1/control-plane",
            )
        ):
            return await call_next(request)
        try:
            identidade = auth_runtime.resolver_identidade(request)
            if identidade is None:
                return await call_next(request)
            situacao = legal_acceptance_app.situacao(identidade)
        except ErroSeguranca:
            return await call_next(request)
        except (
            OperationalError,
            InterfaceError,
            DisconnectionError,
            SQLAlchemyTimeoutError,
        ) as exc:
            correlation_id = uuid4().hex
            _LOGGER.error(
                "legal_gate.database_unavailable correlation_id=%s error_type=%s",
                correlation_id,
                type(exc).__name__,
            )
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "erro": "legal_gate.database_temporarily_unavailable",
                    "correlation_id": correlation_id,
                },
                headers={
                    "Retry-After": "1",
                    "X-Correlation-ID": correlation_id,
                },
            )
        if situacao.blocked:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={
                    "erro": "legal_acceptance_required",
                    "pending": [
                        documento.document_type.value
                        for documento in situacao.pending
                    ],
                },
            )
        return await call_next(request)

    @app.middleware("http")
    async def commercial_access_gate(request: Request, call_next):
        if not gate_enabled or not request.url.path.startswith("/v1/"):
            return await call_next(request)
        if request.url.path.startswith(
            (
                "/v1/auth",
                "/v1/public",
                "/v1/commercial",
                "/v1/admin/commercial",
                "/v1/control-plane/fmcc",
            )
        ):
            return await call_next(request)
        try:
            with session_factory() as session:
                resolved = obter_identidade_operacional(
                    request,
                    session,
                    auth_runtime=auth_runtime,
                )
            access = commercial_access_app.avaliar(
                tenant_id=resolved.identidade.tenant_id
            )
        except ErroSeguranca:
            # A própria rota permanece autoridade da resposta de autenticação.
            return await call_next(request)
        except (
            OperationalError,
            InterfaceError,
            DisconnectionError,
            SQLAlchemyTimeoutError,
        ) as exc:
            # O erro ocorre ANTES da rota: a proteção comercial nunca deve
            # transformar indisponibilidade do banco em 500 sem rastreio.
            correlation_id = uuid4().hex
            _LOGGER.error(
                "commercial_gate.database_unavailable correlation_id=%s error_type=%s",
                correlation_id,
                type(exc).__name__,
            )
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "erro": "commercial_gate.database_temporarily_unavailable",
                    "correlation_id": correlation_id,
                },
                headers={
                    "Retry-After": "1",
                    "X-Correlation-ID": correlation_id,
                },
            )
        if not access.operational_allowed:
            return JSONResponse(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                content={
                    "erro": "commercial_access_restricted",
                    "access_mode": (
                        access.access_mode.value
                        if access.access_mode is not None
                        else "blocked"
                    ),
                    "reason": access.reason,
                    "revision": access.revision,
                },
            )
        # A autorização comercial já foi verificada. Reaproveitar a
        # identidade apenas no mesmo request (nunca entre requests).
        request.state._fm_commercial_authorized_identity = (
            auth_runtime,
            resolved,
        )
        return await call_next(request)

    app.include_router(
        build_fmcc_commercial_control_router(
            session_factory=session_factory,
            control_plane_token=resolved_settings.fmcc_control_plane_token,
        )
    )
    app.include_router(
        build_fmcc_billing_control_router(
            session_factory=session_factory,
            control_plane_token=resolved_settings.fmcc_control_plane_token,
            adapter_registry=billing_adapter_registry,
            secret_store=secret_store,
        )
    )
    app.include_router(
        build_fmcc_platform_integrations_router(
            session_factory=session_factory,
            control_plane_token=resolved_settings.fmcc_control_plane_token,
        )
    )
    app.include_router(
        build_commercial_access_router(
            session_factory=session_factory,
            auth_runtime=auth_runtime,
            enforcement_enabled=gate_enabled,
            billing_adapter_registry=billing_adapter_registry,
            billing_secret_store=secret_store,
            billing_environment=(
                BillingEnvironment.PRODUCTION
                if resolved_settings.environment is RuntimeEnvironment.PRODUCTION
                else BillingEnvironment.SANDBOX
            ),
        )
    )
    app.include_router(build_public_legal_router())
    app.include_router(
        build_legal_acceptance_router(
            session_factory=session_factory,
            auth_runtime=auth_runtime,
            enforced=legal_gate_enabled,
        )
    )
    app.include_router(
        build_public_signup_router(
            session_factory=session_factory,
            secret_store=secret_store,
            enabled=signup_enabled,
            verification_dispatcher=verification_dispatcher,
            credential_secret_reference=signup_credential_secret_reference,
            google_oauth_client_id=resolved_settings.google_oauth_client_id,
        )
    )
    for router_builder in (
        build_admin_auditoria_router,
        build_admin_backoffice_router,
        build_admin_configuracao_router,
        build_admin_impressao_router,
        build_admin_integracoes_router,
        build_admin_notificacoes_router,
        build_admin_assistente_atendimento_router,
        build_admin_dashboard_router,
        build_admin_empresa_router,
        build_admin_usuarios_router,
        build_ai_finops_router,
        build_cardapio_publico_router,
        build_campanhas_web_router,
        build_caixa_router,
        build_central_pedidos_router,
        build_crm_router,
        build_delivery_router,
        build_entrega_router,
    ):
        app.include_router(
            router_builder(
                session_factory=session_factory,
                auth_runtime=auth_runtime,
            )
        )
    app.include_router(
        build_admin_comercial_router(
            session_factory=session_factory,
            auth_runtime=auth_runtime,
            billing_adapter_registry=billing_adapter_registry,
            billing_secret_store=secret_store,
            purchase_access_dispatcher=build_password_recovery_dispatcher_from_env(
                secret_store=secret_store,
                required=False,
            ),
        )
    )
    app.include_router(
        build_admin_fiscal_router(
            session_factory=session_factory,
            auth_runtime=auth_runtime,
            operations_gateway_factory=fiscal_operations_gateway_factory,
        )
    )
    app.include_router(
        build_marketplaces_web_router(
            session_factory=session_factory,
            auth_runtime=auth_runtime,
        )
    )
    app.include_router(
        build_garcom_web_router(
            session_factory=session_factory,
            auth_runtime=auth_runtime,
        )
    )
    app.include_router(
        build_gerente_ia_web_router(
            session_factory=session_factory,
            auth_runtime=auth_runtime,
            # Runtime provider credentials are vault-backed on the active UoW.
            # ReferenceSecretStore remains for session/env references only.
            secret_store=None,
        )
    )
    app.include_router(
        build_pagamentos_web_router(
            session_factory=session_factory,
            auth_runtime=auth_runtime,
            secret_store=secret_store,
        )
    )
    return _configure_frontend_cors(app, settings=resolved_settings)
