"""seedtrial-11 甲路径失败测：性状覆盖不足仍 formal 封存。

正确性钉在落库：覆盖不足时封存事务失败，dus_reviews 不得出现封存戳，
正式审定证表也不得增行。只有补齐核心性状后才允许封存与发证。
"""
from st_f11_util import (
    audit_items,
    complete_cover,
    coverage_row,
    dus_row,
    formal_count,
    make_review,
    thin_cover,
    trait_kinds,
)


def test_thin_cover_blocks_seal_then_allows_after_complete(client, auth):
    # 夹具「性状不足三种却封存」：3/5 种核心性状。
    season, variety = thin_cover(client, auth)
    cov = coverage_row(client, auth, season, variety)
    assert cov["complete"] is False
    assert len(cov["covered"]) == 3
    assert set(cov["missing"]) == {"T-RS", "T-GL"}

    dus_id = make_review(client, auth, season, variety)
    seal = client.post(f"/api/dus/{dus_id}/seal", headers=auth)
    assert seal.status_code == 409, seal.text
    assert "覆盖" in seal.json()["detail"] or "性状" in seal.json()["detail"]

    # 覆盖不足 -> 事务失败，无新戳。
    row = dus_row(dus_id)
    assert row["status"] == "reviewing"
    assert row["sealed_at"] is None
    assert row["sealed_by"] is None

    # 正式证链同样零增。
    formal = client.post(
        "/api/certificates/post_formal",
        headers=auth,
        json={"season_id": season["id"], "variety_id": variety["id"], "conclusion": "审定通过"},
    )
    assert formal.status_code == 409
    assert formal_count(client, auth, season, variety) == 0
    assert not [a for a in audit_items(client, auth) if a["action"] == "封存DUS" and a["target"] == f"dus:{dus_id}"]

    # 补齐缺的两种核心性状（写到该品种任一小区）。
    plots = client.get(f"/api/plots?season_id={season['id']}", headers=auth).json()["items"]
    plot = [p for p in plots if p["variety_code"] == variety["code"]][0]
    for trait, value in (("T-RS", 3.0), ("T-GL", 2.0)):
        r = client.post(
            "/api/phenotypes",
            headers=auth,
            json={"plot_id": plot["id"], "trait_code": trait, "value_num": value},
        )
        assert r.status_code == 200, r.text
    assert set(trait_kinds(season["id"], variety["id"])) == set(cov["covered"]) | {"T-RS", "T-GL"}
    assert coverage_row(client, auth, season, variety)["complete"] is True

    # 齐套后服务端原子盖戳。
    seal2 = client.post(f"/api/dus/{dus_id}/seal", headers=auth)
    assert seal2.status_code == 200, seal2.text
    assert dus_row(dus_id)["status"] == "sealed"
    assert dus_row(dus_id)["sealed_at"]

    formal2 = client.post(
        "/api/certificates/post_formal",
        headers=auth,
        json={"season_id": season["id"], "variety_id": variety["id"], "conclusion": "审定通过"},
    )
    assert formal2.status_code == 200, formal2.text
    assert formal2.json()["formal_after"] == formal2.json()["formal_before"] + 1
    assert formal_count(client, auth, season, variety) == 1


def test_complete_cover_seals_normally(client, auth):
    season, variety = complete_cover(client, auth)
    dus_id = make_review(client, auth, season, variety)
    seal = client.post(f"/api/dus/{dus_id}/seal", headers=auth)
    assert seal.status_code == 200, seal.text
    assert dus_row(dus_id)["status"] == "sealed"
