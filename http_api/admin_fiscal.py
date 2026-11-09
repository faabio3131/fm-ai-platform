"""Functional administrative fiscal Web boundary for WP-031J.

Read models come directly from the canonical fiscal/procurement/financial authorities.
No fiscal state or secret material is duplicated here.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.pagamentos.modelos_orm import ObrigacaoCompraFiscalORM
from core.seguranca.erros import CredenciaisInvalidas, ErroSeguranca
from core.seguranca.permissoes import Permissao
from http_api.auth import AuthSessionRuntime
from infra.fiscal.modelos_orm import (
    FiscalArchiveORM,
    FiscalDocumentProjectionORM,
    FiscalInboundDocumentORM,
    FiscalIntakeCaptureORM,
    FiscalManifestationORM,
    FiscalOutboxORM,
    FiscalProductBindingORM,
)
from infra.fiscal.perfis_sqlalchemy import (
    FiscalIssuerProfileStoreSQLAlchemy,
    FiscalProductProfileStoreSQLAlchemy,
    FiscalProfileConflictError,
    FiscalProfileNotFoundError,
    FiscalProfileOverlapError,
)
from infra.integracoes.modelos_orm import ServicoExternoConfigORM
from infra.legacy_product_scope import ErroEscopoLojaLegada, listar_produtos_legados
from infra.procurement.modelos_orm import PedidoCompraORM, RecebimentoCompraORM
from kordena_fiscal.domain import (
    BrazilianJurisdiction,
    CestCode,
    CnaeCode,
    Cnpj,
    ElectronicInvoiceModel,
    ExecutionScope,
    FiscalAddress,
    FiscalDomainError,
    FiscalEnvironment,
    FiscalProfile,
    FiscalProductProfile,
    FiscalUnitCode,
    Gtin,
    MunicipalRegistration,
    NcmCode,
    ProductOrigin,
    StateRegistration,
    TaxClassificationHints,
    TaxRegimeCode,
)
from kordena_fiscal.operations import (
    CancellationRequest,
    FiscalOperationsClient,
    FiscalOperationsGateway,
    InutilizationRequest,
)
from kordena_fiscal.xml import NfeAccessKey

SessionFactory = Callable[[], Session]
FiscalOperationsGatewayFactory = Callable[[Session], FiscalOperationsGateway]



class FiscalIssuerAddressIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    street: str = Field(min_length=1, max_length=120)
    number: str = Field(min_length=1, max_length=60)
    district: str = Field(min_length=1, max_length=60)
    municipality_name: str = Field(min_length=1, max_length=60)
    municipality_ibge_code: str = Field(min_length=7, max_length=7)
    state_code: str = Field(min_length=2, max_length=2)
    postal_code: str = Field(min_length=8, max_length=16)
    complement: str | None = Field(default=None, max_length=60)


class FiscalIssuerProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: str = "homologation"
    cnpj: str = Field(min_length=14, max_length=32)
    legal_name: str = Field(min_length=1, max_length=120)
    trade_name: str | None = Field(default=None, max_length=120)
    tax_regime: int = Field(ge=1, le=4)
    state_registration_number: str | None = Field(default=None, max_length=32)
    state_registration_exempt: bool = False
    municipal_registration: str | None = Field(default=None, max_length=32)
    primary_cnae: str = Field(min_length=7, max_length=16)
    address: FiscalIssuerAddressIn


def _issuer_snapshot(profile: FiscalProfile) -> dict[str, Any]:
    address = profile.address
    return {
        "tenant_id": profile.scope.tenant_id,
        "unit_id": profile.scope.unit_id,
        "environment": profile.scope.environment.value,
        "profile_id": profile.profile_id,
        "version": profile.version,
        "cnpj": profile.cnpj.value,
        "legal_name": profile.legal_name,
        "trade_name": profile.trade_name,
        "tax_regime": int(profile.tax_regime),
        "state_registration_number": profile.state_registration.number,
        "state_registration_exempt": profile.state_registration.exempt,
        "municipal_registration": (
            profile.municipal_registration.number
            if profile.municipal_registration else None
        ),
        "primary_cnae": profile.primary_cnae.value,
        "address": {
            "street": address.street,
            "number": address.number,
            "district": address.district,
            "municipality_name": address.municipality_name,
            "municipality_ibge_code": address.jurisdiction.municipality_ibge_code,
            "state_code": address.jurisdiction.state_code,
            "postal_code": address.postal_code,
            "complement": address.complement,
        },
        "effective_from": _dt(profile.effective_from),
        "effective_to": _dt(profile.effective_to),
    }


def _issuer_profile_from_input(
    payload: FiscalIssuerProfileIn,
    scope: ExecutionScope,
    *,
    profile_id: str | None = None,
    version: int = 1,
) -> FiscalProfile:
    address = payload.address
    return FiscalProfile(
        profile_id=profile_id or f"issuer-{uuid4().hex}",
        scope=scope,
        cnpj=Cnpj(payload.cnpj),
        legal_name=payload.legal_name,
        trade_name=payload.trade_name,
        tax_regime=TaxRegimeCode(payload.tax_regime),
        state_registration=StateRegistration(
            state_code=address.state_code,
            number=payload.state_registration_number,
            exempt=payload.state_registration_exempt,
        ),
        municipal_registration=(
            MunicipalRegistration(payload.municipal_registration)
            if payload.municipal_registration else None
        ),
        primary_cnae=CnaeCode(payload.primary_cnae),
        address=FiscalAddress(
            street=address.street,
            number=address.number,
            district=address.district,
            municipality_name=address.municipality_name,
            jurisdiction=BrazilianJurisdiction(
                state_code=address.state_code,
                municipality_ibge_code=address.municipality_ibge_code,
            ),
            postal_code=address.postal_code,
            complement=address.complement,
        ),
        effective_from=datetime.now(timezone.utc),
        version=version,
    )


class FiscalIssuerRevisionIn(FiscalIssuerProfileIn):
    expected_version: int = Field(ge=1)



class FiscalProductProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: str = "homologation"
    commercial_code: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=1, max_length=120)
    ncm: str = Field(min_length=8, max_length=12)
    cest: str | None = Field(default=None, max_length=12)
    commercial_unit: str = Field(min_length=1, max_length=6)
    taxable_unit: str = Field(min_length=1, max_length=6)
    origin: int = Field(ge=0, le=8)
    gtin: str | None = Field(default=None, max_length=18)
    fiscal_benefit_code: str | None = Field(default=None, max_length=32)
    ibs_cbs_classification_code: str | None = Field(default=None, max_length=32)


class FiscalProductRevisionIn(FiscalProductProfileIn):
    expected_version: int = Field(ge=1)


def _product_snapshot(profile: FiscalProductProfile) -> dict[str, Any]:
    return {
        "tenant_id": profile.scope.tenant_id,
        "unit_id": profile.scope.unit_id,
        "environment": profile.scope.environment.value,
        "profile_id": profile.profile_id,
        "product_id": profile.product_id,
        "version": profile.version,
        "commercial_code": profile.commercial_code,
        "description": profile.description,
        "ncm": profile.ncm.value,
        "cest": profile.cest.value if profile.cest is not None else None,
        "commercial_unit": profile.commercial_unit.value,
        "taxable_unit": profile.taxable_unit.value,
        "origin": int(profile.origin),
        "gtin": profile.gtin.value if profile.gtin is not None else None,
        "fiscal_benefit_code": profile.hints.fiscal_benefit_code,
        "ibs_cbs_classification_code": profile.hints.ibs_cbs_classification_code,
        "effective_from": _dt(profile.effective_from),
        "effective_to": _dt(profile.effective_to),
    }


def _product_profile_from_input(
    payload: FiscalProductProfileIn,
    scope: ExecutionScope,
    *,
    product_id: str,
    profile_id: str | None = None,
    version: int = 1,
) -> FiscalProductProfile:
    return FiscalProductProfile(
        profile_id=profile_id or f"fproduct-{uuid4().hex}",
        product_id=product_id,
        scope=scope,
        commercial_code=payload.commercial_code,
        description=payload.description,
        ncm=NcmCode(payload.ncm),
        cest=CestCode(payload.cest) if payload.cest else None,
        commercial_unit=FiscalUnitCode(payload.commercial_unit),
        taxable_unit=FiscalUnitCode(payload.taxable_unit),
        origin=ProductOrigin(payload.origin),
        gtin=Gtin(payload.gtin) if payload.gtin else Gtin("SEM GTIN"),
        hints=TaxClassificationHints(
            fiscal_benefit_code=payload.fiscal_benefit_code,
            ibs_cbs_classification_code=payload.ibs_cbs_classification_code,
        ),
        effective_from=datetime.now(timezone.utc),
        version=version,
    )


def _canonical_product_row(
    session: Session,
    *,
    tenant_id: str,
    unit_id: str,
    product_id: str,
) -> dict[str, str]:
    """Never accept an external product id as evidence of tenant/unit ownership."""
    if not product_id.isascii() or not product_id.isdecimal():
        raise ValueError("fiscal.produto_id_invalido")
    numeric_id = int(product_id)
    if numeric_id < 1 or str(numeric_id) != product_id:
        raise ValueError("fiscal.produto_id_invalido")
    try:
        rows = listar_produtos_legados(
            session,
            tenant_id=tenant_id,
            unidade_id=unit_id,
            produto_ids=(numeric_id,),
        )
    except ErroEscopoLojaLegada as exc:
        raise FiscalProfileNotFoundError("fiscal.produto_nao_encontrado") from exc
    if len(rows) != 1:
        raise FiscalProfileNotFoundError("fiscal.produto_nao_encontrado")
    mapping = rows[0]._mapping
    return {
        "product_id": str(mapping["id"]),
        "name": str(mapping.get("nome") or ""),
    }


class FiscalCancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: str = "homologation"
    authorization_protocol: str = Field(min_length=1, max_length=512)
    justification: str = Field(min_length=15, max_length=255)


class FiscalInutilizationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: str = "homologation"
    model: int
    series: int
    first_number: int
    last_number: int
    justification: str = Field(min_length=15, max_length=255)


def _erro(http_status: int, codigo: str) -> JSONResponse:
    return JSONResponse(status_code=http_status, content={"erro": codigo})


def _tratar_erro(exc: Exception) -> JSONResponse:
    if isinstance(exc, CredenciaisInvalidas):
        return _erro(status.HTTP_401_UNAUTHORIZED, "credenciais_invalidas")
    if isinstance(exc, (ErroSeguranca, PermissionError)):
        return _erro(
            status.HTTP_403_FORBIDDEN,
            str(getattr(exc, "codigo", str(exc) or "seguranca.permissao_insuficiente")),
        )
    if isinstance(exc, FiscalProfileNotFoundError):
        return _erro(status.HTTP_404_NOT_FOUND, "fiscal.perfil_nao_encontrado")
    if isinstance(exc, (FiscalProfileOverlapError, FiscalProfileConflictError)):
        return _erro(status.HTTP_409_CONFLICT, "fiscal.perfil_ja_cadastrado")
    if isinstance(exc, (ValueError, TypeError, FiscalDomainError)):
        return _erro(status.HTTP_400_BAD_REQUEST, str(exc) or "fiscal.parametro_invalido")
    return _erro(status.HTTP_503_SERVICE_UNAVAILABLE, "fiscal.web_indisponivel")


def _environment(value: str) -> FiscalEnvironment:
    normalized = value.strip().casefold()
    aliases = {
        "homologation": FiscalEnvironment.HOMOLOGATION,
        "homologacao": FiscalEnvironment.HOMOLOGATION,
        "production": FiscalEnvironment.PRODUCTION,
        "producao": FiscalEnvironment.PRODUCTION,
    }
    try:
        return aliases[normalized]
    except KeyError as exc:
        raise ValueError("fiscal.ambiente_invalido") from exc


def _dt(value: object | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        return str(value)
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _identity(
    request: Request,
    auth_runtime: AuthSessionRuntime,
    *,
    permission: Permissao,
    require_step_up: bool = True,
):
    identidade = auth_runtime.resolver_identidade(request)
    if identidade is None:
        raise CredenciaisInvalidas("credenciais invalidas")
    if Permissao.ADMIN_ACESSAR not in identidade.permissoes:
        raise PermissionError("seguranca.admin_acesso_exigido")
    if permission not in identidade.permissoes:
        raise PermissionError(f"seguranca.permissao_exigida:{permission.value}")
    if require_step_up:
        _, elevated, _ = auth_runtime.admin_status(request)
        if not elevated:
            raise PermissionError("seguranca.admin_step_up_exigido")
    return identidade


def _scope_filters(model: Any, identidade: Any, environment: FiscalEnvironment) -> tuple[Any, ...]:
    tenant_column = model.tenant_id
    unit_column = getattr(model, "unit_id", getattr(model, "unidade_id", None))
    if unit_column is None:
        raise RuntimeError("fiscal model without unit scope")
    filters: list[Any] = [
        tenant_column == identidade.tenant_id,
        unit_column == identidade.unidade_id,
    ]
    if hasattr(model, "environment"):
        filters.append(model.environment == environment.value)
    return tuple(filters)


def build_admin_fiscal_router(
    *,
    session_factory: SessionFactory,
    auth_runtime: AuthSessionRuntime,
    operations_gateway_factory: FiscalOperationsGatewayFactory | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/v1/admin/fiscal", tags=["admin-fiscal"])


    @router.get("/products/fiscal-catalog", response_model=None)
    def fiscal_product_catalog(
        request: Request,
        environment: Annotated[str, Query()] = "homologation",
        search: Annotated[str, Query(max_length=120)] = "",
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any] | JSONResponse:
        """Paginated product catalog with active classification status."""
        try:
            identidade = _identity(
                request, auth_runtime, permission=Permissao.FISCAL_VISUALIZAR
            )
            env = _environment(environment)
            with session_factory() as session:
                try:
                    rows = listar_produtos_legados(
                        session,
                        tenant_id=identidade.tenant_id,
                        unidade_id=identidade.unidade_id,
                    )
                except ErroEscopoLojaLegada:
                    return {
                        "available": False,
                        "environment": env.value,
                        "total": 0,
                        "offset": offset,
                        "limit": limit,
                        "items": [],
                    }
                now = datetime.now(timezone.utc)
                bindings = session.scalars(
                    select(FiscalProductBindingORM).where(
                        *_scope_filters(FiscalProductBindingORM, identidade, env),
                        FiscalProductBindingORM.valid_from <= now,
                    )
                ).all()
                versions: dict[str, int] = {}
                for row in bindings:
                    valid_until = row.valid_until
                    if valid_until is not None:
                        if valid_until.tzinfo is None:
                            valid_until = valid_until.replace(tzinfo=timezone.utc)
                        if valid_until <= now:
                            continue
                    versions[row.product_id] = max(
                        row.profile_version, versions.get(row.product_id, 0)
                    )
                term = search.strip().casefold()
                catalog = [
                    {
                        "product_id": str(row._mapping["id"]),
                        "name": str(row._mapping.get("nome") or ""),
                        "classified": str(row._mapping["id"]) in versions,
                        "version": versions.get(str(row._mapping["id"])),
                    }
                    for row in rows
                    if not term
                    or term in str(row._mapping["id"]).casefold()
                    or term in str(row._mapping.get("nome") or "").casefold()
                ]
            return {
                "available": True,
                "environment": env.value,
                "total": len(catalog),
                "offset": offset,
                "limit": limit,
                "items": catalog[offset : offset + limit],
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)

    @router.get("/products/{product_id}/fiscal-profile", response_model=None)
    def get_product_fiscal_profile(
        product_id: str,
        request: Request,
        environment: Annotated[str, Query()] = "homologation",
    ) -> dict[str, Any] | JSONResponse:
        try:
            identidade = _identity(
                request, auth_runtime, permission=Permissao.FISCAL_VISUALIZAR
            )
            env = _environment(environment)
            with session_factory() as session:
                product = _canonical_product_row(
                    session,
                    tenant_id=identidade.tenant_id,
                    unit_id=identidade.unidade_id,
                    product_id=product_id,
                )
            scope = ExecutionScope(
                tenant_id=identidade.tenant_id,
                unit_id=identidade.unidade_id,
                environment=env,
                correlation_id=uuid4().hex,
            )
            try:
                profile = FiscalProductProfileStoreSQLAlchemy(
                    session_factory
                ).resolve(
                    scope=scope, product_id=product_id, issued_at=datetime.now(timezone.utc)
                )
            except FiscalProfileNotFoundError:
                return {
                    "configured": False,
                    "product": product,
                    "environment": env.value,
                    "profile": None,
                }
            return {
                "configured": True,
                "product": product,
                "environment": env.value,
                "profile": _product_snapshot(profile),
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)

    @router.post(
        "/products/{product_id}/fiscal-profile",
        response_model=None,
        status_code=status.HTTP_201_CREATED,
    )
    def register_product_fiscal_profile(
        product_id: str,
        request: Request,
        payload: FiscalProductProfileIn,
    ) -> dict[str, Any] | JSONResponse:
        try:
            identidade = _identity(
                request, auth_runtime, permission=Permissao.FISCAL_CONFIGURAR
            )
            env = _environment(payload.environment)
            with session_factory() as session:
                product = _canonical_product_row(
                    session,
                    tenant_id=identidade.tenant_id,
                    unit_id=identidade.unidade_id,
                    product_id=product_id,
                )
            scope = ExecutionScope(
                tenant_id=identidade.tenant_id,
                unit_id=identidade.unidade_id,
                environment=env,
                correlation_id=uuid4().hex,
            )
            profile = _product_profile_from_input(
                payload, scope, product_id=product_id
            )
            stored = FiscalProductProfileStoreSQLAlchemy(
                session_factory
            ).save(profile)
            return {
                "configured": True,
                "product": product,
                "environment": env.value,
                "profile": _product_snapshot(stored),
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)

    @router.post(
        "/products/{product_id}/fiscal-profile/revisions",
        response_model=None,
        status_code=status.HTTP_201_CREATED,
    )
    def revise_product_fiscal_profile(
        product_id: str,
        request: Request,
        payload: FiscalProductRevisionIn,
    ) -> dict[str, Any] | JSONResponse:
        try:
            identidade = _identity(
                request, auth_runtime, permission=Permissao.FISCAL_CONFIGURAR
            )
            env = _environment(payload.environment)
            with session_factory() as session:
                product = _canonical_product_row(
                    session,
                    tenant_id=identidade.tenant_id,
                    unit_id=identidade.unidade_id,
                    product_id=product_id,
                )
            scope = ExecutionScope(
                tenant_id=identidade.tenant_id,
                unit_id=identidade.unidade_id,
                environment=env,
                correlation_id=uuid4().hex,
            )
            store = FiscalProductProfileStoreSQLAlchemy(session_factory)
            current = store.resolve(
                scope=scope, product_id=product_id, issued_at=datetime.now(timezone.utc)
            )
            if current.version != payload.expected_version:
                raise FiscalProfileConflictError(
                    "product fiscal profile revision is stale"
                )
            candidate = _product_profile_from_input(
                payload,
                scope,
                product_id=product_id,
                profile_id=current.profile_id,
                version=current.version + 1,
            )
            stored = store.revise(candidate, expected_version=payload.expected_version)
            return {
                "configured": True,
                "product": product,
                "environment": env.value,
                "profile": _product_snapshot(stored),
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)

    @router.get("/issuer-profile", response_model=None)
    def get_issuer_profile(
        request: Request,
        environment: Annotated[str, Query()] = "homologation",
    ) -> dict[str, Any] | JSONResponse:
        """Read the active issuer identity for the signed tenant/unit and environment."""
        try:
            identidade = _identity(
                request, auth_runtime, permission=Permissao.FISCAL_VISUALIZAR
            )
            env = _environment(environment)
            scope = ExecutionScope(
                tenant_id=identidade.tenant_id,
                unit_id=identidade.unidade_id,
                environment=env,
                correlation_id=uuid4().hex,
            )
            try:
                profile = FiscalIssuerProfileStoreSQLAlchemy(
                    session_factory
                ).resolve(scope=scope, issued_at=datetime.now(timezone.utc))
            except FiscalProfileNotFoundError:
                return {
                    "configured": False,
                    "tenant_id": identidade.tenant_id,
                    "unit_id": identidade.unidade_id,
                    "environment": env.value,
                    "profile": None,
                }
            return {
                "configured": True,
                "tenant_id": identidade.tenant_id,
                "unit_id": identidade.unidade_id,
                "environment": env.value,
                "profile": _issuer_snapshot(profile),
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)

    @router.post(
        "/issuer-profile", response_model=None, status_code=status.HTTP_201_CREATED
    )
    def register_issuer_profile(
        request: Request,
        payload: FiscalIssuerProfileIn,
    ) -> dict[str, Any] | JSONResponse:
        """Initial issuer registration; versions cannot be overwritten or forged."""
        try:
            identidade = _identity(
                request, auth_runtime, permission=Permissao.FISCAL_CONFIGURAR
            )
            env = _environment(payload.environment)
            scope = ExecutionScope(
                tenant_id=identidade.tenant_id,
                unit_id=identidade.unidade_id,
                environment=env,
                correlation_id=uuid4().hex,
            )
            profile = _issuer_profile_from_input(payload, scope)
            stored = FiscalIssuerProfileStoreSQLAlchemy(
                session_factory
            ).save(profile)
            return {
                "configured": True,
                "tenant_id": identidade.tenant_id,
                "unit_id": identidade.unidade_id,
                "environment": env.value,
                "profile": _issuer_snapshot(stored),
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)


    @router.post(
        "/issuer-profile/revisions",
        response_model=None,
        status_code=status.HTTP_201_CREATED,
    )
    def revise_issuer_profile(
        request: Request, payload: FiscalIssuerRevisionIn
    ) -> dict[str, Any] | JSONResponse:
        """Replace the active issuer by appending a governed historical version."""
        try:
            identidade = _identity(
                request, auth_runtime, permission=Permissao.FISCAL_CONFIGURAR
            )
            env = _environment(payload.environment)
            scope = ExecutionScope(
                tenant_id=identidade.tenant_id,
                unit_id=identidade.unidade_id,
                environment=env,
                correlation_id=uuid4().hex,
            )
            store = FiscalIssuerProfileStoreSQLAlchemy(session_factory)
            current = store.resolve(
                scope=scope, issued_at=datetime.now(timezone.utc)
            )
            if current.version != payload.expected_version:
                raise FiscalProfileConflictError(
                    "issuer fiscal profile revision is stale"
                )
            candidate = _issuer_profile_from_input(
                payload,
                scope,
                profile_id=current.profile_id,
                version=current.version + 1,
            )
            stored = store.revise(candidate, expected_version=payload.expected_version)
            return {
                "configured": True,
                "tenant_id": identidade.tenant_id,
                "unit_id": identidade.unidade_id,
                "environment": env.value,
                "profile": _issuer_snapshot(stored),
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)

    @router.get("/workspace", response_model=None)
    def workspace(
        request: Request,
        environment: Annotated[str, Query()] = "homologation",
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> dict[str, Any] | JSONResponse:
        try:
            identidade = _identity(
                request,
                auth_runtime,
                permission=Permissao.FISCAL_VISUALIZAR,
            )
            env = _environment(environment)
            with session_factory() as session:
                projections = session.scalars(
                    select(FiscalDocumentProjectionORM)
                    .where(*_scope_filters(FiscalDocumentProjectionORM, identidade, env))
                    .order_by(FiscalDocumentProjectionORM.updated_at.desc())
                    .limit(limit)
                ).all()
                inbound = session.scalars(
                    select(FiscalInboundDocumentORM)
                    .where(*_scope_filters(FiscalInboundDocumentORM, identidade, env))
                    .order_by(FiscalInboundDocumentORM.discovered_at.desc())
                    .limit(limit)
                ).all()
                manifestations = session.scalars(
                    select(FiscalManifestationORM)
                    .where(*_scope_filters(FiscalManifestationORM, identidade, env))
                    .order_by(FiscalManifestationORM.occurred_at.desc())
                    .limit(limit)
                ).all()
                intake = session.scalars(
                    select(FiscalIntakeCaptureORM)
                    .where(*_scope_filters(FiscalIntakeCaptureORM, identidade, env))
                    .order_by(FiscalIntakeCaptureORM.updated_at.desc())
                    .limit(limit)
                ).all()
                orders = session.scalars(
                    select(PedidoCompraORM)
                    .where(*_scope_filters(PedidoCompraORM, identidade, env))
                    .order_by(PedidoCompraORM.atualizado_em.desc())
                    .limit(limit)
                ).all()
                receipts = session.scalars(
                    select(RecebimentoCompraORM)
                    .where(*_scope_filters(RecebimentoCompraORM, identidade, env))
                    .order_by(RecebimentoCompraORM.confirmado_em.desc())
                    .limit(limit)
                ).all()
                obligations = session.scalars(
                    select(ObrigacaoCompraFiscalORM)
                    .where(*_scope_filters(ObrigacaoCompraFiscalORM, identidade, env))
                    .order_by(ObrigacaoCompraFiscalORM.criado_em.desc())
                    .limit(limit)
                ).all()
                archive_count = session.scalar(
                    select(func.count())
                    .select_from(FiscalArchiveORM)
                    .where(*_scope_filters(FiscalArchiveORM, identidade, env))
                ) or 0
                integration = session.scalar(
                    select(ServicoExternoConfigORM).where(
                        ServicoExternoConfigORM.tenant_id == identidade.tenant_id,
                        ServicoExternoConfigORM.unidade_id == identidade.unidade_id,
                        ServicoExternoConfigORM.servico == "fiscal.documentos",
                    )
                )
                contingency = session.scalars(
                    select(FiscalOutboxORM)
                    .where(
                        *_scope_filters(FiscalOutboxORM, identidade, env),
                        FiscalOutboxORM.status.in_(
                            ("pending", "in_flight", "retry_wait", "dead_letter")
                        ),
                    )
                    .order_by(FiscalOutboxORM.available_at.desc())
                    .limit(limit)
                ).all()
                fiscal_product_ids = set(
                    session.scalars(
                        select(FiscalProductBindingORM.product_id).where(
                            *_scope_filters(
                                FiscalProductBindingORM,
                                identidade,
                                env,
                            )
                        )
                    ).all()
                )
                try:
                    catalog_rows = listar_produtos_legados(
                        session,
                        tenant_id=identidade.tenant_id,
                        unidade_id=identidade.unidade_id,
                    )
                    pending_products_available = True
                    pending_products = [
                        {
                            "product_id": str(row._mapping["id"]),
                            "name": str(row._mapping.get("nome") or ""),
                        }
                        for row in catalog_rows
                        if str(row._mapping["id"]) not in fiscal_product_ids
                    ]
                except ErroEscopoLojaLegada:
                    pending_products_available = False
                    pending_products = []

            return {
                "tenant_id": identidade.tenant_id,
                "unit_id": identidade.unidade_id,
                "environment": env.value,
                "summary": {
                    "outbound_documents": len(projections),
                    "inbound_documents": len(inbound),
                    "manifestations": len(manifestations),
                    "intake_captures": len(intake),
                    "purchase_orders": len(orders),
                    "receipts": len(receipts),
                    "financial_obligations": len(obligations),
                    "archive_entries": int(archive_count),
                    "contingency_entries": len(contingency),
                    "products_pending_fiscal": len(pending_products),
                },
                "outbound": [
                    {
                        "document_id": row.document_id,
                        "document_kind": row.document_kind,
                        "state": row.state,
                        "access_key": row.access_key,
                        "protocol_reference": row.protocol_reference,
                        "rejection_code": row.rejection_code,
                        "rejection_message": row.rejection_message,
                        "updated_at": _dt(row.updated_at),
                    }
                    for row in projections
                ],
                "inbound": [
                    {
                        "inbound_id": row.inbound_id,
                        "access_key": row.access_key,
                        "nsu": row.nsu,
                        "issuer_document": row.issuer_document,
                        "issuer_name": row.issuer_name,
                        "status": row.status,
                        "source": row.source,
                        "discovered_at": _dt(row.discovered_at),
                        "updated_at": _dt(row.updated_at),
                    }
                    for row in inbound
                ],
                "manifestations": [
                    {
                        "manifestation_id": row.manifestation_id,
                        "access_key": row.access_key,
                        "event_type": row.event_type,
                        "protocol_reference": row.protocol_reference,
                        "occurred_at": _dt(row.occurred_at),
                    }
                    for row in manifestations
                ],
                "intake": [
                    {
                        "capture_id": row.capture_id,
                        "source": row.source,
                        "authority": row.authority,
                        "status": row.status,
                        "media_type": row.media_type,
                        "last_error_code": row.last_error_code,
                        "captured_at": _dt(row.captured_at),
                        "updated_at": _dt(row.updated_at),
                    }
                    for row in intake
                ],
                "procurement": {
                    "orders": [
                        {
                            "pedido_id": row.pedido_id,
                            "fornecedor_id": row.fornecedor_id,
                            "status": row.status,
                            "updated_at": _dt(row.atualizado_em),
                        }
                        for row in orders
                    ],
                    "receipts": [
                        {
                            "recebimento_id": row.recebimento_id,
                            "pedido_id": row.pedido_id,
                            "inbound_id": row.inbound_id,
                            "access_key": row.chave_acesso,
                            "status": row.status,
                            "confirmed_at": _dt(row.confirmado_em),
                        }
                        for row in receipts
                    ],
                },
                "financial": [
                    {
                        "obrigacao_id": row.obrigacao_id,
                        "fornecedor_id": row.fornecedor_id,
                        "pedido_id": row.pedido_id,
                        "recebimento_id": row.recebimento_id,
                        "status": row.status,
                        "reconciliation": row.reconciliacao,
                        "original_value": str(row.valor_original),
                        "adjusted_value": str(row.valor_ajustado),
                        "balance": str(row.saldo),
                        "currency": row.moeda,
                        "created_at": _dt(row.criado_em),
                    }
                    for row in obligations
                ],
                "products_pending_fiscal": {
                    "available": pending_products_available,
                    "items": pending_products,
                },
                "contingency": [
                    {
                        "entry_id": row.entry_id,
                        "operation": row.operation,
                        "status": row.status,
                        "attempt_count": row.attempt_count,
                        "available_at": _dt(row.available_at),
                        "last_error": row.last_error,
                    }
                    for row in contingency
                ],
                "configuration": (
                    None
                    if integration is None
                    else {
                        "configuration_id": integration.configuracao_id,
                        "provider": integration.provedor,
                        "environment": integration.ambiente,
                        "enabled": integration.habilitada,
                        "homologated": integration.homologada,
                        "homologation_evidence_reference": integration.evidencia_homologacao_ref,
                        "version": integration.versao,
                        "credential_roles": sorted(
                            dict(integration.finalidades_credenciais).keys()
                        ),
                    }
                ),
                "capabilities": {
                    "configure": Permissao.FISCAL_CONFIGURAR in identidade.permissoes,
                    "certificate": Permissao.FISCAL_CERTIFICADO in identidade.permissoes,
                    "cancel": Permissao.FISCAL_CANCELAR in identidade.permissoes,
                    "inutilize": Permissao.FISCAL_INUTILIZAR in identidade.permissoes,
                    "manifest": Permissao.FISCAL_MANIFESTAR in identidade.permissoes,
                    "purchases_view": Permissao.FISCAL_COMPRAS_VISUALIZAR
                    in identidade.permissoes,
                    "purchases_receive": Permissao.FISCAL_COMPRAS_RECEBER
                    in identidade.permissoes,
                    "archive_view": Permissao.FISCAL_ARCHIVE_VISUALIZAR
                    in identidade.permissoes,
                },
            }
        except Exception as exc:  # noqa: BLE001 - HTTP boundary fail-closed
            return _tratar_erro(exc)

    @router.post("/documents/{access_key}/cancel", response_model=None)
    def cancel_document(
        access_key: str,
        payload: FiscalCancelIn,
        request: Request,
    ) -> dict[str, Any] | JSONResponse:
        try:
            identidade = _identity(
                request,
                auth_runtime,
                permission=Permissao.FISCAL_CANCELAR,
            )
            if operations_gateway_factory is None:
                return _erro(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "fiscal.gateway_nao_configurado",
                )
            env = _environment(payload.environment)
            scope = ExecutionScope(
                identidade.tenant_id,
                identidade.unidade_id,
                env,
                request.headers.get("x-correlation-id") or "admin_fiscal_cancel",
            )
            parsed_access_key = NfeAccessKey(access_key)
            with session_factory() as session:
                projection = session.scalar(
                    select(FiscalDocumentProjectionORM).where(
                        *_scope_filters(
                            FiscalDocumentProjectionORM,
                            identidade,
                            env,
                        ),
                        FiscalDocumentProjectionORM.access_key
                        == parsed_access_key.value,
                    )
                )
                if projection is None:
                    raise ValueError("fiscal.documento_nao_encontrado")
                if projection.state != "authorized":
                    raise ValueError("fiscal.cancelamento_estado_invalido")
                if projection.protocol_reference != payload.authorization_protocol.strip():
                    raise ValueError("fiscal.protocolo_autorizacao_divergente")
                operation = CancellationRequest.build(
                    scope=scope,
                    access_key=parsed_access_key,
                    authorization_protocol=payload.authorization_protocol,
                    justification=payload.justification,
                )
                result = FiscalOperationsClient(
                    operations_gateway_factory(session)
                ).cancel(operation)
            return {
                "status": result.status.value,
                "access_key": result.access_key.value,
                "request_id": result.request_id,
                "provider": result.provider.provider_name,
                "provider_request_id": result.provider_request_id,
                "event_protocol_reference": result.event_protocol_reference,
                "rejection_code": result.rejection_code,
                "rejection_message": result.rejection_message,
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)

    @router.post("/inutilizations", response_model=None)
    def inutilize_numbers(
        payload: FiscalInutilizationIn,
        request: Request,
    ) -> dict[str, Any] | JSONResponse:
        try:
            identidade = _identity(
                request,
                auth_runtime,
                permission=Permissao.FISCAL_INUTILIZAR,
            )
            if operations_gateway_factory is None:
                return _erro(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "fiscal.gateway_nao_configurado",
                )
            env = _environment(payload.environment)
            scope = __import__("kordena_fiscal.domain", fromlist=["ExecutionScope"]).ExecutionScope(
                identidade.tenant_id,
                identidade.unidade_id,
                env,
                request.headers.get("x-correlation-id") or "admin_fiscal_inutilize",
            )
            operation = InutilizationRequest.build(
                scope=scope,
                model=ElectronicInvoiceModel(payload.model),
                series=payload.series,
                first_number=payload.first_number,
                last_number=payload.last_number,
                justification=payload.justification,
            )
            with session_factory() as session:
                result = FiscalOperationsClient(
                    operations_gateway_factory(session)
                ).inutilize(operation)
            return {
                "status": result.status.value,
                "request_id": result.request_id,
                "provider": result.provider.provider_name,
                "provider_request_id": result.provider_request_id,
                "event_protocol_reference": result.event_protocol_reference,
                "rejection_code": result.rejection_code,
                "rejection_message": result.rejection_message,
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)

    @router.get("/archive", response_model=None)
    def archive(
        request: Request,
        environment: Annotated[str, Query()] = "homologation",
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> dict[str, Any] | JSONResponse:
        try:
            identidade = _identity(
                request,
                auth_runtime,
                permission=Permissao.FISCAL_ARCHIVE_VISUALIZAR,
            )
            env = _environment(environment)
            with session_factory() as session:
                rows = session.scalars(
                    select(FiscalArchiveORM)
                    .where(*_scope_filters(FiscalArchiveORM, identidade, env))
                    .order_by(FiscalArchiveORM.archived_at.desc())
                    .limit(limit)
                ).all()
            return {
                "environment": env.value,
                "entries": [
                    {
                        "entry_id": row.entry_id,
                        "document_reference": row.document_reference,
                        "kind": row.kind,
                        "content_sha256": row.content_sha256,
                        "media_type": row.media_type,
                        "archived_at": _dt(row.archived_at),
                        "retention_policy_id": row.retention_policy_id,
                        "retention_policy_version": row.retention_policy_version,
                        "retain_until": _dt(row.retain_until),
                    }
                    for row in rows
                ],
            }
        except Exception as exc:  # noqa: BLE001
            return _tratar_erro(exc)

    return router
