"""seedtrial-11 争用失败测：两路抢「覆盖封存互斥」，缺锁不得双成。

占位键「覆盖封存互斥」只用于并发段：
- 第二路只允许留下覆盖锁争用痕；
- 正式封存位（dus_reviews 封存戳 / certificates 正式行）禁写。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from st_f11_util import (
    audit_items,
    complete_cover,
    dus_row,
    formal_count,
    hold_coverage_seal_lock,
    make_review,
)

LOCK_ACTION = "覆盖锁争用"


def _seal(client, auth, dus_id):
    return client.post(f"/api/dus/{dus_id}/seal", headers=auth)


def test_mutex_held_blocks_seal_and_pressure_over_110(client, auth):
    season, variety = complete_cover(client, auth)
    dus_id = make_review(client, auth, season, variety)
    key = hold_coverage_seal_lock(season["id"], variety["id"], "other-session")

    # 第二路（未持锁）不得盖封存戳，只留争用痕。
    r = _seal(client, auth, dus_id)
    assert r.status_code == 409, r.text
    row = dus_row(dus_id)
    assert row["status"] == "reviewing"
    assert row["sealed_at"] is None
    traces = [a for a in audit_items(client, auth) if a["action"] == LOCK_ACTION and a["target"] == key]
    assert traces, "缺覆盖锁争用痕"

    # P6 压迫：>110 次争用请求全部拒绝，封存位零写。
    pressure = 120
    refused = 0
    for _ in range(pressure):
        r = _seal(client, auth, dus_id)
        assert r.status_code == 409, r.text
        refused += 1
    assert refused == pressure > 110
    assert dus_row(dus_id)["status"] == "reviewing"
    assert formal_count(client, auth, season, variety) == 0


def test_two_formal_paths_only_one_writes(client, auth):
    season, variety = complete_cover(client, auth)
    dus_id = make_review(client, auth, season, variety)
    assert _seal(client, auth, dus_id).status_code == 200
    assert client.post(
        "/api/certificates/draft",
        headers=auth,
        json={"season_id": season["id"], "variety_id": variety["id"], "conclusion": "草案"},
    ).status_code == 200

    barrier = threading.Barrier(2)
    body = {"season_id": season["id"], "variety_id": variety["id"], "conclusion": "审定通过"}

    def post_formal():
        barrier.wait()
        return client.post("/api/certificates/post_formal", headers=auth, json=body)

    def promote():
        barrier.wait()
        return client.post(
            "/api/certificates/promote",
            headers=auth,
            json={"season_id": season["id"], "variety_id": variety["id"]},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_post = pool.submit(post_formal)
        f_promote = pool.submit(promote)
        statuses = sorted([f_post.result().status_code, f_promote.result().status_code])

    # 缺持锁仍双成须红：只允许一路写入正式封存位。
    assert statuses == [200, 409], statuses
    assert formal_count(client, auth, season, variety) == 1
    traces = [a for a in audit_items(client, auth) if a["action"] == LOCK_ACTION]
    assert traces, "败方只允许留覆盖锁争用痕"
    assert dus_row(dus_id)["status"] == "sealed"


def test_lock_released_after_success(client, auth):
    season, variety = complete_cover(client, auth)
    dus_id = make_review(client, auth, season, variety)
    assert _seal(client, auth, dus_id).status_code == 200
    locks = client.get("/api/locks", headers=auth).json()["items"]
    key = f"覆盖封存互斥:{season['id']}:{variety['id']}"
    assert not [l for l in locks if l["lock_key"] == key]
