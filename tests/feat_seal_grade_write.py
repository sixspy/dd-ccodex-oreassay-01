"""封样出证闸案 · oreassay-01 · 测甲（写路径闸）。

夹具钉死：SMP-CU-001 未 sealed 直接 issue GC-CU-9001。
口径甲路径：未封样出证走整笔拒写回滚，品位证正式册计数不得上涨；
拒写须留痕——封样号与证号对照、拒因写清，交班可查；
禁折中双写（拒写不得暗落影子草案），禁改封样态闪烁糊弄。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod

dbmod.DB_PATH = ROOT / "data" / "test_seal_grade_write.db"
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


def _official_certs(client, headers):
    rows = client.get("/api/grades", headers=headers).json()
    return [g for g in rows if g["cert_kind"] == "official" and g["status"] == "active"]


def _set_sample1_draft():
    """把 SMP-CU-001 拨回未封样案发态（直改库模拟错账，测后必须恢复）。"""
    conn = sqlite3.connect(dbmod.DB_PATH)
    conn.row_factory = sqlite3.Row
    saved = conn.execute(
        "SELECT status, sealed_at, sealed_by FROM sample_seals WHERE id=1"
    ).fetchone()
    conn.execute(
        "UPDATE sample_seals SET status='draft', sealed_at=NULL, sealed_by=NULL WHERE id=1"
    )
    conn.commit()
    conn.close()
    return dict(saved)


def _restore_sample1(saved):
    conn = sqlite3.connect(dbmod.DB_PATH)
    conn.execute(
        "UPDATE sample_seals SET status=?, sealed_at=?, sealed_by=? WHERE id=1",
        (saved["status"], saved["sealed_at"], saved["sealed_by"]),
    )
    conn.commit()
    conn.close()


def test_unsealed_official_rejected_full_rollback_with_audit(client):
    """夹具：SMP-CU-001 未 sealed 直接 issue GC-CU-9001。

    甲路径口径：整笔拒写回滚，正式册计数零增；拒写留痕封样号↔证号对照与拒因。
    """
    h = _login(client)
    saved = _set_sample1_draft()
    try:
        before = len(_official_certs(client, h))
        r = client.post(
            "/api/grades/official",
            headers=h,
            json={"code": "GC-CU-9001", "sample_id": 1, "assay_run_id": 1, "cu_grade": 22.35},
        )
        assert r.status_code == 409, r.text
        assert "封样" in r.json()["detail"]
        # 正式册计数不得上涨（整笔回滚）
        after = len(_official_certs(client, h))
        assert after == before, "未封样出证：正式册计数不得上涨"
        # 证号 GC-CU-9001 不得多出新行（原册行保持原样）
        rows = [g for g in client.get("/api/grades", headers=h).json() if g["code"] == "GC-CU-9001"]
        assert len(rows) == 1 and rows[0]["id"] == 1, "拒写不得改写/新增证册行"
        # 拒写留痕：封样号↔证号对照 + 拒因，交班可查
        audits = client.get("/api/audit", headers=h, params={"action": "grade.reject"}).json()
        hits = [
            a for a in audits
            if a["target"] == "GC-CU-9001" and "SMP-CU-001" in a["detail"] and "拒因" in a["detail"]
        ]
        assert hits, "拒写须留痕：封样号 SMP-CU-001 ↔ 证号 GC-CU-9001 对照与拒因"
    finally:
        _restore_sample1(saved)


def test_rejection_no_shadow_dual_write_no_seal_flicker(client):
    """禁折中双写：拒写后不得暗落影子草案；禁改封样态闪烁糊弄。"""
    h = _login(client)
    saved = _set_sample1_draft()
    try:
        r = client.post(
            "/api/grades/official",
            headers=h,
            json={"code": "GC-CU-9001", "sample_id": 1, "assay_run_id": 1, "cu_grade": 22.35},
        )
        assert r.status_code == 409, r.text
        rows = [g for g in client.get("/api/grades", headers=h).json() if g["code"] == "GC-CU-9001"]
        assert len(rows) == 1, "禁折中双写：拒写不得另落影子/正式行"
        assert rows[0]["cert_kind"] != "shadow", "原册行不得被改成影子草案"
        # 封样态不得被闪烁糊弄（拒写不得顺手把样拨成已封）
        smp = client.get("/api/samples/1", headers=h).json()
        assert smp["status"] == "draft", "禁改封样态闪烁糊弄：拒写后样票仍为未封"
        assert smp["sealed_at"] is None
    finally:
        _restore_sample1(saved)
