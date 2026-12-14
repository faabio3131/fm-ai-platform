"""Compra paga direto no checkout do provider, sem conta prévia no Kordena.

A venda do Kordena começa no checkout do provider (link de pagamento). Quando
a compra aprovada chega sem vínculo com uma assinatura interna, este caso de
uso localiza a conta pelo e-mail do comprador ou cria uma nova pela saga de
provisioning (KCA-05), abre a assinatura pendente no plano comprado (KCA-08) e
registra o vínculo externo (KCA-10). A ativação continua sendo feita pelo
evento canônico, no pipeline de webhooks; aqui nada é ativado.

Quem ainda não tinha acesso recebe um e-mail com um link de uso único para
criar a senha. Falha no envio do e-mail não desfaz a compra: o comprador pode
usar "Esqueci minha senha" com o mesmo e-mail.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import uuid4

from sqlalchemy.orm import Session

from application.commercial_provisioning import AplicacaoProvisioningKordenaV1
from application.commercial_subscription import AplicacaoSubscriptionComercialV1
from application.password_recovery import AplicacaoPasswordRecoveryV1
from core.comercial.billing import ExternalPurchaseClaim
from core.comercial.erros import (
    ConflitoIdempotenciaComercial,
    DadoComercialInvalido,
    RegistroComercialNaoEncontrado,
)
from core.comercial.modelos import StatusContaProduto
from core.comercial.subscription import EstadoAssinatura
from core.seguranca.contexto import ContextoExecucao
from infra.comercial.catalogo_orm import FMCommercialPriceORM
from infra.comercial.modelos_orm import CommercialAuditORM
from infra.comercial.provisioning_sqlalchemy import RepositorioProvisioningSQLAlchemy
from infra.comercial.repositorio_sqlalchemy import RepositorioComercialSQLAlchemy
from infra.seguranca.adaptador_sqlalchemy import RepositorioIdentidadesSQLAlchemy

SessionFactory = Callable[[], Session]
RegistrarBinding = Callable[..., str]

# Link de criação de senha: o teto de segurança da recuperação de senha.
_ACCESS_LINK_TTL = timedelta(hours=2)
_RECUPERAVEIS = {
    EstadoAssinatura.PENDING,
    EstadoAssinatura.PAST_DUE,
    EstadoAssinatura.SUSPENDED,
}


class PurchaseAccessDispatcher(Protocol):
    def send_purchase_access(self, *, email: str, token: str) -> None: ...


def _now() -> datetime:
    return datetime.now(UTC)


def _normalize_email(value: str) -> str:
    normalized = value.strip().casefold()
    if not normalized or "@" not in normalized or len(normalized) > 320:
        raise DadoComercialInvalido("external_purchase_email_invalido")
    return normalized


class AplicacaoCompraExternaV1:
    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        access_dispatcher: PurchaseAccessDispatcher | None = None,
        provisioning: AplicacaoProvisioningKordenaV1 | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._dispatcher = access_dispatcher
        self._provisioning = provisioning or AplicacaoProvisioningKordenaV1(
            session_factory
        )
        self._subscriptions = AplicacaoSubscriptionComercialV1(session_factory)
        self._password = AplicacaoPasswordRecoveryV1(
            session_factory, ttl=_ACCESS_LINK_TTL
        )

    def _audit(
        self,
        *,
        contexto: ContextoExecucao,
        action: str,
        result: str,
        aggregate_id: str,
        metadata_safe: dict[str, object],
    ) -> None:
        with self._session_factory() as session, session.begin():
            session.add(
                CommercialAuditORM(
                    audit_id=str(uuid4()),
                    actor_user_id="external-purchase-v1",
                    action=action,
                    aggregate_type="external_purchase",
                    aggregate_id=aggregate_id,
                    result=result,
                    reason="Compra paga direto no checkout do provider",
                    correlation_id=contexto.correlation_id,
                    causation_id=contexto.causation_id,
                    metadata_safe=metadata_safe,
                    timestamp=_now(),
                )
            )

    def _provisionar_tenant(
        self, *, claim: ExternalPurchaseClaim, email: str, correlation_id: str
    ) -> tuple[str, bool]:
        key = f"external-purchase:{claim.external_subscription_ref}"
        with self._session_factory() as session:
            existente = RepositorioProvisioningSQLAlchemy(
                session
            ).obter_por_idempotencia(key)
        # A senha interna é aleatória e nunca sai daqui: o comprador cria a
        # própria pelo link de acesso.
        password = secrets.token_urlsafe(48)
        if existente is None:
            try:
                existente = self._provisioning.solicitar(
                    idempotency_key=key,
                    owner_email=email,
                    owner_password=password,
                    display_name=claim.buyer_name or email.split("@", 1)[0],
                    primary_contact_phone=claim.buyer_phone,
                    correlation_id=correlation_id,
                )
            except ConflitoIdempotenciaComercial:
                with self._session_factory() as session:
                    existente = RepositorioProvisioningSQLAlchemy(
                        session
                    ).obter_por_idempotencia(key)
                if existente is None:
                    raise
        pronto = self._provisioning.executar(
            provisioning_id=existente.provisioning_id,
            owner_password=password,
        )
        return pronto.tenant_id, True

    def _plan_version_id(self, price_id: str) -> str:
        with self._session_factory() as session:
            price = session.get(FMCommercialPriceORM, price_id.strip())
        if price is None:
            raise RegistroComercialNaoEncontrado("external_purchase_price_not_found")
        return price.plan_version_id

    def provisionar(
        self,
        *,
        contexto: ContextoExecucao,
        provider_account_id: str,
        claim: ExternalPurchaseClaim,
        registrar_binding: RegistrarBinding,
    ) -> str:
        email = _normalize_email(claim.buyer_email)
        with self._session_factory() as session:
            identities = RepositorioIdentidadesSQLAlchemy(session)
            membership = identities.obter_por_email(email)
            identity_id = identities.obter_identity_user_id_por_email(email)

        enviar_acesso = False
        if membership is not None:
            tenant_id = membership.tenant_id
        else:
            tenant_id, _ = self._provisionar_tenant(
                claim=claim,
                email=email,
                correlation_id=contexto.correlation_id,
            )
            # Quem já tinha identidade (outro produto F&M) entra com a senha
            # de sempre; só a identidade nova recebe o link de criar senha.
            enviar_acesso = identity_id is None

        with self._session_factory() as session:
            account = RepositorioComercialSQLAlchemy(
                session
            ).obter_conta_produto_por_tenant(
                product_code="KORDENA",
                product_tenant_id=tenant_id,
            )
        if account is None:
            raise RegistroComercialNaoEncontrado("product_account_not_found")
        if account.status != StatusContaProduto.ACTIVE:
            raise DadoComercialInvalido("product_account_not_active")

        current = self._subscriptions.obter_por_product_account(
            product_account_id=account.product_account_id
        )
        if current is None:
            current = self._subscriptions.criar_pendente(
                contexto=contexto,
                idempotency_key=f"external-purchase:{claim.external_subscription_ref}",
                fm_customer_id=account.fm_customer_id,
                product_account_id=account.product_account_id,
                tenant_id=tenant_id,
                plan_code=claim.plan_code,
                plan_version_id=self._plan_version_id(claim.price_id),
                price_id=claim.price_id,
            )
        elif current.status not in _RECUPERAVEIS or current.price_id != claim.price_id:
            # Assinatura ativa, cancelada ou de outro plano: troca de plano e
            # recompra são decididas pela administração, nunca em silêncio.
            raise DadoComercialInvalido("external_purchase_subscription_conflict")

        registrar_binding(
            contexto=contexto,
            provider_account_id=provider_account_id,
            subscription_id=current.subscription_id,
            external_subscription_ref=claim.external_subscription_ref,
            external_customer_ref=claim.external_customer_ref,
        )
        self._audit(
            contexto=contexto,
            action="commercial.external_purchase.bound",
            result="success",
            aggregate_id=current.subscription_id,
            metadata_safe={
                "provider_code": claim.provider_code,
                "plan_code": claim.plan_code,
                "price_id": claim.price_id,
                "tenant_id": tenant_id,
                "new_account": membership is None,
            },
        )
        if enviar_acesso:
            self._enviar_acesso(
                contexto=contexto,
                email=email,
                subscription_id=current.subscription_id,
            )
        return current.subscription_id

    def _enviar_acesso(
        self, *, contexto: ContextoExecucao, email: str, subscription_id: str
    ) -> None:
        if self._dispatcher is None:
            self._audit(
                contexto=contexto,
                action="commercial.external_purchase.access_email_skipped",
                result="failure",
                aggregate_id=subscription_id,
                metadata_safe={"reason": "dispatcher_not_configured"},
            )
            return
        try:
            request = self._password.solicitar(
                email=email,
                correlation_id=contexto.correlation_id,
            )
            if request is None:
                raise RuntimeError("identity_not_found")
            self._dispatcher.send_purchase_access(email=email, token=request.token)
        except Exception as exc:  # noqa: BLE001 - e-mail não desfaz a compra
            self._audit(
                contexto=contexto,
                action="commercial.external_purchase.access_email_failed",
                result="failure",
                aggregate_id=subscription_id,
                metadata_safe={"error": type(exc).__name__},
            )
            return
        self._audit(
            contexto=contexto,
            action="commercial.external_purchase.access_email_sent",
            result="success",
            aggregate_id=subscription_id,
            metadata_safe={},
        )


__all__ = ["AplicacaoCompraExternaV1", "PurchaseAccessDispatcher"]
