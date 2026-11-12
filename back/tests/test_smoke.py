"""Test de fumee : verifie que les modules principaux se chargent."""
from __future__ import annotations


def test_settings_loads():
    from config.settings import settings
    assert settings is not None
    assert settings.migration.batch_size_default > 0


def test_logging_setup():
    from config.logging import get_logger, setup_logging
    setup_logging()
    log = get_logger("tests")
    log.info("smoke_ok")


def test_dryrun_client_works():
    from config.settings import ClickHouseMode, ClickHouseSettings
    from core.clickhouse_connector import DryRunClient, make_client

    cfg = ClickHouseSettings(mode=ClickHouseMode.dryrun)
    client = make_client(cfg)
    assert isinstance(client, DryRunClient)
    status = client.test_connection()
    assert status.ok is True
    assert status.mode == "dryrun"
