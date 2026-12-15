"""Runner mínimo, versionado e idempotente para migrations comerciais V1.

As migrations históricas do projeto foram deliberadamente restritas ao SQLite E2E.
Este runner cria uma trilha separada para evolução de schema em bancos reais, sem
executar downgrade destrutivo automaticamente.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import (
    Column,
    DateTime,
    Engine,
    MetaData,
    String,
    Table,
    delete,
    insert,
    inspect,
    select,
)
from sqlalchemy.engine import Connection

from core.entrega.modelos_orm import DeliveryBase
from core.estoque.modelos_orm import StockBase
from core.impressao.modelos_orm import ImpressaoBase
from core.kds.modelos_orm import KDSBase
from core.pagamentos.modelos_orm import PaymentsBase
from core.pdv.modelos_orm import PDVBase
from core.pedidos.modelos_orm import OrdersBase
from core.salao.modelos_orm import SalaoBase
from infra.ai_metering import AIMeteringBase
from infra.eventos.modelos_orm import EventBusBase
from infra.gerente_ia.modelos_orm import CoreRuntimeBase
from infra.integracoes.modelos_orm import IntegrationConfigBase
from infra.legacy_schema import legacy_metadata
from infra.seguranca.modelos_orm import (
    CredencialReferenciaORM,
    EventoAuditoriaORM,
    SecurityBase,
)
from migrations.admin_access_authorization_v1 import (
    upgrade_admin_access_authorization_v1,
)
from migrations.admin_pin_v1 import upgrade_admin_pin_v1
from migrations.admin_unit_legacy_store_reconciliation_v1 import (
    upgrade_admin_unit_legacy_store_reconciliation_v1,
)
from migrations.administracao_proprietario_v1 import (
    upgrade_administracao_proprietario_v1,
)
from migrations.ai_finops_read_model_v1 import (
    revert_ai_finops_read_model_v1,
    upgrade_ai_finops_read_model_v1,
)
from migrations.ai_franchise_budget_v1 import (
    revert_ai_franchise_budget_v1,
    upgrade_ai_franchise_budget_v1,
)
from migrations.assistente_channel_runtime_v1 import (
    upgrade_assistente_channel_runtime_v1,
)
from migrations.campaign_organic_media_v1 import upgrade_campaign_organic_media_v1
from migrations.cardapio_publico_identity_v1 import upgrade_cardapio_publico_identity_v1
from migrations.cash_shift_v1 import upgrade_cash_shift_v1
from migrations.client_payment_identity_v1 import upgrade_client_payment_identity_v1
from migrations.commercial_billing_config_v1 import upgrade_commercial_billing_config_v1
from migrations.commercial_billing_events_v1 import upgrade_commercial_billing_events_v1
from migrations.commercial_billing_provider_legal_entity_v1 import (
    upgrade_commercial_billing_provider_legal_entity_v1,
)
from migrations.commercial_billing_sequence_bigint_v1 import (
    upgrade_commercial_billing_sequence_bigint_v1,
)
from migrations.commercial_billing_transaction_identity_v1 import (
    upgrade_commercial_billing_transaction_identity_v1,
)
from migrations.commercial_catalog_v1 import upgrade_commercial_catalog_v1
from migrations.commercial_entitlement_v1 import upgrade_commercial_entitlement_v1
from migrations.commercial_provisioning_v1 import upgrade_commercial_provisioning_v1
from migrations.commercial_registry_v1 import upgrade_commercial_registry_v1
from migrations.commercial_signup_v1 import upgrade_commercial_signup_v1
from migrations.commercial_subscription_v1 import upgrade_commercial_subscription_v1
from migrations.commercial_trial_15d_v1 import upgrade_commercial_trial_15d_v1
from migrations.commercial_trial_v1 import upgrade_commercial_trial_v1
from migrations.crm_cashback_ledger_v1 import upgrade_crm_cashback_ledger_v1
from migrations.crm_cliente_legado_mapping_v1 import (
    upgrade_crm_cliente_legado_mapping_v1,
)
from migrations.crm_clientes_persistencia_v1 import upgrade_crm_clientes_persistencia_v1
from migrations.crm_consentimentos_historico_v1 import (
    upgrade_crm_consentimentos_historico_v1,
)
from migrations.crm_contact_ownership_v1 import upgrade_crm_contact_ownership_v1
from migrations.crm_contact_vault_v1 import upgrade_crm_contact_vault_v1
from migrations.crm_customer_context_v1 import upgrade_crm_customer_context_v1
from migrations.delivery_channel_state_v1 import (
    revert_delivery_channel_state_v1,
    upgrade_delivery_channel_state_v1,
)
from migrations.delivery_policy_v1 import upgrade_delivery_policy_v1
from migrations.delivery_route_limit_v1 import upgrade_delivery_route_limit_v1
from migrations.fiscal_financial_tax_bridge_v1 import (
    upgrade_fiscal_financial_tax_bridge_v1,
)
from migrations.fiscal_inbound_foundation_v1 import (
    upgrade_fiscal_inbound_foundation_v1,
)
from migrations.fiscal_persistence_foundation_v1 import (
    upgrade_fiscal_persistence_foundation_v1,
)
from migrations.fiscal_procurement_integration_v1 import (
    upgrade_fiscal_procurement_integration_v1,
)
from migrations.fiscal_profile_environment_partition_v1 import (
    upgrade_fiscal_profile_environment_partition_v1,
)
from migrations.fiscal_smart_intake_v1 import upgrade_fiscal_smart_intake_v1
from migrations.global_identity_membership_v1 import (
    upgrade_global_identity_membership_v1,
)
from migrations.google_federated_identity_v1 import (
    upgrade_google_federated_identity_v1,
)
from migrations.history_guard import MigrationHistoryError, assert_applied_history
from migrations.integration_secret_vault_v1 import upgrade_integration_secret_vault_v1
from migrations.internal_notification_recipients_v1 import (
    upgrade_internal_notification_recipients_v1,
)
from migrations.kordena_ai_attendance_quota_v1 import (
    upgrade_kordena_ai_attendance_quota_v1,
)
from migrations.legacy_catalog_unit_scope_v1 import (
    upgrade_legacy_catalog_unit_scope_v1,
)
from migrations.legacy_expiration_alert_integrity_v1 import (
    upgrade_legacy_expiration_alert_integrity_v1,
)
from migrations.legacy_schema_reconciliation_v1 import reconcile_legacy_schema_v1
from migrations.legacy_schema_upgrade_v1 import upgrade_legacy_schema_v1
from migrations.legacy_store_baseline_v1 import upgrade_legacy_store_baseline_v1
from migrations.legal_acceptances_v1 import upgrade_legal_acceptances_v1
from migrations.manifest import assert_migration_manifest, migration_fingerprint
from migrations.marketplace_orders_web_v1 import (
    revert_marketplace_orders_web_v1,
    upgrade_marketplace_orders_web_v1,
)
from migrations.migration_history_integrity_v1 import (
    upgrade_migration_history_integrity_v1,
)
from migrations.operational_session_persistence_v1 import (
    upgrade_operational_session_persistence_v1,
)
from migrations.password_recovery_v1 import upgrade_password_recovery_v1
from migrations.pdv_reconciliation_strategy_width_v1 import (
    upgrade_pdv_reconciliation_strategy_width_v1,
)
from migrations.platform_gemini_reconciliation_v1 import (
    upgrade_platform_gemini_reconciliation_v1,
)
from migrations.product_active_flag_v1 import upgrade_product_active_flag_v1
from migrations.product_unit_scope_compat_v1 import upgrade_product_unit_scope_compat_v1
from migrations.stock_nfe_entries_v1 import upgrade_stock_nfe_entries_v1
from migrations.unit_legacy_store_mapping_v1 import upgrade_unit_legacy_store_mapping_v1

_metadata = MetaData()
_schema_migrations = Table(
    "fm_schema_migrations",
    _metadata,
    Column("version", String(128), primary_key=True),
    Column("applied_at", DateTime(timezone=True), nullable=False),
    Column("migration_sha256", String(64), nullable=True),
)


@dataclass(frozen=True)
class Migration:
    version: str
    apply: Callable[[Connection], None]
    revert: Callable[[Connection], None] | None = None

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise ValueError("migration sem versao")


def _security_identity_v1(connection: Connection) -> None:
    SecurityBase.metadata.create_all(bind=connection, checkfirst=True)


def _credential_references_v1(connection: Connection) -> None:
    cast(Table, CredencialReferenciaORM.__table__).create(
        bind=connection, checkfirst=True
    )


def _legacy_app_schema_v1(connection: Connection) -> None:
    legacy_metadata.create_all(bind=connection, checkfirst=True)


def _orders_authoritative_v1(connection: Connection) -> None:
    OrdersBase.metadata.create_all(bind=connection, checkfirst=True)


def _payments_authoritative_v1(connection: Connection) -> None:
    PaymentsBase.metadata.create_all(bind=connection, checkfirst=True)


def _stock_authoritative_v1(connection: Connection) -> None:
    StockBase.metadata.create_all(bind=connection, checkfirst=True)


def _event_bus_persistence_v1(connection: Connection) -> None:
    EventBusBase.metadata.create_all(bind=connection, checkfirst=True)


def _audit_log_v1(connection: Connection) -> None:
    cast(Table, EventoAuditoriaORM.__table__).create(bind=connection, checkfirst=True)


def _pdv_authoritative_runtime_v1(connection: Connection) -> None:
    PDVBase.metadata.create_all(bind=connection, checkfirst=True)


def _kds_authoritative_runtime_v1(connection: Connection) -> None:
    KDSBase.metadata.create_all(bind=connection, checkfirst=True)


def _external_services_config_v1(connection: Connection) -> None:
    IntegrationConfigBase.metadata.create_all(bind=connection, checkfirst=True)


def _revert_external_services_config_v1(connection: Connection) -> None:
    IntegrationConfigBase.metadata.drop_all(bind=connection, checkfirst=True)


def _restaurant_operations_runtime_v1(connection: Connection) -> None:
    SalaoBase.metadata.create_all(bind=connection, checkfirst=True)
    DeliveryBase.metadata.create_all(bind=connection, checkfirst=True)
    ImpressaoBase.metadata.create_all(bind=connection, checkfirst=True)


def _revert_restaurant_operations_runtime_v1(connection: Connection) -> None:
    ImpressaoBase.metadata.drop_all(bind=connection, checkfirst=True)
    DeliveryBase.metadata.drop_all(bind=connection, checkfirst=True)
    SalaoBase.metadata.drop_all(bind=connection, checkfirst=True)


def _core_runtime_v1(connection: Connection) -> None:
    CoreRuntimeBase.metadata.create_all(bind=connection, checkfirst=True)


def _revert_core_runtime_v1(connection: Connection) -> None:
    CoreRuntimeBase.metadata.drop_all(bind=connection, checkfirst=True)


def _ai_usage_metering_v1(connection: Connection) -> None:
    AIMeteringBase.metadata.create_all(bind=connection, checkfirst=True)


def _revert_ai_usage_metering_v1(connection: Connection) -> None:
    AIMeteringBase.metadata.drop_all(bind=connection, checkfirst=True)


DEFAULT_MIGRATIONS: tuple[Migration, ...] = (
    Migration("0001_security_identity_v1", _security_identity_v1),
    Migration("0002_credential_references_v1", _credential_references_v1),
    Migration("0003_legacy_app_schema_v1", _legacy_app_schema_v1),
    Migration("0004_orders_authoritative_v1", _orders_authoritative_v1),
    Migration("0005_payments_authoritative_v1", _payments_authoritative_v1),
    Migration("0006_stock_authoritative_v1", _stock_authoritative_v1),
    Migration("0007_event_bus_persistence_v1", _event_bus_persistence_v1),
    Migration("0008_audit_log_v1", _audit_log_v1),
    Migration("0009_pdv_authoritative_runtime_v1", _pdv_authoritative_runtime_v1),
    Migration("0010_kds_authoritative_runtime_v1", _kds_authoritative_runtime_v1),
    Migration(
        "0011_external_services_config_v1",
        _external_services_config_v1,
        _revert_external_services_config_v1,
    ),
    Migration(
        "0012_restaurant_operations_runtime_v1",
        _restaurant_operations_runtime_v1,
        _revert_restaurant_operations_runtime_v1,
    ),
    Migration("0013_core_runtime_v1", _core_runtime_v1, _revert_core_runtime_v1),
    Migration("0014_legacy_schema_upgrade_v1", upgrade_legacy_schema_v1),
    Migration("0015_legacy_schema_reconciliation_v1", reconcile_legacy_schema_v1),
    Migration("0016_integration_secret_vault_v1", upgrade_integration_secret_vault_v1),
    Migration("0017_admin_pin_v1", upgrade_admin_pin_v1),
    Migration("0018_admin_access_authorization_v1", upgrade_admin_access_authorization_v1),
    Migration("0019_client_payment_identity_v1", upgrade_client_payment_identity_v1),
    Migration("0020_product_unit_scope_compat_v1", upgrade_product_unit_scope_compat_v1),
    Migration("0020b_legacy_store_baseline_v1", upgrade_legacy_store_baseline_v1),
    Migration("0021_unit_legacy_store_mapping_v1", upgrade_unit_legacy_store_mapping_v1),
    Migration("0022_crm_clientes_persistencia_v1", upgrade_crm_clientes_persistencia_v1),
    Migration("0023_crm_contact_vault_v1", upgrade_crm_contact_vault_v1),
    Migration("0024_crm_cliente_legado_mapping_v1", upgrade_crm_cliente_legado_mapping_v1),
    Migration("0025_crm_contact_ownership_v1", upgrade_crm_contact_ownership_v1),
    Migration(
        "0026_crm_consentimentos_historico_v1",
        upgrade_crm_consentimentos_historico_v1,
    ),
    Migration(
        "0027_legacy_catalog_unit_scope_v1",
        upgrade_legacy_catalog_unit_scope_v1,
    ),
    Migration(
        "0028_legacy_expiration_alert_integrity_v1",
        upgrade_legacy_expiration_alert_integrity_v1,
    ),
    Migration(
        "0029_internal_notification_recipients_v1",
        upgrade_internal_notification_recipients_v1,
    ),
    Migration(
        "0030_migration_history_integrity_v1",
        upgrade_migration_history_integrity_v1,
    ),
    Migration(
        "0031_ai_usage_metering_v1",
        _ai_usage_metering_v1,
        _revert_ai_usage_metering_v1,
    ),
    Migration(
        "0032_ai_finops_read_model_v1",
        upgrade_ai_finops_read_model_v1,
        revert_ai_finops_read_model_v1,
    ),
    Migration("0033_delivery_policy_v1", upgrade_delivery_policy_v1),
    Migration("0034_crm_customer_context_v1", upgrade_crm_customer_context_v1),
    Migration(
        "0035_assistente_channel_runtime_v1",
        upgrade_assistente_channel_runtime_v1,
    ),
    Migration(
        "0036_administracao_proprietario_v1",
        upgrade_administracao_proprietario_v1,
    ),
    Migration(
        "0037_pdv_reconciliation_strategy_width_v1",
        upgrade_pdv_reconciliation_strategy_width_v1,
    ),
    Migration(
        "0038_delivery_channel_state_v1",
        upgrade_delivery_channel_state_v1,
        revert_delivery_channel_state_v1,
    ),
    Migration("0039_crm_cashback_ledger_v1", upgrade_crm_cashback_ledger_v1),
    Migration("0040_product_active_flag_v1", upgrade_product_active_flag_v1),
    Migration("0041_cardapio_publico_identity_v1", upgrade_cardapio_publico_identity_v1),
    Migration(
        "0042_marketplace_orders_web_v1",
        upgrade_marketplace_orders_web_v1,
        revert_marketplace_orders_web_v1,
    ),
    Migration(
        "0043_fiscal_persistence_foundation_v1",
        upgrade_fiscal_persistence_foundation_v1,
    ),
    Migration(
        "0044_fiscal_profile_environment_partition_v1",
        upgrade_fiscal_profile_environment_partition_v1,
    ),
    Migration(
        "0045_fiscal_inbound_foundation_v1",
        upgrade_fiscal_inbound_foundation_v1,
    ),
    Migration(
        "0046_fiscal_smart_intake_v1",
        upgrade_fiscal_smart_intake_v1,
    ),
    Migration(
        "0047_fiscal_procurement_integration_v1",
        upgrade_fiscal_procurement_integration_v1,
    ),
    Migration(
        "0048_fiscal_financial_tax_bridge_v1",
        upgrade_fiscal_financial_tax_bridge_v1,
    ),
    Migration(
        "0049_commercial_registry_v1",
        upgrade_commercial_registry_v1,
    ),
    Migration(
        "0050_global_identity_membership_v1",
        upgrade_global_identity_membership_v1,
    ),
    Migration(
        "0051_commercial_catalog_v1",
        upgrade_commercial_catalog_v1,
    ),
    Migration(
        "0052_commercial_entitlement_v1",
        upgrade_commercial_entitlement_v1,
    ),
    Migration(
        "0053_commercial_provisioning_v1",
        upgrade_commercial_provisioning_v1,
    ),
    Migration(
        "0054_commercial_signup_v1",
        upgrade_commercial_signup_v1,
    ),
    Migration(
        "0055_commercial_trial_v1",
        upgrade_commercial_trial_v1,
    ),
    Migration(
        "0056_commercial_subscription_v1",
        upgrade_commercial_subscription_v1,
    ),
    Migration(
        "0057_commercial_billing_config_v1",
        upgrade_commercial_billing_config_v1,
    ),
    Migration(
        "0058_commercial_billing_events_v1",
        upgrade_commercial_billing_events_v1,
    ),
    Migration(
        "0059_operational_session_persistence_v1",
        upgrade_operational_session_persistence_v1,
    ),
    Migration(
        "0060_admin_unit_legacy_store_reconciliation_v1",
        upgrade_admin_unit_legacy_store_reconciliation_v1,
    ),
    Migration(
        "0064_password_recovery_v1",
        upgrade_password_recovery_v1,
    ),
    Migration(
        "0065_google_federated_identity_v1",
        upgrade_google_federated_identity_v1,
    ),
    Migration(
        "0066_commercial_billing_transaction_identity_v1",
        upgrade_commercial_billing_transaction_identity_v1,
    ),
    Migration(
        "0067_commercial_billing_provider_legal_entity_v1",
        upgrade_commercial_billing_provider_legal_entity_v1,
    ),
    Migration(
        "0068_campaign_organic_media_v1",
        upgrade_campaign_organic_media_v1,
    ),
    Migration("0069_delivery_route_limit_v1", upgrade_delivery_route_limit_v1),
    Migration(
        "0070_ai_franchise_budget_v1",
        upgrade_ai_franchise_budget_v1,
        revert_ai_franchise_budget_v1,
    ),
    Migration(
        "0071_platform_gemini_reconciliation_v1",
        upgrade_platform_gemini_reconciliation_v1,
    ),
    Migration("0072_stock_nfe_entries_v1", upgrade_stock_nfe_entries_v1),
    Migration("0073_cash_shift_v1", upgrade_cash_shift_v1),
    Migration(
        "0074_kordena_ai_attendance_quota_v1",
        upgrade_kordena_ai_attendance_quota_v1,
    ),
    Migration("0075_legal_acceptances_v1", upgrade_legal_acceptances_v1),
    Migration(
        "0076_commercial_billing_sequence_bigint_v1",
        upgrade_commercial_billing_sequence_bigint_v1,
    ),
    Migration(
        "0077_commercial_trial_15d_v1",
        upgrade_commercial_trial_15d_v1,
    ),
)


def _official_versions() -> tuple[str, ...]:
    return tuple(migration.version for migration in DEFAULT_MIGRATIONS)


def _assert_requested_sequence(
    already: set[str],
    ordered: tuple[Migration, ...],
) -> None:
    official = _official_versions()
    requested = tuple(
        migration.version
        for migration in ordered
        if migration.version not in already
    )
    unknown = sorted(set(requested) - set(official))
    if unknown:
        raise MigrationHistoryError(
            "execucao solicitou migration fora do registry oficial: "
            + ", ".join(unknown)
        )

    expected = official[len(already) : len(already) + len(requested)]
    if requested != expected:
        raise MigrationHistoryError(
            "execucao de migrations fora da ordem oficial; "
            f"esperado={expected}; solicitado={requested}"
        )


def _record_applied(connection: Connection, migration: Migration) -> None:
    values: dict[str, object] = {
        "version": migration.version,
        "applied_at": datetime.now(UTC),
    }
    columns = {
        str(column["name"])
        for column in inspect(connection).get_columns("fm_schema_migrations")
    }
    if "migration_sha256" in columns:
        values["migration_sha256"] = migration_fingerprint(migration).sha256
    connection.execute(insert(_schema_migrations).values(**values))


def applied_versions(connection: Connection) -> frozenset[str]:
    _metadata.create_all(bind=connection, checkfirst=True)
    return frozenset(connection.execute(select(_schema_migrations.c.version)).scalars())


def pending_versions(engine: Engine) -> tuple[str, ...]:
    with engine.begin() as connection:
        applied = applied_versions(connection)
        assert_applied_history(connection, _official_versions())
    return tuple(
        migration.version
        for migration in DEFAULT_MIGRATIONS
        if migration.version not in applied
    )


def assert_schema_current(engine: Engine) -> None:
    pending = pending_versions(engine)
    if pending:
        versions = ", ".join(pending)
        raise RuntimeError(
            "Schema comercial desatualizado. Execute python -m scripts.migrate_v1. "
            f"Migrations pendentes: {versions}"
        )


def run_migrations(
    engine: Engine, migrations: Iterable[Migration] = DEFAULT_MIGRATIONS
) -> tuple[str, ...]:
    """Aplica migrations pendentes em ordem, uma transação por migration."""

    ordered = tuple(migrations)
    versions = [migration.version for migration in ordered]
    if len(versions) != len(set(versions)):
        raise ValueError("versao de migration duplicada")
    strict_history = ordered == DEFAULT_MIGRATIONS
    if strict_history:
        assert_migration_manifest(ordered)

    # Import diferido para evitar ciclos na inicialização de migrations.
    from infra.legacy_product_scope import invalidar_cache_reflexao_legada

    applied_now: list[str] = []
    with engine.begin() as connection:
        already = set(applied_versions(connection))
        if strict_history:
            assert_applied_history(connection, _official_versions())
    if strict_history:
        _assert_requested_sequence(already, ordered)

    for migration in ordered:
        if migration.version in already:
            continue
        if (
            migration.version == "0028_legacy_expiration_alert_integrity_v1"
            and engine.dialect.name == "sqlite"
        ):
            applied_sqlite_now = False
            with engine.connect() as connection:
                original_foreign_keys = int(
                    connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
                )
                connection.commit()
                try:
                    connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
                    connection.commit()
                    with connection.begin():
                        current = set(applied_versions(connection))
                        if migration.version not in current:
                            migration.apply(connection)
                            _record_applied(connection, migration)
                            applied_sqlite_now = True
                finally:
                    if connection.in_transaction():
                        connection.rollback()
                    connection.exec_driver_sql(
                        f"PRAGMA foreign_keys = {original_foreign_keys}"
                    )
                    connection.commit()
            already.add(migration.version)
            if applied_sqlite_now:
                applied_now.append(migration.version)
                invalidar_cache_reflexao_legada(engine)
            continue
        with engine.begin() as connection:
            current = set(applied_versions(connection))
            if migration.version in current:
                continue
            migration.apply(connection)
            _record_applied(connection, migration)
        already.add(migration.version)
        applied_now.append(migration.version)
        invalidar_cache_reflexao_legada(engine)

    if strict_history:
        with engine.begin() as connection:
            assert_applied_history(connection, _official_versions())
    return tuple(applied_now)


def rollback_migration(engine: Engine, version: str) -> str:
    """Reverte uma migration explicitamente reversível em uma única transação.

    O rollback é deliberadamente restrito à última versão aplicada. Isso impede
    remover uma dependência estrutural ainda usada por migrations posteriores.
    Migrations sem ``revert`` permanecem fail-closed e exigem um plano manual.
    """

    by_version = {migration.version: migration for migration in DEFAULT_MIGRATIONS}
    migration = by_version.get(version)
    if migration is None:
        raise ValueError("migration desconhecida")
    if migration.revert is None:
        raise RuntimeError("migration nao possui rollback automatico")

    with engine.begin() as connection:
        applied = applied_versions(connection)
        assert_applied_history(connection, _official_versions())
        if version not in applied:
            raise RuntimeError("migration nao aplicada")
        latest = next(
            (
                candidate.version
                for candidate in reversed(DEFAULT_MIGRATIONS)
                if candidate.version in applied
            ),
            None,
        )
        if latest != version:
            raise RuntimeError("rollback permitido somente para a ultima migration")
        migration.revert(connection)
        connection.execute(
            delete(_schema_migrations).where(_schema_migrations.c.version == version)
        )
    from infra.legacy_product_scope import invalidar_cache_reflexao_legada

    invalidar_cache_reflexao_legada(engine)
    return version
