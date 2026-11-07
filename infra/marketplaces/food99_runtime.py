"""99Food transport adapter from an officially *verified* partner manifest.

99Food developer portal makes its specific endpoints and authentication contract
available through partner onboarding. Never use guessed endpoint paths or a
tenant-supplied host without a platform-controlled allowlist and contract hash.

This module is usable with a partner-certified Open Delivery bearer/API-key spec;
other signature schemes require the partner's official signing algorithm.
"""
from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.integracoes.modelos import ConfiguracaoServicoExterno
from core.marketplaces.erros import ErroMarketplace
from core.marketplaces.modelos import IntegracaoMarketplace
from core.marketplaces.opendelivery import (
    ConfiguracaoOpenDelivery,
    OpenDeliveryPartnerTransport,
    RotasOpenDelivery,
)
from infra.seguranca.modelos_orm import CredencialReferenciaORM
from infra.seguranca.segredos_orm import SegredoIntegracaoORM
from infra.seguranca.segredos_sqlalchemy import EncryptedSQLAlchemySecretStore

_ROUTE = re.compile(r"^/[a-zA-Z0-9/_{}:.-]{1,180}$")
_REQUIRED_ROUTES = (
    "polling", "acknowledgment", "pedido", "confirmar", "pronto", "cancelar",
)
_REQUIRED_ORDER_ROUTES = {"pedido", "confirmar", "pronto", "cancelar"}


def _env_approval() -> tuple[str, frozenset[str]]:
    signed = os.getenv("FM_AI_99FOOD_APPROVED_CONTRACT_REF", "").strip()
    hosts = frozenset(
        host.strip().lower() for host in
        os.getenv("FM_AI_99FOOD_ALLOWED_HOSTS", "").split(",") if host.strip()
    )
    if not signed or not hosts:
        raise ErroMarketplace("99food_contrato_oficial_aguarda_aprovacao")
    if any(not re.fullmatch(r"[a-z0-9.-]{4,253}", host) for host in hosts):
        raise ErroMarketplace("99food_hosts_aprovados_invalidos")
    return signed, hosts


def partner_manifesto_verificado(config: ConfiguracaoServicoExterno) -> bool:
    try:
        _validated_manifest(config)
        return True
    except ErroMarketplace:
        return False


def _validated_manifest(config: ConfiguracaoServicoExterno):
    expected_ref, allowed_hosts = _env_approval()
    if (config.provedor != "99food" or config.servico != "marketplace.pedidos"
        or not config.habilitada or not config.homologada
        or config.evidencia_homologacao_ref != expected_ref):
        raise ErroMarketplace("99food_contrato_partner_nao_certificado")
    p = config.parametros
    url = str(p.get("base_url") or "").strip()
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in allowed_hosts
        or parsed.port not in {None, 443} or parsed.username or parsed.password
        or parsed.query or parsed.fragment):
        raise ErroMarketplace("99food_host_api_nao_aprovado")
    routes = {}
    for role in _REQUIRED_ROUTES:
        path = str(p.get("rota_" + role) or "")
        if not _ROUTE.fullmatch(path):
            raise ErroMarketplace("99food_manifesto_rotas_ausentes")
        if role in _REQUIRED_ORDER_ROUTES and path.count("{order_id}") != 1:
            raise ErroMarketplace("99food_manifesto_order_id_invalido")
        if role not in _REQUIRED_ORDER_ROUTES and "{order_id}" in path:
            raise ErroMarketplace("99food_manifesto_evento_id_invalido")
        if path.count("{") != path.count("}") or path.count("{") > 1:
            raise ErroMarketplace("99food_manifesto_rota_invalida")
        routes[role] = path
    for optional in ("preparando", "despachar", "entregar"):
        path = p.get("rota_" + optional)
        if path is not None:
            if not isinstance(path, str) or not _ROUTE.fullmatch(path) or (
                path.count("{order_id}") != 1 or path.count("{") != 1
            ):
                raise ErroMarketplace("99food_manifesto_rota_opcional_invalida")
            routes[optional] = path
    scheme = str(p.get("auth_scheme") or "").lower()
    if scheme not in {"bearer", "x-api-key"}:
        raise ErroMarketplace("99food_auth_contrato_nao_implementado")
    contract = str(p.get("contrato") or "").strip()
    version = str(p.get("versao") or "").strip()
    if not contract or not version:
        raise ErroMarketplace("99food_manifesto_sem_versao")
    reason_field = str(p.get("cancel_motivo_field") or "").strip()
    code_field = str(p.get("cancel_code_field") or "").strip()
    code_value = str(p.get("cancel_code") or "").strip()
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,63}", reason_field):
        raise ErroMarketplace("99food_cancelamento_sem_schema_oficial")
    if (bool(code_field) != bool(code_value)) or (
        code_field and not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,63}", code_field)
    ) or code_field == reason_field:
        raise ErroMarketplace("99food_cancelamento_codigo_invalido")
    return url.rstrip("/"), contract, version, scheme, routes, reason_field, code_field, code_value


