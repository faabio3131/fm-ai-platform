from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import inspect

from core.runtime.backup import (
    BackupRetentionPolicy,
    backup_database,
    prune_backups,
    restore_database,
    verify_backup,
)
from core.runtime.config import RuntimeEnvironment, load_runtime_settings
from core.runtime.database import build_engine, check_database_health
from core.runtime.registry import ModuleSpec, module_readiness
from migrations.runner import (
    DEFAULT_MIGRATIONS,
    assert_schema_current,
    pending_versions,
    rollback_migration,
    run_migrations,
)

_EXPECTED_MIGRATIONS = (
    "0001_security_identity_v1",
    "0002_credential_references_v1",
    "0003_legacy_app_schema_v1",
    "0004_orders_authoritative_v1",
    "0005_payments_authoritative_v1",
    "0006_stock_authoritative_v1",
    "0007_event_bus_persistence_v1",
    "0008_audit_log_v1",
    "0009_pdv_authoritative_runtime_v1",
    "0010_kds_authoritative_runtime_v1",
    "0011_external_services_config_v1",
    "0012_restaurant_operations_runtime_v1",
    "0013_core_runtime_v1",
    "0014_legacy_schema_upgrade_v1",
    "0015_legacy_schema_reconciliation_v1",
    "0016_integration_secret_vault_v1",
    "0017_admin_pin_v1",
    "0018_admin_access_authorization_v1",
    "0019_client_payment_identity_v1",
    "0020_product_unit_scope_compat_v1",
    "0020b_legacy_store_baseline_v1",
    "0021_unit_legacy_store_mapping_v1",
    "0022_crm_clientes_persistencia_v1",
    "0023_crm_contact_vault_v1",
    "0024_crm_cliente_legado_mapping_v1",
    "0025_crm_contact_ownership_v1",
    "0026_crm_consentimentos_historico_v1",
    "0027_legacy_catalog_unit_scope_v1",
    "0028_legacy_expiration_alert_integrity_v1",
    "0029_internal_notification_recipients_v1",
    "0030_migration_history_integrity_v1",
    "0031_ai_usage_metering_v1",
    "0032_ai_finops_read_model_v1",
    "0033_delivery_policy_v1",
    "0034_crm_customer_context_v1",
    "0035_assistente_channel_runtime_v1",
    "0036_administracao_proprietario_v1",
    "0037_pdv_reconciliation_strategy_width_v1",
    "0038_delivery_channel_state_v1",
    "0039_crm_cashback_ledger_v1",
    "0040_product_active_flag_v1",
    "0041_cardapio_publico_identity_v1",
    "0042_marketplace_orders_web_v1",
    "0043_fiscal_persistence_foundation_v1",
    "0044_fiscal_profile_environment_partition_v1",
    "0045_fiscal_inbound_foundation_v1",
    "0046_fiscal_smart_intake_v1",
    "0047_fiscal_procurement_integration_v1",
    "0048_fiscal_financial_tax_bridge_v1",
    "0049_commercial_registry_v1",
    "0050_global_identity_membership_v1",
    "0051_commercial_catalog_v1",
    "0052_commercial_entitlement_v1",
    "0053_commercial_provisioning_v1",
    "0054_commercial_signup_v1",
    "0055_commercial_trial_v1",
    "0056_commercial_subscription_v1",
    "0057_commercial_billing_config_v1",
    "0058_commercial_billing_events_v1",
    "0059_operational_session_persistence_v1",
    "0060_admin_unit_legacy_store_reconciliation_v1",
    "0064_password_recovery_v1",
    "0065_google_federated_identity_v1",
    "0066_commercial_billing_transaction_identity_v1",
    "0067_commercial_billing_provider_legal_entity_v1",
    "0068_campaign_organic_media_v1",
    "0069_delivery_route_limit_v1",
    "0070_ai_franchise_budget_v1",
    "0071_platform_gemini_reconciliation_v1",
    "0072_stock_nfe_entries_v1",
    "0073_cash_shift_v1",
    "0074_kordena_ai_attendance_quota_v1",
    "0075_legal_acceptances_v1",
    "0076_commercial_billing_sequence_bigint_v1",
    "0077_commercial_trial_15d_v1",
)


