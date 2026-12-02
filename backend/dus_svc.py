"""DUS 审查与封存。"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, write_audit, write_history
from models import DUS_PILLARS, score_ok
from i18n_labels import decorate_dus_item
from locks_svc import cover_seal_lock_key, release_conn, try_acquire_conn
from phenotype_svc import variety_coverage
from season_rules import assert_ready_for_dus_seal

router = APIRouter(tags=["dus"])


class DusIn(BaseModel):
    season_id: int
    variety_id: int
    specificity: float = Field(ge=0, le=1)
    uniformity: float = Field(ge=0, le=1)
    stability: float = Field(ge=0, le=1)
    notes: str = ""


@router.get("/api/dus")
def list_dus(authorization: AuthHeader, season_id: int | None = None):
    require_user(authorization)
    with connect() as conn:
        if season_id:
            rows = conn.execute(
                """SELECT d.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM dus_reviews d
                   JOIN varieties v ON v.id=d.variety_id
                   JOIN trial_seasons ts ON ts.id=d.season_id
                   WHERE d.season_id=? ORDER BY d.id DESC""",
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT d.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM dus_reviews d
                   JOIN varieties v ON v.id=d.variety_id
                   JOIN trial_seasons ts ON ts.id=d.season_id
                   ORDER BY d.id DESC LIMIT 200"""
            ).fetchall()
        items = []
        for r in rows:
            item = decorate_dus_item(dict(r))
            cov = variety_coverage(conn, r["season_id"], r["variety_id"])
            item["coverage_complete"] = cov["complete"]
            item["coverage_mismatch"] = item["status"] == "sealed" and not cov["complete"]
            item["trait_kinds"] = cov["trait_kinds"]
            item["required_count"] = cov["required_count"]
            item["missing_traits"] = cov["missing"]
            items.append(item)
    return {"items": items}


@router.post("/api/dus/reviews")
def upsert_review(body: DusIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    detail = {
        "pillars": {
            "specificity": body.specificity,
            "uniformity": body.uniformity,
            "stability": body.stability,
        },
        "pass_flags": {p: score_ok(p, getattr(body, p)) for p in DUS_PILLARS},
        "notes": body.notes,
    }
    status = "reviewing"
    if all(detail["pass_flags"].values()):
        status = "reviewing"
    else:
        status = "rejected"
    with connect() as conn:
        exists = conn.execute(
            "SELECT id, status FROM dus_reviews WHERE season_id=? AND variety_id=?",
            (body.season_id, body.variety_id),
        ).fetchone()
        if exists and exists["status"] == "sealed":
            raise HTTPException(409, "DUS 已封存，禁止改口")
        payload = json.dumps(detail, ensure_ascii=False)
        if exists:
            conn.execute(
                """UPDATE dus_reviews SET specificity=?, uniformity=?, stability=?, status=?,
                   detail_json=?, sealed_at=NULL, sealed_by=NULL WHERE id=?""",
                (body.specificity, body.uniformity, body.stability, status, payload, exists["id"]),
            )
            rid = exists["id"]
        else:
            cur = conn.execute(
                """INSERT INTO dus_reviews(season_id,variety_id,specificity,uniformity,stability,
                   status,detail_json,created_at) VALUES (?,?,?,?,?,?,?,?)""",
                (
                    body.season_id,
                    body.variety_id,
                    body.specificity,
                    body.uniformity,
                    body.stability,
                    status,
                    payload,
                    now_iso(),
                ),
            )
            rid = cur.lastrowid
        write_audit(conn, user, "DUS审查", f"dus:{rid}", detail["pass_flags"])
        conn.commit()
    return {"id": rid, "status": status, "detail": detail}


@router.post("/api/dus/{dus_id}/seal")
def seal_dus(dus_id: int, authorization: AuthHeader):
    """甲路径：覆盖齐套核验与正式封存戳同事务。

    覆盖不足则事务失败、无新戳；「覆盖封存互斥」被持时只留争用痕，
    正式封存位禁写。
    """
    user = require_dispatcher(authorization)
    conn = connect()
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM dus_reviews WHERE id=?", (dus_id,)).fetchone()
        if not row:
            raise HTTPException(404, "DUS 审查不存在")
        if row["status"] == "sealed":
            raise HTTPException(409, "DUS 已封存")
        if row["status"] == "rejected":
            raise HTTPException(409, "未通过审查不可封存")
        for p in DUS_PILLARS:
            if not score_ok(p, float(row[p])):
                raise HTTPException(409, f"DUS 柱 {p} 未达标")
        lock_key = cover_seal_lock_key(row["season_id"], row["variety_id"])
        if not try_acquire_conn(conn, lock_key, user):
            write_audit(conn, user, "覆盖锁争用", lock_key, {"dus_id": dus_id, "path": "dus_seal"})
            conn.commit()
            raise HTTPException(409, "覆盖封存互斥被他人持有，禁止写入封存位")
        coverage = variety_coverage(conn, row["season_id"], row["variety_id"])
        n = conn.execute(
            """SELECT COUNT(*) c FROM phenotype_records pr
               JOIN field_plots fp ON fp.id=pr.plot_id
               JOIN trial_entries te ON te.id=fp.entry_id
               WHERE fp.season_id=? AND te.variety_id=?""",
            (row["season_id"], row["variety_id"]),
        ).fetchone()["c"]
        reps = conn.execute(
            """SELECT COUNT(DISTINCT fp.replicate_no) c FROM field_plots fp
               JOIN trial_entries te ON te.id=fp.entry_id
               WHERE fp.season_id=? AND te.variety_id=?""",
            (row["season_id"], row["variety_id"]),
        ).fetchone()["c"]
        assert_ready_for_dus_seal(n, coverage["trait_kinds"], reps, coverage["missing"])
        conn.execute(
            """UPDATE dus_reviews SET status='sealed', sealed_at=?, sealed_by=? WHERE id=?""",
            (now_iso(), user, dus_id),
        )
        write_history(conn, "dus_reviews", dus_id, "status", row["status"], "sealed", user)
        write_audit(conn, user, "封存DUS", f"dus:{dus_id}", {"covered": coverage["covered"]})
        release_conn(conn, lock_key, user)
        conn.commit()
        return {"id": dus_id, "status": "sealed"}
    except HTTPException:
        conn.rollback()
        raise
    finally:
        conn.close()
