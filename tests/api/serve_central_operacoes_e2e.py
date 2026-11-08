"""Ephemeral E2E FastAPI server with a real migrated SQLite database.

Only for local CI: creates a TEST tenant/operator/product/order and hosts the
actual FastAPI application. Never runs against an external DB or deployment.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest
import uvicorn
from fastapi.testclient import TestClient
from tests.api.test_central_pedidos_http_contract import (
    _infra, _login, _criar_pedido_pdv,
)

if os.getenv("KORDENA_DEMO_ISOLATED") != "1":
    raise RuntimeError("Servidor de demonstração permitido apenas em ambiente isolado.")

# O servidor concorrente precisa de conexoes distintas. O SQLite em memoria
# com StaticPool compartilha um unico cursor e corrompe leituras simultaneas.
# O banco temporario existe somente durante este processo de teste isolado.
with TemporaryDirectory(prefix="kordena-central-e2e-") as folder:
    patch = pytest.MonkeyPatch()
    try:
        database_url = f"sqlite:///{(Path(folder) / 'central-operacoes.sqlite3').as_posix()}"
        client: TestClient = _infra(patch, database_url=database_url)
        _login(client)
        created = _criar_pedido_pdv(client)
        order_id = created["comanda"]["pedido_id"]
        print(f"E2E seeded isolated order {order_id}", flush=True)
        uvicorn.run(client.app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")), log_level="warning")
    finally:
        patch.undo()
