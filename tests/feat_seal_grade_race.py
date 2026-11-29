"""封样出证闸案 · oreassay-01 · 测丙（并发争用）。

争用失败测：两路抢「封样出证互斥」无锁双成。
钉死口径：并发争用占位键「封样出证互斥」；抢锁落败方只记争用事件，
正式成功位禁写（败方零正式改）；同一样品正式证在册唯一。
"""
from __future__ import annotations

import os
import threading
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod

dbmod.DB_PATH = ROOT / "data" / "test_seal_grade_race.db"
if dbmod.DB_PATH.exists():
    dbmod.DB_PATH.unlink()

from app import app  # noqa: E402

MUTEX_KEY = "封样出证互斥"


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _login(client, username="assayer", password="assay123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _fresh_sealed_sample_with_assay(client, h):
    """新起矿批→样票→封样→化验完成，返回 (sample_id, assay_id)。"""
    tag = uuid.uuid4().hex[:8]
    lot = client.post(
        "/api/lots",
        headers=h,
        json={"code": f"LOT-RACE-{tag}", "mine_id": 1, "ore_kind": "铜精矿", "gross_tonnes": 500},
    ).json()
    smp = client.post(
        "/api/samples",
        headers=h,
        json={"code": f"SMP-RACE-{tag}", "lot_id": lot["id"], "weight_kg": 2.0},
    ).json()
    r = client.post(f"/api/samples/{smp['id']}/seal", headers=h)
    assert r.status_code == 200, r.text
    asy = client.post(
        "/api/assays",
        headers=h,
        json={"code": f"ASY-RACE-{tag}", "sample_id": smp["id"], "bench_id": 1},
    ).json()
    r = client.post(f"/api/assays/{asy['id']}/complete", headers=h, json={"cu_pct": 21.5})
    assert r.status_code == 200, r.text
    return smp["id"], asy["id"]


def race_seal_issue_grade(client, headers, sample_id, assay_run_id, code_a, code_b):
    """并发双请求脚本：两路同刻抢出同一矿样的正式品位证。"""
    barrier = threading.Barrier(2)
    results = []

    def fire(code):
        barrier.wait()
        r = client.post(
            "/api/grades/official",
            headers=headers,
            json={"code": code, "sample_id": sample_id, "assay_run_id": assay_run_id},
        )
        results.append((code, r.status_code))

    ta = threading.Thread(target=fire, args=(code_a,))
    tb = threading.Thread(target=fire, args=(code_b,))
    ta.start()
    tb.start()
    ta.join()
    tb.join()
    return sorted(results)


def _contention_events(client, h):
    rows = client.get("/api/locks", headers=h).json()
    return [e for e in rows if e["resource_key"] == MUTEX_KEY and e["action"] == "contend"]


def test_race_seal_issue_grade(client):
    """两路抢「封样出证互斥」：恰一成一败，败方只记争用事件、零正式改。"""
    h = _login(client)
    sample_id, assay_id = _fresh_sealed_sample_with_assay(client, h)
    tag = uuid.uuid4().hex[:8]
    code_a, code_b = f"GC-RACE-A-{tag}", f"GC-RACE-B-{tag}"

    results = race_seal_issue_grade(client, h, sample_id, assay_id, code_a, code_b)

    statuses = sorted(s for _, s in results)
    assert statuses == [200, 409], f"两路抢锁须恰一成一败，实得 {results}"
    # 正式册：该样恰落一证（无锁双成禁止）
    rows = client.get("/api/grades", headers=h).json()
    mine = [
        g for g in rows
        if g["sample_id"] == sample_id and g["cert_kind"] == "official" and g["status"] == "active"
    ]
    assert len(mine) == 1, f"同一样品正式证在册须唯一，实得 {len(mine)}"
    # 败方零正式改：落败证号不得出现在证册
    winner_code = mine[0]["code"]
    loser_code = code_b if winner_code == code_a else code_a
    assert not [g for g in rows if g["code"] == loser_code], "败方正式成功位禁写"
    # 落败方只记争用事件：锁台账留「封样出证互斥」contend 一笔
    events = _contention_events(client, h)
    assert events, "抢锁落败方只记争用事件：锁台账缺「封样出证互斥」contend 记录"


def test_sequential_second_official_also_loses(client):
    """同一样品第二笔正式证（非并发）同样落败：只记争用事件。"""
    h = _login(client)
    sample_id, assay_id = _fresh_sealed_sample_with_assay(client, h)
    tag = uuid.uuid4().hex[:8]
    first = f"GC-SEQ-1-{tag}"
    second = f"GC-SEQ-2-{tag}"
    r1 = client.post(
        "/api/grades/official",
        headers=h,
        json={"code": first, "sample_id": sample_id, "assay_run_id": assay_id},
    )
    assert r1.status_code == 200, r1.text
    r2 = client.post(
        "/api/grades/official",
        headers=h,
        json={"code": second, "sample_id": sample_id, "assay_run_id": assay_id},
    )
    assert r2.status_code == 409, f"第二笔正式证须落败，实得 {r2.status_code}"
    rows = client.get("/api/grades", headers=h).json()
    assert not [g for g in rows if g["code"] == second], "败方零正式改"
    events = [e for e in _contention_events(client, h) if second in (e["reason"] + e["holder"])]
    assert events, "落败方须留「封样出证互斥」争用事件"
