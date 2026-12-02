"""seedtrial-11 共享夹具：性状覆盖与封存闸。

夹具「性状不足三种却封存」= 只保留三种核心性状（缺 T-RS/T-GL），
品种仍能通过 DUS 三柱审查，旧闸只数「≥3 种」因而会放行封存。
"""
from __future__ import annotations

import sqlite3

import db as dbmod
from models import TRAIT_CODES


def get_season(client, auth, code: str = "SQ-2025A") -> dict:
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    return [s for s in seasons if s["code"] == code][0]


def get_variety(client, auth, code: str = "VN-RY-01") -> dict:
    varieties = client.get("/api/trials/varieties", headers=auth).json()["items"]
    return [v for v in varieties if v["code"] == code][0]


def set_trait_kinds(season_id: int, variety_id: int, keep: tuple[str, ...]) -> None:
    """直接裁剪落库性状，只保留 keep 中的核心性状种类。"""
    conn = sqlite3.connect(dbmod.DB_PATH)
    try:
        placeholders = ",".join("?" for _ in keep)
        conn.execute(
            f"""DELETE FROM phenotype_records
                WHERE plot_id IN (
                    SELECT fp.id FROM field_plots fp
                    JOIN trial_entries te ON te.id=fp.entry_id
                    WHERE fp.season_id=? AND te.variety_id=?
                ) AND trait_code NOT IN ({placeholders})""",
            (season_id, variety_id, *keep),
        )
        conn.commit()
    finally:
        conn.close()


def trait_kinds(season_id: int, variety_id: int) -> list[str]:
    conn = sqlite3.connect(dbmod.DB_PATH)
    try:
        rows = conn.execute(
            """SELECT DISTINCT pr.trait_code FROM phenotype_records pr
               JOIN field_plots fp ON fp.id=pr.plot_id
               JOIN trial_entries te ON te.id=fp.entry_id
               WHERE fp.season_id=? AND te.variety_id=?""",
            (season_id, variety_id),
        ).fetchall()
    finally:
        conn.close()
    return sorted(r[0] for r in rows)


def thin_cover(client, auth, keep: tuple[str, ...] = ("T-PH", "T-HD", "T-YL")) -> tuple[dict, dict]:
    """夹具「性状不足三种却封存」：三种核心性状在位，缺两种。"""
    season = get_season(client, auth)
    variety = get_variety(client, auth)
    set_trait_kinds(season["id"], variety["id"], keep)
    kinds = trait_kinds(season["id"], variety["id"])
    assert len(kinds) == len(keep) == 3, kinds
    assert set(kinds) < set(TRAIT_CODES), kinds
    return season, variety


def complete_cover(client, auth) -> tuple[dict, dict]:
    season = get_season(client, auth)
    variety = get_variety(client, auth)
    assert set(TRAIT_CODES) <= set(trait_kinds(season["id"], variety["id"]))
    return season, variety


def make_review(client, auth, season: dict, variety: dict) -> int:
    r = client.post(
        "/api/dus/reviews",
        headers=auth,
        json={
            "season_id": season["id"],
            "variety_id": variety["id"],
            "specificity": 0.9,
            "uniformity": 0.88,
            "stability": 0.82,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def dus_row(dus_id: int) -> dict:
    conn = sqlite3.connect(dbmod.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM dus_reviews WHERE id=?", (dus_id,)).fetchone()
    finally:
        conn.close()
    return dict(row)


def force_dus_status(dus_id: int, status: str, sealed_at: str | None = None, sealed_by: str | None = None) -> None:
    conn = sqlite3.connect(dbmod.DB_PATH)
    try:
        conn.execute(
            "UPDATE dus_reviews SET status=?, sealed_at=?, sealed_by=? WHERE id=?",
            (status, sealed_at, sealed_by, dus_id),
        )
        conn.commit()
    finally:
        conn.close()


def formal_count(client, auth, season: dict, variety: dict) -> int:
    rows = client.get(f"/api/certificates?season_id={season['id']}", headers=auth).json()["items"]
    return sum(
        1
        for c in rows
        if c["variety_id"] == variety["id"] and c["cert_kind"] == "formal"
    )


def coverage_row(client, auth, season: dict, variety: dict) -> dict:
    rows = client.get(f"/api/reports/season/{season['id']}/coverage", headers=auth).json()["rows"]
    return [r for r in rows if r["variety_code"] == variety["code"]][0]


def audit_items(client, auth) -> list[dict]:
    return client.get("/api/audit/logs?limit=300", headers=auth).json()["items"]


def hold_coverage_seal_lock(season_id: int, variety_id: int, holder: str) -> str:
    key = f"覆盖封存互斥:{season_id}:{variety_id}"
    conn = sqlite3.connect(dbmod.DB_PATH)
    try:
        conn.execute(
            """INSERT INTO row_locks(lock_key,holder,acquired_at,ttl_seconds)
               VALUES (?,?,?,?) ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder""",
            (key, holder, "2026-01-01T00:00:00+00:00", 600),
        )
        conn.commit()
    finally:
        conn.close()
    return key