class _CancelamentoFood99:
    """Build request body only using field names from approved partner manifest."""

    def __init__(self, *, reason_field: str, code_field: str | None, code: str | None):
        self.reason_field = reason_field
        self.code_field = code_field
        self.code = code

    def payload_cancelamento(self, *, motivo: str):
        if not motivo.strip():
            raise ErroMarketplace("99food_motivo_cancelamento_obrigatorio")
        payload = {self.reason_field: motivo.strip()}
        if self.code_field and self.code:
            payload[self.code_field] = self.code
        return payload


class _Food99Auth:
    def __init__(self, *, config: ConfiguracaoServicoExterno, token: str, scheme: str):
        self.config = config
        self.token = token
        self.scheme = scheme

    def cabecalhos(self, *, integracao: IntegracaoMarketplace,
                   method: str, url: str, json_body):
        if (
            integracao.tenant_id != self.config.tenant_id
            or integracao.unidade_id != self.config.unidade_id
            or integracao.conta_externa != self.config.conta_externa
        ):
            raise ErroMarketplace("99food_transporte_escopo_divergente")
        if not url.startswith(self.base_url + "/"):
            raise ErroMarketplace("99food_url_fora_do_host")
        if self.scheme == "bearer":
            return {"Authorization": "Bearer " + self.token}
        return {"X-API-Key": self.token}


def construir_transporte_food99(
    session: Session, config: ConfiguracaoServicoExterno,
    vault: EncryptedSQLAlchemySecretStore,
) -> OpenDeliveryPartnerTransport:
    url, contract, version, scheme, raw_routes, reason_field, code_field, code_value = _validated_manifest(config)
    purpose = config.credenciais.get("api_token")
    if not purpose:
        raise ErroMarketplace("99food_credencial_oficial_ausente")
    record = session.scalar(
        select(CredencialReferenciaORM).where(
            CredencialReferenciaORM.tenant_id == config.tenant_id,
            CredencialReferenciaORM.unidade_id == config.unidade_id,
            CredencialReferenciaORM.provedor == "99food",
            CredencialReferenciaORM.finalidade == purpose,
            CredencialReferenciaORM.ativa.is_(True),
        ).order_by(CredencialReferenciaORM.versao.desc()).limit(1)
    )
    if record is None or not record.referencia.startswith("vault:"):
        raise ErroMarketplace("99food_credencial_ausente")
    owner = session.scalar(
        select(SegredoIntegracaoORM).where(
            SegredoIntegracaoORM.referencia == record.referencia,
            SegredoIntegracaoORM.tenant_id == config.tenant_id,
            SegredoIntegracaoORM.unidade_id == config.unidade_id,
            SegredoIntegracaoORM.provedor == "99food",
            SegredoIntegracaoORM.finalidade == purpose,
        )
    )
    if owner is None:
        raise ErroMarketplace("99food_credencial_escopo_divergente")
    token = vault.resolve(record.referencia).reveal()
    if not token:
        raise ErroMarketplace("99food_token_vazio")
    rotas = RotasOpenDelivery(
        polling=raw_routes["polling"],
        acknowledgment=raw_routes["acknowledgment"],
        pedido=raw_routes["pedido"],
        confirmar=raw_routes["confirmar"],
        preparando=raw_routes.get("preparando"),
        pronto=raw_routes["pronto"],
        despachar=raw_routes.get("despachar"),
        entregar=raw_routes.get("entregar"),
        cancelar=raw_routes["cancelar"],
    )
    auth = _Food99Auth(config=config, token=token, scheme=scheme)
    auth.base_url = url
    return OpenDeliveryPartnerTransport(
        configuracao=ConfiguracaoOpenDelivery(
            base_url=url, contrato=contract, versao=version,
            rotas=rotas, contrato_verificado=True,
        ),
        autenticacao=auth,
        politica_cancelamento=_CancelamentoFood99(
            reason_field=reason_field,
            code_field=code_field or None,
            code=code_value or None,
        ),
    )
