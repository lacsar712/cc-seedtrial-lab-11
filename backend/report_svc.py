"""试验季报表：性状覆盖、DUS 进度、证书账实对照。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from auth import AuthHeader, require_user
from db import connect
from models import TRAIT_CODES
from phenotype_svc import variety_coverage
from policies import dus_pillar_labels

router = APIRouter(tags=["report"])


@router.get("/api/reports/season/{season_id}/coverage")
def phenotype_coverage(season_id: int, authorization: AuthHeader):
    """季覆盖报表：与性状记载服务/DUS 封存闸共用 variety_coverage 同一口径。"""
    require_user(authorization)
    with connect() as conn:
        season = conn.execute("SELECT * FROM trial_seasons WHERE id=?", (season_id,)).fetchone()
        if not season:
            raise HTTPException(404, "试验季不存在")
        entries = conn.execute(
            """SELECT te.variety_id, v.code, v.name
               FROM trial_entries te JOIN varieties v ON v.id=te.variety_id
               WHERE te.season_id=? AND te.entry_role='candidate'""",
            (season_id,),
        ).fetchall()
        rows = []
        for e in entries:
            cov = variety_coverage(conn, season_id, e["variety_id"])
            rows.append(
                {
                    "variety_code": e["code"],
                    "variety_name": e["name"],
                    "covered": cov["covered"],
                    "missing": cov["missing"],
                    "complete": cov["complete"],
                    "trait_kinds": cov["trait_kinds"],
                    "required_count": cov["required_count"],
                }
            )
    return {
        "season": dict(season),
        "required_traits": list(TRAIT_CODES),
        "rows": rows,
    }


@router.get("/api/reports/season/{season_id}/dus_progress")
def dus_progress(season_id: int, authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) c FROM trial_entries WHERE season_id=? AND entry_role='candidate'",
            (season_id,),
        ).fetchone()["c"]
        by_status = conn.execute(
            """SELECT status, COUNT(*) c FROM dus_reviews WHERE season_id=? GROUP BY status""",
            (season_id,),
        ).fetchall()
        sealed = conn.execute(
            "SELECT COUNT(*) c FROM dus_reviews WHERE season_id=? AND status='sealed'",
            (season_id,),
        ).fetchone()["c"]
    return {
        "season_id": season_id,
        "candidates": total,
        "sealed": sealed,
        "by_status": {r["status"]: r["c"] for r in by_status},
        "pillars": dus_pillar_labels(),
        "ready_ratio": round(sealed / total, 3) if total else 0.0,
    }


@router.get("/api/reports/season/{season_id}/cert_ledger")
def cert_ledger(season_id: int, authorization: AuthHeader):
    """正式证与草案对照，便于发现双影或漏升正。"""
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT v.code AS variety_code, v.name AS variety_name,
                      SUM(CASE WHEN c.cert_kind='formal' THEN 1 ELSE 0 END) AS formal_n,
                      SUM(CASE WHEN c.cert_kind='draft' THEN 1 ELSE 0 END) AS draft_n,
                      SUM(CASE WHEN c.cert_kind='voided' THEN 1 ELSE 0 END) AS voided_n
               FROM varieties v
               JOIN trial_entries te ON te.variety_id=v.id AND te.season_id=?
               LEFT JOIN certificates c ON c.variety_id=v.id AND c.season_id=?
               GROUP BY v.id
               ORDER BY v.code""",
            (season_id, season_id),
        ).fetchall()
    items = [dict(r) for r in rows]
    dual = [x for x in items if x["formal_n"] and x["draft_n"]]
    return {"season_id": season_id, "items": items, "dual_shadow_suspects": dual}


@router.get("/api/reports/global/summary")
def global_summary(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        open_seasons = conn.execute(
            "SELECT COUNT(*) c FROM trial_seasons WHERE status='open'"
        ).fetchone()["c"]
        sealed_dus = conn.execute(
            "SELECT COUNT(*) c FROM dus_reviews WHERE status='sealed'"
        ).fetchone()["c"]
        formal = conn.execute(
            "SELECT COUNT(*) c FROM certificates WHERE cert_kind='formal'"
        ).fetchone()["c"]
        pheno = conn.execute("SELECT COUNT(*) c FROM phenotype_records").fetchone()["c"]
        audits = conn.execute("SELECT COUNT(*) c FROM audit_logs").fetchone()["c"]
    return {
        "open_seasons": open_seasons,
        "sealed_dus": sealed_dus,
        "formal_certs": formal,
        "phenotype_rows": pheno,
        "audit_rows": audits,
        "domain": "其它垂类·种业审定田间试验",
    }


def _gap_label(missing: list[str]) -> str:
    if not missing:
        return "核心性状齐套"
    return "缺 " + "、".join(missing)


@router.get("/api/reports/season/{season_id}/trait_gaps")
def trait_gaps(season_id: int, authorization: AuthHeader):
    """按入试品种列出核心性状缺口，供田间本册与 DUS 页对照。

    口径与封存闸一致：TRAIT_CODES 五种核心性状，经由 phenotype_svc.variety_coverage
    按 季→小区→入试品种 联表汇总，不再使用英文占位码或 phenotype_records 上
    不存在的 season_id/variety_id 列。
    """
    require_user(authorization)
    with connect() as conn:
        season = conn.execute(
            "SELECT id, code, status FROM trial_seasons WHERE id=?", (season_id,)
        ).fetchone()
        if not season:
            raise HTTPException(404, "试验季不存在")
        varieties = conn.execute(
            """SELECT v.id, v.code, v.name FROM varieties v
               JOIN trial_entries te ON te.variety_id=v.id AND te.season_id=?
               ORDER BY v.code""",
            (season_id,),
        ).fetchall()
        gaps = []
        for v in varieties:
            cov = variety_coverage(conn, season_id, v["id"])
            missing = cov["missing"]
            gaps.append(
                {
                    "variety_id": v["id"],
                    "variety_code": v["code"],
                    "variety_name": v["name"],
                    "covered": cov["covered"],
                    "missing_traits": missing,
                    "trait_kinds": cov["trait_kinds"],
                    "required_count": cov["required_count"],
                    "gap_label": _gap_label(missing),
                    "complete": cov["complete"],
                }
            )
    incomplete = [g for g in gaps if not g["complete"]]
    return {
        "season": dict(season),
        "core_traits": list(TRAIT_CODES),
        "items": gaps,
        "incomplete_count": len(incomplete),
    }
