"""Limites quantitativos do plano comercial Kordena.

Regra FM (Fábio, 13/12/2026): todos os planos têm todas as funções; o plano
muda somente o volume de uso. Este módulo aplica os volumes publicados na
projeção local de entitlement (``units.max`` e ``users.max``) sem criar uma
segunda autoridade comercial.

Decisões:

- conta sem Product Account Kordena (tenant legado, ainda não gerido pelo
  Commercial Registry) não recebe limite: o gate de acesso comercial continua
  sendo quem decide se ela opera;
- conta gerida sem projeção de entitlement, ou com plano publicado que não
  declara a capability, falha fechada;
- conta gerida sem plano (por exemplo, teste gratuito sem ``plan_code``) não
  recebe limite quantitativo, porque não há volume publicado a aplicar;
- ``limit_value`` nulo com capability habilitada significa ilimitado;
- a contagem e a criação ocorrem na mesma transação, com bloqueio da linha de
  projeção do tenant quando o banco suporta ``FOR UPDATE``;
- ``FM_COMMERCIAL_PLAN_LIMITS_ENFORCEMENT=0`` desliga a aplicação (chave de
  emergência para rollback sem deploy de código).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.comercial.entitlement import capability_por_chave
from infra.comercial.entitlement_orm import KordenaEntitlementProjectionORM
from infra.comercial.entitlement_sqlalchemy import RepositorioEntitlementSQLAlchemy
from infra.comercial.repositorio_sqlalchemy import RepositorioComercialSQLAlchemy

CAPABILITY_UNIDADES = "units.max"
CAPABILITY_USUARIOS = "users.max"
_ENV_ENFORCEMENT = "FM_COMMERCIAL_PLAN_LIMITS_ENFORCEMENT"


class LimitePlanoExcedido(Exception):
    """A operação ultrapassaria o volume contratado no plano Kordena."""

    def __init__(
        self,
        *,
        capability_key: str,
        limite: int | None,
        em_uso: int,
        motivo: str = "plano_limite_excedido",
    ) -> None:
        super().__init__(motivo)
        self.capability_key = capability_key
        self.limite = limite
        self.em_uso = em_uso
        self.motivo = motivo


@dataclass(frozen=True, kw_only=True)
class LimitePlanoResolvido:
    capability_key: str
    aplicado: bool
    limite: int | None
    motivo: str


def limites_plano_habilitados() -> bool:
    return os.environ.get(_ENV_ENFORCEMENT, "1").strip() != "0"


def _limite_inteiro(valor: Decimal | None) -> int | None:
    if valor is None:
        return None
    if valor != valor.to_integral_value() or valor < 0:
        raise LimitePlanoExcedido(
            capability_key="",
            limite=None,
            em_uso=0,
            motivo="plano_limite_invalido",
        )
    return int(valor)


def resolver_limite(
    session: Session,
    *,
    tenant_id: str,
    capability_key: str,
    bloquear: bool = True,
) -> LimitePlanoResolvido:
    """Lê o limite publicado para o tenant dentro da transação corrente."""

    if not limites_plano_habilitados():
        return LimitePlanoResolvido(
            capability_key=capability_key,
            aplicado=False,
            limite=None,
            motivo="plan_limits_disabled",
        )
    tenant = tenant_id.strip()
    conta = RepositorioComercialSQLAlchemy(session).obter_conta_produto_por_tenant(
        product_code="KORDENA",
        product_tenant_id=tenant,
    )
    if conta is None:
        return LimitePlanoResolvido(
            capability_key=capability_key,
            aplicado=False,
            limite=None,
            motivo="plan_limits_unmanaged_tenant",
        )

    stmt = select(KordenaEntitlementProjectionORM).where(
        KordenaEntitlementProjectionORM.tenant_id == tenant,
        KordenaEntitlementProjectionORM.product_account_id
        == conta.product_account_id,
    )
    if bloquear:
        stmt = stmt.with_for_update()
    row = session.scalars(stmt).one_or_none()
    if row is None:
        raise LimitePlanoExcedido(
            capability_key=capability_key,
            limite=None,
            em_uso=0,
            motivo="plano_entitlement_ausente",
        )
    if not row.plan_code:
        return LimitePlanoResolvido(
            capability_key=capability_key,
            aplicado=False,
            limite=None,
            motivo="plan_limits_no_plan",
        )

    capability = capability_por_chave(
        RepositorioEntitlementSQLAlchemy(session).capabilities_projecao(row),
        capability_key,
    )
    if capability is None or not capability.enabled:
        raise LimitePlanoExcedido(
            capability_key=capability_key,
            limite=None,
            em_uso=0,
            motivo="plano_capability_ausente",
        )
    try:
        limite = _limite_inteiro(capability.limit_value)
    except LimitePlanoExcedido as exc:
        raise LimitePlanoExcedido(
            capability_key=capability_key,
            limite=None,
            em_uso=0,
            motivo=exc.motivo,
        ) from None
    return LimitePlanoResolvido(
        capability_key=capability_key,
        aplicado=limite is not None,
        limite=limite,
        motivo="plan_limit_applied" if limite is not None else "plan_unlimited",
    )


def exigir_capacidade_quantitativa(
    session: Session,
    *,
    tenant_id: str,
    capability_key: str,
    obter_em_uso: Callable[[], int],
    acrescimo: int = 1,
) -> LimitePlanoResolvido:
    """Bloqueia a projeção antes de contar o uso na mesma transação."""

    if acrescimo <= 0:
        return LimitePlanoResolvido(
            capability_key=capability_key,
            aplicado=False,
            limite=None,
            motivo="plan_limits_no_increase",
        )
    resolvido = resolver_limite(
        session,
        tenant_id=tenant_id,
        capability_key=capability_key,
    )
    if resolvido.limite is None:
        return resolvido
    em_uso = obter_em_uso()
    if em_uso + acrescimo > resolvido.limite:
        raise LimitePlanoExcedido(
            capability_key=capability_key,
            limite=resolvido.limite,
            em_uso=em_uso,
        )
    return resolvido


def resposta_limite_excedido(exc: LimitePlanoExcedido) -> dict[str, object]:
    """Corpo público do erro de limite: sem dados de outros tenants."""

    return {
        "erro": "plano.limite_excedido",
        "motivo": exc.motivo,
        "capability_key": exc.capability_key,
        "limite": exc.limite,
        "em_uso": exc.em_uso,
    }
