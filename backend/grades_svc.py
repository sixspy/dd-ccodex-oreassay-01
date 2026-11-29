"""品位证出具。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list, record_change
from locks import SEAL_GRADE_MUTEX, record_contention, release, try_acquire
from policies import count_official_certs, require_sample_sealed

router = APIRouter(prefix="/api/grades", tags=["grades"])

# H3 备择：影子品位草案升正路径可在后续实现；当前强制未封样零增正式证。


class GradeBody(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    sample_id: int
    assay_run_id: int
    cu_grade: float = 0
    fe_grade: float = 0
    au_grade: float = 0
    note: str = ""


@router.get("")
def list_grades(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(
            conn.execute(
                "SELECT g.*, s.code sample_code, s.status sample_status, "
                "CASE WHEN g.cert_kind='official' AND g.status='active' AND s.status!='sealed' "
                "THEN 0 ELSE 1 END ledger_ok "
                "FROM grade_certs g "
                "JOIN sample_seals s ON s.id=g.sample_id ORDER BY g.id DESC"
            ).fetchall()
        )


@router.get("/reconcile")
def reconcile_seal_grade(user=Depends(current_user)):
    """封样状态↔品位证正式册：同事务联查、跨表账实；草稿样挂正式证显红不假绿。"""
    with connect() as conn:
        pairs = rows_to_list(
            conn.execute(
                "SELECT g.id cert_id, g.code cert_code, s.id sample_id, s.code sample_code, "
                "s.status sample_status FROM grade_certs g "
                "JOIN sample_seals s ON s.id=g.sample_id "
                "WHERE g.cert_kind='official' AND g.status='active' AND s.status!='sealed' "
                "ORDER BY g.id"
            ).fetchall()
        )
        return {
            "ok": not pairs,
            "scope": "封样状态↔品位证正式册 跨表账实",
            "official_active": count_official_certs(conn),
            "official_on_unsealed": len(pairs),
            "pairs": pairs,
        }


@router.get("/{cert_id}")
def get_grade(cert_id: int, user=Depends(current_user)):
    with connect() as conn:
        row = conn.execute("SELECT * FROM grade_certs WHERE id=?", (cert_id,)).fetchone()
        if not row:
            raise HTTPException(404, "品位证不存在")
        return row_to_dict(row)


@router.post("/official")
def issue_grade_cert(body: GradeBody, user=Depends(require_roles("assayer", "admin"))):
    """甲路径：未封样整笔拒写回滚；封样出证互斥，落败方只记争用事件。"""
    with connect() as conn:
        # 封样出证闸：BEGIN IMMEDIATE 串行化，封样态与证册同事务联查、跨表账实
        conn.execute("BEGIN IMMEDIATE")
        sample = conn.execute("SELECT * FROM sample_seals WHERE id=?", (body.sample_id,)).fetchone()
        if not sample:
            raise HTTPException(404, "矿样不存在")
        before = count_official_certs(conn)
        if sample["status"] != "sealed":
            after = count_official_certs(conn)
            if after != before:
                conn.rollback()
                raise HTTPException(500, "正式证计数异常")
            # 甲路径：未封样整笔拒写回滚，正式册零增；拒写留痕封样号↔证号对照与拒因
            audit(
                conn,
                user["username"],
                "grade.reject_unsealed",
                body.code,
                f"拒因：封样未封条（{sample['status']}）；"
                f"封样号{sample['code']}↔证号{body.code}；整笔拒写回滚，正式册零增",
            )
            conn.commit()
            raise HTTPException(409, "须先封样冻结方可出具正式品位证")
        assay = conn.execute("SELECT * FROM assay_runs WHERE id=?", (body.assay_run_id,)).fetchone()
        if not assay or assay["sample_id"] != body.sample_id:
            raise HTTPException(404, "化验单与样品不匹配")
        if assay["status"] != "completed":
            raise HTTPException(409, "化验未完成")
        if conn.execute("SELECT id FROM grade_certs WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "证号重复")
        # 互斥闸：同一样品正式证在册唯一；落败方只记争用事件，正式成功位禁写
        existing = conn.execute(
            "SELECT code FROM grade_certs WHERE sample_id=? AND cert_kind='official' AND status='active' "
            "ORDER BY id DESC LIMIT 1",
            (body.sample_id,),
        ).fetchone()
        if existing:
            record_contention(
                conn,
                SEAL_GRADE_MUTEX,
                user["username"],
                f"封样号{sample['code']}在册正式证{existing['code']}；证号{body.code}争用落败",
            )
            audit(
                conn,
                user["username"],
                "grade.contention",
                body.code,
                f"封样出证互斥：封样号{sample['code']}↔在册证号{existing['code']}；"
                f"{body.code}落败，正式成功位禁写",
            )
            conn.commit()
            raise HTTPException(409, f"封样出证互斥：{sample['code']} 已有在册正式证 {existing['code']}")
        if not try_acquire(conn, SEAL_GRADE_MUTEX, user["username"], f"封样号{sample['code']}出证"):
            record_contention(conn, SEAL_GRADE_MUTEX, user["username"], f"证号{body.code}抢锁落败")
            conn.commit()
            raise HTTPException(409, "封样出证互斥：写路径被占用")
        cu = body.cu_grade if body.cu_grade else (assay["cu_pct"] or 0)
        fe = body.fe_grade if body.fe_grade else (assay["fe_pct"] or 0)
        au = body.au_grade if body.au_grade else (assay["au_gpt"] or 0)
        cur = conn.execute(
            "INSERT INTO grade_certs(code,sample_id,assay_run_id,cert_kind,status,cu_grade,fe_grade,au_grade,"
            "issued_at,issued_by,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                body.code,
                body.sample_id,
                body.assay_run_id,
                "official",
                "active",
                cu,
                fe,
                au,
                time.time(),
                user["username"],
                body.note,
            ),
        )
        cid = cur.lastrowid
        after = count_official_certs(conn)
        if after != before + 1:
            conn.rollback()
            raise HTTPException(500, "正式证写入失败")
        audit(conn, user["username"], "grade.official", body.code, f"Cu {cu}%")
        record_change(conn, "grade_certs", cid, "cert_kind", "", "official", user["username"])
        release(conn, SEAL_GRADE_MUTEX, user["username"])
        conn.commit()
        return get_grade(cid, user)


@router.post("/shadow")
def draft_shadow_grade(body: GradeBody, user=Depends(require_roles("assayer", "admin"))):
    """影子草案：允许未封样录入，不计入正式交割口径。"""
    with connect() as conn:
        if conn.execute("SELECT id FROM grade_certs WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "证号重复")
        cur = conn.execute(
            "INSERT INTO grade_certs(code,sample_id,assay_run_id,cert_kind,status,cu_grade,fe_grade,au_grade,"
            "issued_at,issued_by,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                body.code,
                body.sample_id,
                body.assay_run_id,
                "shadow",
                "active",
                body.cu_grade,
                body.fe_grade,
                body.au_grade,
                time.time(),
                user["username"],
                body.note,
            ),
        )
        conn.commit()
        return get_grade(cur.lastrowid, user)