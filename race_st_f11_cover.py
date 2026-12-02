#!/usr/bin/env python3
"""race_st_f11_cover — seedtrial-11「覆盖封存互斥」并发双请求脚本（强制交付物）。

主链路：性状覆盖不足禁封存（甲路径：覆盖齐套核验与封存/发证戳同事务）。

三段验证（默认 in-process 临时库，不碰 data/seedtrial.db 与现网 12720）：
  P0 事故复现：夹具「性状不足三种却封存」——只留 T-PH/T-HD/T-YL（缺 T-RS/T-GL），
     旧闸数「≥3 种」会放行；修复后封存必须 409，dus_reviews 无封存戳、正式证零增。
  P1 并发双请求：齐套已封存品种上，Barrier 齐发 post_formal 与 promote 两路，
     抢占位键「覆盖封存互斥:{season}:{variety}」；只允许一路 200，另一路 409，
     正式位恰 1 行，败方仅留 action=覆盖锁争用 的审计痕。
  P6 压迫：外部持锁后连发 120 路封存（目标 > 110），全部 409，封存位零写、
     每路留覆盖锁争用痕。

运行：
    .venv/bin/python race_st_f11_cover.py
退出码：全部不变量成立 0；任一违反 1。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
TESTS = ROOT / "tests"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(TESTS))

# 必须在 import db 之前指定临时库。
_TMP_DIR = Path(tempfile.mkdtemp(prefix="race_st_f11_cover_"))
os.environ["SEEDTRIAL_DB"] = str(_TMP_DIR / "race_st_f11_cover.db")
os.environ.setdefault("SEEDTRIAL_STATIC", str(ROOT / "frontend"))

import db as dbmod  # noqa: E402

dbmod.DB_PATH = Path(os.environ["SEEDTRIAL_DB"])
dbmod.init_db(force=True)

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402
import st_f11_util as u  # noqa: E402

LOCK_ACTION = "覆盖锁争用"
P6_PRESSURE = 120
P6_TARGET_MIN = 110

_failures: list[str] = []
_checks = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global _checks
    _checks += 1
    tag = "PASS" if ok else "FAIL"
    line = f"[{tag}] {name}"
    if detail:
        line += f" :: {detail}"
    print(line, flush=True)
    if not ok:
        _failures.append(name)


def login(client: TestClient) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"username": "dispatcher", "password": "seedtrial"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def phase0_reproduce_incident(client: TestClient, auth: dict[str, str]) -> tuple[dict, dict, int]:
    """夹具「性状不足三种却封存」：修复后必须拒封、无戳、无正式证。"""
    print("\n=== P0 事故复现：性状不足三种（3/5，缺 T-RS/T-GL）却尝试封存 ===", flush=True)
    season, variety = u.thin_cover(client, auth)
    cov = u.coverage_row(client, auth, season, variety)
    check("P0-夹具 覆盖行 complete=False", cov["complete"] is False, f"covered={cov['covered']}")
    check("P0-夹具 恰 3 种且缺 T-RS/T-GL",
          len(cov["covered"]) == 3 and set(cov["missing"]) == {"T-RS", "T-GL"},
          f"covered={cov['covered']} missing={cov['missing']}")

    dus_id = u.make_review(client, auth, season, variety)
    seal = client.post(f"/api/dus/{dus_id}/seal", headers=auth)
    check("P0 薄覆盖封存被拒 409", seal.status_code == 409, f"status={seal.status_code} body={seal.text[:160]}")
    check("P0 拒封文案指向覆盖/性状",
          seal.status_code == 409 and ("覆盖" in seal.json().get("detail", "") or "性状" in seal.json().get("detail", "")))

    row = u.dus_row(dus_id)
    check("P0 dus_reviews 仍 reviewing", row["status"] == "reviewing", f"status={row['status']}")
    check("P0 无封存时间/封存人戳", row["sealed_at"] is None and row["sealed_by"] is None,
          f"sealed_at={row['sealed_at']} sealed_by={row['sealed_by']}")
    check("P0 正式证计数为 0", u.formal_count(client, auth, season, variety) == 0)
    no_seal_audit = not [
        a for a in u.audit_items(client, auth)
        if a["action"] == "封存DUS" and a["target"] == f"dus:{dus_id}"
    ]
    check("P0 无 封存DUS 审计痕", no_seal_audit)

    # 补齐两种缺性状（写到该品种首个小区），验证齐套后同链路放行。
    plots = client.get(f"/api/plots?season_id={season['id']}", headers=auth).json()["items"]
    plot = [p for p in plots if p["variety_code"] == variety["code"]][0]
    for trait, value in (("T-RS", 3.0), ("T-GL", 2.0)):
        r = client.post("/api/phenotypes", headers=auth,
                        json={"plot_id": plot["id"], "trait_code": trait, "value_num": value})
        if r.status_code != 200:
            raise RuntimeError(f"补齐性状 {trait} 失败: {r.status_code} {r.text}")
    check("P0 补齐后覆盖齐套", u.coverage_row(client, auth, season, variety)["complete"] is True)

    seal2 = client.post(f"/api/dus/{dus_id}/seal", headers=auth)
    check("P0 补齐后封存 200（甲路径同事务盖戳）", seal2.status_code == 200,
          f"status={seal2.status_code} body={seal2.text[:160]}")
    row2 = u.dus_row(dus_id)
    check("P0 补齐后落库 sealed 且有戳", row2["status"] == "sealed" and bool(row2["sealed_at"]),
          f"status={row2['status']} sealed_at={row2['sealed_at']}")
    return season, variety, dus_id


def phase1_dual_race(client: TestClient, auth: dict[str, str],
                     season: dict, variety: dict, dus_id: int) -> None:
    """并发双请求：post_formal 与 promote 抢同一占位键，只许一路写成。"""
    print("\n=== P1 并发双请求：post_formal × promote 抢「覆盖封存互斥」 ===", flush=True)
    key = f"覆盖封存互斥:{season['id']}:{variety['id']}"

    draft = client.post("/api/certificates/draft", headers=auth,
                        json={"season_id": season["id"], "variety_id": variety["id"], "conclusion": "竞态草案"})
    check("P1 草案创建 200", draft.status_code == 200, f"status={draft.status_code} {draft.text[:120]}")

    barrier = threading.Barrier(2)
    body = {"season_id": season["id"], "variety_id": variety["id"], "conclusion": "竞态正式审定通过"}

    def post_formal() -> int:
        barrier.wait()
        return client.post("/api/certificates/post_formal", headers=auth, json=body).status_code

    def promote() -> int:
        barrier.wait()
        return client.post("/api/certificates/promote", headers=auth,
                          json={"season_id": season["id"], "variety_id": variety["id"]}).status_code

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_post = pool.submit(post_formal)
        f_promote = pool.submit(promote)
        status_post = f_post.result()
        status_promote = f_promote.result()
    elapsed = time.time() - t0
    statuses = sorted([status_post, status_promote])
    print(f"  两路状态码：post_formal={status_post} promote={status_promote}（{elapsed:.2f}s） key={key}", flush=True)

    check("P1 恰好一路 200 一路 409（缺锁双成即红）", statuses == [200, 409], f"statuses={statuses}")
    n_formal = u.formal_count(client, auth, season, variety)
    check("P1 正式审定位恰 1 行（禁双写）", n_formal == 1, f"formal_count={n_formal}")
    traces = [a for a in u.audit_items(client, auth) if a["action"] == LOCK_ACTION]
    check("P1 败方留覆盖锁争用痕", len(traces) >= 1, f"contention_traces={len(traces)}")
    key_traces = [a for a in traces if a["target"] == key]
    check("P1 争用痕目标为占位键", len(key_traces) >= 1, f"targets={[a['target'] for a in traces][:5]}")
    check("P1 DUS 封存位仍为 sealed", u.dus_row(dus_id)["status"] == "sealed")

    locks = client.get("/api/locks", headers=auth).json()["items"]
    leftover = [l["lock_key"] for l in locks if l["lock_key"] == key]
    check("P1 竞态结束后互斥键无残留（成功路释放、败方同事务清占位，争用痕在审计）",
          not leftover, f"leftover={leftover}")


def phase2_pressure(client: TestClient, auth: dict[str, str]) -> None:
    """P6 压迫：外部持锁，120 路封存全部拒绝且封存位零写（目标 >110）。"""
    print(f"\n=== P6 压迫：外部持有互斥键，{P6_PRESSURE} 路封存连发（目标 >{P6_TARGET_MIN}） ===", flush=True)
    season = u.get_season(client, auth, code="SQ-2025A")
    varieties = client.get("/api/trials/varieties", headers=auth).json()["items"]
    variety = [v for v in varieties if v["code"] == "VN-RY-02"][0]
    from models import TRAIT_CODES
    check("P6 备用品种 VN-RY-02 覆盖齐套",
          set(TRAIT_CODES) <= set(u.trait_kinds(season["id"], variety["id"])),
          f"kinds={u.trait_kinds(season['id'], variety['id'])}")

    dus_id = u.make_review(client, auth, season, variety)
    key = u.hold_coverage_seal_lock(season["id"], variety["id"], "other-session")

    refused = 0
    unexpected: list[int] = []
    t0 = time.time()
    for i in range(P6_PRESSURE):
        r = client.post(f"/api/dus/{dus_id}/seal", headers=auth)
        if r.status_code == 409:
            refused += 1
        else:
            unexpected.append(r.status_code)
            print(f"  第 {i + 1} 路非预期状态 {r.status_code}: {r.text[:120]}", flush=True)
    elapsed = time.time() - t0
    print(f"  refused={refused}/{P6_PRESSURE} 耗时 {elapsed:.1f}s（{P6_PRESSURE / max(elapsed, 1e-6):.1f} req/s）", flush=True)

    check(f"P6 拒绝数 {refused} > {P6_TARGET_MIN}", refused == P6_PRESSURE and refused > P6_TARGET_MIN,
          f"refused={refused} unexpected={unexpected[:5]}")
    row = u.dus_row(dus_id)
    check("P6 压迫后封存位仍 reviewing、无戳",
          row["status"] == "reviewing" and row["sealed_at"] is None, f"status={row['status']}")
    check("P6 压迫后正式证零增", u.formal_count(client, auth, season, variety) == 0)
    traces = [a for a in u.audit_items(client, auth)
              if a["action"] == LOCK_ACTION and a["target"] == key]
    check(f"P6 每路争用痕可查（{len(traces)} 条，审计上限内取样）", len(traces) >= P6_PRESSURE - 5,
          f"key={key} traces={len(traces)}")


def main() -> int:
    print("=" * 72)
    print("race_st_f11_cover · seedtrial-11 覆盖封存互斥并发双请求脚本")
    print(f"临时库：{os.environ['SEEDTRIAL_DB']}")
    print("=" * 72, flush=True)
    try:
        with TestClient(appmod.app) as client:
            auth = login(client)
            season, variety, dus_id = phase0_reproduce_incident(client, auth)
            phase1_dual_race(client, auth, season, variety, dus_id)
            phase2_pressure(client, auth)
    except Exception:
        print("\n[ERROR] 脚本执行异常：", flush=True)
        traceback.print_exc()
        _failures.append("script_exception")

    print("\n" + "=" * 72)
    print(f"断言 {_checks} 项，失败 {len(_failures)} 项：{_failures if _failures else '无'}")
    verdict = "RACE_ST_F11_COVER_RESULT=PASS" if not _failures else "RACE_ST_F11_COVER_RESULT=FAIL"
    print(verdict)
    print("=" * 72, flush=True)
    return 0 if not _failures else 1


if __name__ == "__main__":
    sys.exit(main())
