"""seedtrial-11 乙路径失败测：DUS 审查页把缺性状映成覆盖齐套假绿。

覆盖状态必须由服务端按核心性状齐套口径计算并由页面如实渲染；
不得只看 dus_reviews.status=sealed 就亮绿灯，也不得在缺性状时显示「齐套」。
"""
from pathlib import Path

from st_f11_util import (
    complete_cover,
    force_dus_status,
    make_review,
    thin_cover,
)

DUS_VIEW = Path(__file__).resolve().parents[1] / "frontend" / "js" / "views" / "dus_view.js"


def _item(client, auth, season, variety):
    items = client.get(f"/api/dus?season_id={season['id']}", headers=auth).json()["items"]
    return [d for d in items if d["variety_id"] == variety["id"]][0]


def test_dus_review_exposes_real_coverage_for_thin_row(client, auth):
    season, variety = thin_cover(client, auth)
    dus_id = make_review(client, auth, season, variety)
    item = _item(client, auth, season, variety)
    assert item["id"] == dus_id
    assert item["status"] == "reviewing"
    assert item["coverage_complete"] is False
    assert item["coverage_mismatch"] is False
    assert item["trait_kinds"] == 3
    assert item["required_count"] == 5
    assert set(item["missing_traits"]) == {"T-RS", "T-GL"}


def test_sealed_without_coverage_is_not_fake_green(client, auth):
    # 历史事故遗留：落库已是 sealed，但核心性状仍缺两种。
    season, variety = thin_cover(client, auth)
    dus_id = make_review(client, auth, season, variety)
    force_dus_status(dus_id, "sealed", sealed_at="2026-01-01T00:00:00+00:00", sealed_by="legacy")

    item = _item(client, auth, season, variety)
    assert item["status"] == "sealed"
    assert item["coverage_complete"] is False
    assert item["coverage_mismatch"] is True
    assert set(item["missing_traits"]) == {"T-RS", "T-GL"}

    # 页面必须按服务端覆盖字段渲染，不得只凭 status 亮绿。
    template = DUS_VIEW.read_text(encoding="utf-8")
    for field in ("coverage_complete", "coverage_mismatch", "missing_traits"):
        assert field in template, f"DUS 审查页缺少覆盖字段渲染: {field}"
    assert "coverage_mismatch ? 'bad'" in template or "coverage_mismatch ? 'bad'" in template.replace('"', "'")


def test_complete_row_is_green(client, auth):
    season, variety = complete_cover(client, auth)
    make_review(client, auth, season, variety)
    item = _item(client, auth, season, variety)
    assert item["coverage_complete"] is True
    assert item["coverage_mismatch"] is False
    assert item["missing_traits"] == []
