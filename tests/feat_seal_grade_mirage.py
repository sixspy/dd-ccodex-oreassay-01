"""封样出证闸案 · oreassay-01 · 测乙（总览假绿）。

失败测乙：总览/证册把草稿封样证当成已出证齐套假绿。
钉死口径：封样状态与证册须同事务联查并跨表账实——
草稿样上挂着正式证必须显红（账实不符），不得假绿齐套。
"""
from __future__ import annotations

import os
import sqlite3
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod

dbmod.DB_PATH = ROOT / "data" / "test_seal_grade_mirage.db"
if dbmod.DB_PATH.exists():
    dbmod.DB_PATH.unlink()

from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _login(client, username="assayer", password="assay123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _plant_official_on_draft(cert_code: str) -> int:
    """直改库种错账：草稿样 SMP-CU-002(id=2) 上挂一行正式证。"""
    conn = sqlite3.connect(dbmod.DB_PATH)
    cur = conn.execute(
        "INSERT INTO grade_certs(code,sample_id,assay_run_id,cert_kind,status,cu_grade,fe_grade,au_grade,"
        "issued_at,issued_by,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (cert_code, 2, None, "official", "active", 21.8, 17.5, 0.1, time.time(), "assayer", "错账桩"),
    )
    conn.commit()
    cid = cur.lastrowid
    conn.close()
    return cid


def _unplant(cert_id: int) -> None:
    conn = sqlite3.connect(dbmod.DB_PATH)
    conn.execute("DELETE FROM grade_certs WHERE id=?", (cert_id,))
    conn.commit()
    conn.close()


def test_overview_flags_draft_sample_cert_not_fake_green(client):
    """草稿样上的正式证：联查总览必须显红，证册行必须带账实不符标记。"""
    h = _login(client)
    cert_code = f"GC-MIRAGE-{uuid.uuid4().hex[:8]}"
    # 先核净窗：账实相符时联查总览须为 ok
    r0 = client.get("/api/grades/reconcile", headers=h)
    assert r0.status_code == 200, r0.text
    body0 = r0.json()
    assert body0["ok"] is True, f"净窗联查须 ok，实得 {body0}"
    assert body0["official_on_unsealed"] == 0

    cid = _plant_official_on_draft(cert_code)
    try:
        # 联查总览：草稿样挂正式证必须显红，且给出封样号↔证号对照
        r = client.get("/api/grades/reconcile", headers=h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is False, "草稿样挂正式证：联查总览不得假绿"
        assert body["official_on_unsealed"] >= 1
        pair = [p for p in body["pairs"] if p["cert_code"] == cert_code]
        assert pair, "联查须列出封样号↔证号对照"
        assert pair[0]["sample_code"] == "SMP-CU-002"
        assert pair[0]["sample_status"] == "draft"
        # 证册行：必须带封样态与账实标记，不得把草稿样证当成齐套绿行
        row = [g for g in client.get("/api/grades", headers=h).json() if g["code"] == cert_code]
        assert row, "证册查不到错账行"
        assert row[0]["sample_status"] == "draft", "证册行须联查封样态"
        assert row[0]["ledger_ok"] is False or row[0]["ledger_ok"] == 0, "错账行不得假绿"
    finally:
        _unplant(cid)

    # 清账后联查总览回绿
    r2 = client.get("/api/grades/reconcile", headers=h)
    assert r2.status_code == 200
    assert r2.json()["ok"] is True
    assert r2.json()["official_on_unsealed"] == 0
