"""审定证书：正式须已封存 DUS；支持影子草案与升正。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, sealed_dus_for_variety, write_audit
from i18n_labels import decorate_cert_item
from locks_svc import cover_seal_lock_key, release_conn, try_acquire_conn

router = APIRouter(tags=["certificate"])


class FormalCertIn(BaseModel):
    season_id: int
    variety_id: int
    conclusion: str = Field(min_length=2, max_length=200)


class DraftCertIn(BaseModel):
    season_id: int
    variety_id: int
    conclusion: str = Field(min_length=2, max_length=200)


class PromoteIn(BaseModel):
    season_id: int
    variety_id: int


def _next_cert_no(conn, season_id: int) -> str:
    n = conn.execute(
        "SELECT COUNT(*) c FROM certificates WHERE season_id=? AND cert_kind='formal'",
        (season_id,),
    ).fetchone()["c"]
    return f"CERT-{season_id}-{n + 1:04d}"


def _formal_slot_count(conn, season_id: int, variety_id: int) -> int:
    return conn.execute(
        """SELECT COUNT(*) c FROM certificates
           WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
        (season_id, variety_id),
    ).fetchone()["c"]


def _contention_trace(conn, user: str, lock_key: str, path: str, extra: dict | None = None) -> None:
    payload = {"path": path}
    if extra:
        payload.update(extra)
    write_audit(conn, user, "覆盖锁争用", lock_key, payload)


@router.get("/api/certificates")
def list_certs(authorization: AuthHeader, season_id: int | None = None):
    require_user(authorization)
    with connect() as conn:
        if season_id:
            rows = conn.execute(
                """SELECT c.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM certificates c
                   JOIN varieties v ON v.id=c.variety_id
                   JOIN trial_seasons ts ON ts.id=c.season_id
                   WHERE c.season_id=? ORDER BY c.id DESC""",
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT c.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM certificates c
                   JOIN varieties v ON v.id=c.variety_id
                   JOIN trial_seasons ts ON ts.id=c.season_id
                   ORDER BY c.id DESC LIMIT 200"""
            ).fetchall()
    return {"items": [decorate_cert_item(dict(r)) for r in rows]}


@router.post("/api/certificates/draft")
def draft_cert(body: DraftCertIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (body.season_id, body.variety_id, None, None, "draft", body.conclusion, now_iso(), user),
        )
        write_audit(conn, user, "审定草案", f"var:{body.variety_id}", {})
        conn.commit()
    return {"id": cur.lastrowid, "cert_kind": "draft"}


@router.post("/api/certificates/promote")
def promote_draft(body: PromoteIn, authorization: AuthHeader):
    """草案升正：与 DUS 封存、正式发证共用「覆盖封存互斥」事务闸。

    并发两路只允许一路写入正式位；败方仅落「覆盖锁争用」痕并 409，
    草案保持 draft，正式证书零增。
    """
    user = require_dispatcher(authorization)
    lock_key = cover_seal_lock_key(body.season_id, body.variety_id)
    conn = connect()
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("BEGIN IMMEDIATE")
        sealed = sealed_dus_for_variety(conn, body.season_id, body.variety_id)
        if not sealed:
            raise HTTPException(409, "无已封存 DUS，不可升正审定证")
        if not try_acquire_conn(conn, lock_key, user):
            _contention_trace(conn, user, lock_key, "promote", {"reason": "lock_held"})
            conn.commit()
            raise HTTPException(409, "覆盖封存互斥被他人持有，正式封存位禁写")
        if _formal_slot_count(conn, body.season_id, body.variety_id) > 0:
            release_conn(conn, lock_key, user)
            _contention_trace(
                conn,
                user,
                lock_key,
                "promote",
                {"reason": "formal_slot_taken", "dus_id": sealed["id"]},
            )
            conn.commit()
            raise HTTPException(409, "该品种正式审定位已被另一路写入，覆盖封存互斥败方禁写")
        drafts = conn.execute(
            """SELECT * FROM certificates WHERE season_id=? AND variety_id=? AND cert_kind='draft'""",
            (body.season_id, body.variety_id),
        ).fetchall()
        if not drafts:
            raise HTTPException(404, "无可升正草案")
        promoted = 0
        cert_no = _next_cert_no(conn, body.season_id)
        for d in drafts:
            conn.execute(
                """UPDATE certificates SET cert_kind='formal', dus_id=?, cert_no=?, created_by=?
                   WHERE id=?""",
                (sealed["id"], f"{cert_no}-P{d['id']}", user, d["id"]),
            )
            promoted += 1
        write_audit(conn, user, "草案升正", f"season:{body.season_id}", {"count": promoted, "lock_key": lock_key})
        release_conn(conn, lock_key, user)
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"promoted": promoted}


@router.post("/api/certificates/post_formal")
def post_formal(body: FormalCertIn, authorization: AuthHeader):
    """正式发证：未封存 DUS 则整笔拒写，正式证零增。

    甲路径同闸：覆盖封存互斥 + 正式位唯一守卫在同一事务内判定，
    并发两路只有一路落正式戳，败方只记覆盖锁争用痕。
    """
    user = require_dispatcher(authorization)
    lock_key = cover_seal_lock_key(body.season_id, body.variety_id)
    conn = connect()
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("BEGIN IMMEDIATE")
        sealed = sealed_dus_for_variety(conn, body.season_id, body.variety_id)
        if not sealed:
            raise HTTPException(409, "未封存 DUS，禁止正式审定证回写")
        if not try_acquire_conn(conn, lock_key, user):
            _contention_trace(conn, user, lock_key, "post_formal", {"reason": "lock_held"})
            conn.commit()
            raise HTTPException(409, "覆盖封存互斥被他人持有，正式封存位禁写")
        before = _formal_slot_count(conn, body.season_id, body.variety_id)
        if before > 0:
            release_conn(conn, lock_key, user)
            _contention_trace(
                conn,
                user,
                lock_key,
                "post_formal",
                {"reason": "formal_slot_taken", "formal_before": before, "dus_id": sealed["id"]},
            )
            conn.commit()
            raise HTTPException(409, "该品种已有正式审定证，覆盖封存互斥争用败方禁写")
        cert_no = _next_cert_no(conn, body.season_id)
        cur = conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                body.season_id,
                body.variety_id,
                sealed["id"],
                cert_no,
                "formal",
                body.conclusion,
                now_iso(),
                user,
            ),
        )
        after = before + 1
        write_audit(
            conn,
            user,
            "正式审定发证",
            cert_no,
            {"before": before, "after": after, "dus_id": sealed["id"], "lock_key": lock_key},
        )
        release_conn(conn, lock_key, user)
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {
        "id": cur.lastrowid,
        "cert_no": cert_no,
        "formal_before": before,
        "formal_after": after,
        "dus_id": sealed["id"],
    }