def _clear_runtime_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "FM_AI_TEST_MODE",
        "FM_AI_ENV",
        "DATABASE_URL",
        "FM_AI_TENANT_ID",
        "FM_AI_UNIDADE_ID",
        "FM_AI_ALLOW_SQLITE_COMMERCIAL",
        "FM_AI_SAMPLE_V1",
        "FM_AI_ADAPTER_ORDERS",
        "FM_AI_ADAPTER_AUTH",
    ):
        monkeypatch.delenv(name, raising=False)


def test_development_keeps_local_sqlite_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_runtime_env(monkeypatch)
    settings = load_runtime_settings()
    assert settings.environment is RuntimeEnvironment.DEVELOPMENT
    assert settings.database_url == "sqlite:///./banco_erp_local.db"


def test_production_requires_explicit_database(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_ENV", "production")
    monkeypatch.setenv("FM_AI_TENANT_ID", "tenant-a")
    monkeypatch.setenv("FM_AI_UNIDADE_ID", "loja-1")
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        load_runtime_settings()


def test_production_requires_explicit_tenant_and_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_ENV", "production")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+psycopg://user:secret@db.internal/gerente_ai"
    )
    with pytest.raises(RuntimeError, match="FM_AI_TENANT_ID"):
        load_runtime_settings()


def test_production_rejects_sqlite_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_ENV", "production")
    monkeypatch.setenv("FM_AI_TENANT_ID", "tenant-a")
    monkeypatch.setenv("FM_AI_UNIDADE_ID", "loja-1")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./nao-usar.db")
    with pytest.raises(RuntimeError, match="SQLite"):
        load_runtime_settings()


def test_production_accepts_server_database_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_ENV", "production")
    monkeypatch.setenv("FM_AI_TENANT_ID", "tenant-a")
    monkeypatch.setenv("FM_AI_UNIDADE_ID", "loja-1")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+psycopg://user:secret@db.internal/gerente_ai"
    )
    settings = load_runtime_settings()
    assert settings.commercial is True
    assert settings.tenant_id == "tenant-a"


def test_registry_preserves_e2e_flag_without_real_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_TEST_MODE", "1")
    monkeypatch.setenv("FM_AI_SAMPLE_V1", "1")
    status = module_readiness(
        ModuleSpec("sample", "FM_AI_SAMPLE_V1", ("orders", "auth"))
    )
    assert status.enabled is True
    assert status.test_mode is True
    assert status.missing_adapters == ()


def test_registry_blocks_normal_runtime_until_all_adapters_are_real(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_SAMPLE_V1", "1")
    monkeypatch.setenv("FM_AI_ADAPTER_ORDERS", "sqlalchemy")
    status = module_readiness(
        ModuleSpec("sample", "FM_AI_SAMPLE_V1", ("orders", "auth"))
    )
    assert status.enabled is False
    assert status.missing_adapters == ("auth",)

    monkeypatch.setenv("FM_AI_ADAPTER_AUTH", "production")
    status = module_readiness(
        ModuleSpec("sample", "FM_AI_SAMPLE_V1", ("orders", "auth"))
    )
    assert status.enabled is True
    assert status.missing_adapters == ()


def test_sqlite_health_and_versioned_migration_are_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_TEST_MODE", "1")
    settings = load_runtime_settings(test_database_url="sqlite:///:memory:")
    engine = build_engine(settings)
    assert check_database_health(engine).ok is True
    assert pending_versions(engine) == _EXPECTED_MIGRATIONS
    with pytest.raises(RuntimeError, match="Schema comercial desatualizado"):
        assert_schema_current(engine)

    assert run_migrations(engine) == _EXPECTED_MIGRATIONS
    assert run_migrations(engine) == ()
    assert pending_versions(engine) == ()
    assert_schema_current(engine)

    tables = set(inspect(engine).get_table_names())
    for table in (
        "fm_schema_migrations",
        "fm_usuarios_v1",
        "fm_usuario_papeis_v1",
        "fm_credenciais_referencias_v1",
        "fm_segredos_integracoes_v1",
        "fm_auditoria_v1",
        "lojas",
        "fm_unidade_loja_legacy_v1",
        "produtos",
        "vendas",
        "configuracoes_meta",
        "pedidos_v1",
        "obrigacoes_pagamento_v1",
        "estoque_ledger_v1",
        "event_outbox_v1",
        "event_inbox_v1",
        "event_dlq_v1",
        "pdv_finalizacoes_pendentes_v1",
        "fm_servicos_externos_config_v1",
        "mesas_v1",
        "entregas_v1",
        "impressao_jobs_v1",
        "assistente_atendimento_identidade_v1",
        "gerente_ia_eventos_v1",
        "gerente_ia_previews_v1",
        "gerente_ia_resultados_acao_v1",
        "produto_disponibilidade_v1",
        "crm_consentimentos_atuais_v1",
        "crm_rascunhos_campanha_v1",
        "crm_clientes_v1",
        "crm_cliente_contatos_v1",
        "crm_contatos_seguros_v1",
        "crm_cliente_legado_v1",
        "crm_consentimentos_v1",
        "crm_cashback_saldos_v1",
        "crm_cashback_movimentos_v1",
        "delivery_carrinhos_v1",
        "fm_federated_identities_v1",
        "fm_password_recovery_tokens_v1",
    ):
        assert table in tables


def test_password_recovery_history_accepts_google_then_billing_migrations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_TEST_MODE", "1")
    engine = build_engine(load_runtime_settings(test_database_url="sqlite:///:memory:"))

    google_index = _EXPECTED_MIGRATIONS.index("0065_google_federated_identity_v1")
    assert run_migrations(
        engine,
        migrations=DEFAULT_MIGRATIONS[:google_index],
    ) == _EXPECTED_MIGRATIONS[:google_index]
    assert pending_versions(engine) == _EXPECTED_MIGRATIONS[google_index:]

    assert run_migrations(
        engine,
        migrations=DEFAULT_MIGRATIONS[: google_index + 1],
    ) == ("0065_google_federated_identity_v1",)
    assert pending_versions(engine) == (
        "0066_commercial_billing_transaction_identity_v1",
        "0067_commercial_billing_provider_legal_entity_v1",
        "0068_campaign_organic_media_v1",
        "0069_delivery_route_limit_v1",
        "0070_ai_franchise_budget_v1",
        "0071_platform_gemini_reconciliation_v1",
        "0072_stock_nfe_entries_v1",
        "0073_cash_shift_v1",
        "0074_kordena_ai_attendance_quota_v1",
        "0075_legal_acceptances_v1",
        "0076_commercial_billing_sequence_bigint_v1",
        "0077_commercial_trial_15d_v1",
    )

    assert run_migrations(engine) == (
        "0066_commercial_billing_transaction_identity_v1",
        "0067_commercial_billing_provider_legal_entity_v1",
        "0068_campaign_organic_media_v1",
        "0069_delivery_route_limit_v1",
        "0070_ai_franchise_budget_v1",
        "0071_platform_gemini_reconciliation_v1",
        "0072_stock_nfe_entries_v1",
        "0073_cash_shift_v1",
        "0074_kordena_ai_attendance_quota_v1",
        "0075_legal_acceptances_v1",
        "0076_commercial_billing_sequence_bigint_v1",
        "0077_commercial_trial_15d_v1",
    )
    assert pending_versions(engine) == ()


def test_migration_0011_upgrade_downgrade_and_reapply_are_atomic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_TEST_MODE", "1")
    engine = build_engine(load_runtime_settings(test_database_url="sqlite:///:memory:"))
    run_migrations(engine, migrations=DEFAULT_MIGRATIONS[:11])

    assert "fm_servicos_externos_config_v1" in inspect(engine).get_table_names()
    assert rollback_migration(engine, "0011_external_services_config_v1") == (
        "0011_external_services_config_v1"
    )
    assert "fm_servicos_externos_config_v1" not in inspect(engine).get_table_names()
    assert pending_versions(engine) == _EXPECTED_MIGRATIONS[10:]

    assert run_migrations(engine, migrations=DEFAULT_MIGRATIONS[:11]) == (
        "0011_external_services_config_v1",
    )
    assert "fm_servicos_externos_config_v1" in inspect(engine).get_table_names()


def test_rollback_rejeita_migration_nao_reversivel_e_nao_aplicada(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_TEST_MODE", "1")
    engine = build_engine(load_runtime_settings(test_database_url="sqlite:///:memory:"))

    with pytest.raises(RuntimeError, match="nao aplicada"):
        rollback_migration(engine, "0011_external_services_config_v1")
    run_migrations(engine)
    with pytest.raises(RuntimeError, match="nao possui rollback"):
        rollback_migration(engine, "0010_kds_authoritative_runtime_v1")


def test_migration_0013_core_upgrade_downgrade_e_reapply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_runtime_env(monkeypatch)
    monkeypatch.setenv("FM_AI_TEST_MODE", "1")
    engine = build_engine(load_runtime_settings(test_database_url="sqlite:///:memory:"))
    run_migrations(engine, migrations=DEFAULT_MIGRATIONS[:13])

    assert "gerente_ia_previews_v1" in inspect(engine).get_table_names()
    assert rollback_migration(engine, "0013_core_runtime_v1") == "0013_core_runtime_v1"
    assert "gerente_ia_previews_v1" not in inspect(engine).get_table_names()
    assert pending_versions(engine) == _EXPECTED_MIGRATIONS[12:]
    assert run_migrations(engine, migrations=DEFAULT_MIGRATIONS[:13]) == (
        "0013_core_runtime_v1",
    )
    assert "gerente_ia_previews_v1" in inspect(engine).get_table_names()


def _create_source_database(path: Path) -> None:
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE teste (id INTEGER PRIMARY KEY, valor TEXT NOT NULL)")
    connection.execute("INSERT INTO teste(valor) VALUES ('ok')")
    connection.commit()
    connection.close()


def test_sqlite_backup_manifest_and_restore(tmp_path: Path) -> None:
    source = tmp_path / "source.sqlite3"
    backup = tmp_path / "backup.sqlite3"
    restored = tmp_path / "restored.sqlite3"
    _create_source_database(source)

    manifest = backup_database(f"sqlite:///{source}", backup)
    assert manifest.size_bytes > 0
    assert verify_backup(backup).sha256 == manifest.sha256

    restore_database(
        f"sqlite:///{restored}",
        backup,
        confirm_database=str(restored),
    )
    restored_connection = sqlite3.connect(restored)
    try:
        value = restored_connection.execute("SELECT valor FROM teste").fetchone()
    finally:
        restored_connection.close()
    assert value == ("ok",)


def test_retention_keeps_recent_and_last_backup_but_prunes_old_excess(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.sqlite3"
    _create_source_database(source)
    backups: list[Path] = []
    now = datetime(2026, 8, 12, 20, 0, tzinfo=timezone.utc)

    for index, age_days in enumerate((0, 10, 20), start=1):
        path = tmp_path / f"backup-{index}.sqlite3"
        backup_database(f"sqlite:///{source}", path)
        manifest_path = path.with_suffix(path.suffix + ".manifest.json")
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload["created_at"] = (now - timedelta(days=age_days)).isoformat()
        manifest_path.write_text(json.dumps(payload), encoding="utf-8")
        backups.append(path)

    removed = prune_backups(
        tmp_path,
        BackupRetentionPolicy(keep_last=1, max_age_days=5),
        now=now,
    )
    assert set(removed) == {backups[1], backups[2]}
    assert backups[0].exists()
    assert not backups[1].exists()
    assert not backups[2].exists()
