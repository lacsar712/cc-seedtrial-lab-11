# cc-seedtrial-lab · 种业田间试验审定台

**所属领域：其它垂类行业 · 子方向：种业审定与田间试验（非 Web3、非电力出清、非矿样化验、非跨链、非岸桥装卸）**

面向省级种业审定办公室的田间小区试验台：试验季排程 → 小区布设 → 性状记载 → DUS（特异性/一致性/稳定性）审查封存 → 正式审定证书落库。支持影子审定草案与争用锁。

## 一键起

```bash
docker compose up -d --build
# 浏览器 http://localhost:12720
```

开发回路（秒级）：

```bash
cd backend && python -c "from db import init_db; init_db()"
uvicorn app:app --app-dir . --reload --port 12720
pytest -q
```

默认账号：`dispatcher` / `seedtrial`（审定调度）、`observer` / `seedtrial`（只读）。

## 主链路骨架

未过 DUS 封存禁发正式审定证。正确性钉在落库路径：甲=封存校验与正式证同事务直写（失败则正式证表无新增）；乙=独立影子审定草案，升正前正式证零改动，齐套后服务端原子迁移。禁止把取舍写成「整笔拒写/回滚」状态机（平台会收进 H1，H3 空）。

### seedtrial-11 取舍裁定：性状覆盖不足禁封存 —— 择甲，不并行乙

事故口径错位：旧封存闸以 `COUNT(DISTINCT trait_code) >= 3` 为覆盖标准，而核心性状齐套口径是 `models.TRAIT_CODES` 五种（T-PH 株高 / T-HD 抽穗日 / T-YL 产量 / T-RS 抗稻瘟 / T-GL 籽粒色泽）。夹具只保留 T-PH/T-HD/T-YL 三种（缺 T-RS、T-GL）时，旧闸放行，DUS 封存成功并可发证——「性状种类不足三种却封存」复现成立。

本枪择 **甲路径**（甲乙不并行）：

- 覆盖口径由性状记载服务 `phenotype_svc.variety_coverage()` 单一出具（按 试验季→小区→入试品种 联表取 DISTINCT trait_code，对照 `TRAIT_CODES` 算 `covered/missing/complete/trait_kinds/required_count`），并经 `GET /api/phenotypes/coverage/{season_id}/{variety_id}` 与报表 `/api/reports/season/{id}/coverage`、`/trait_gaps` 同读；DUS 审查服务 `dus_svc.list_dus` 列表与 `seal_dus` 封存闸共用同一函数，禁止审查页自造覆盖灯。
- `dus_svc.seal_dus` 在一个 `BEGIN IMMEDIATE` 事务内完成：审查状态/三柱阈值校验 → 覆盖齐套联检（`season_rules.assert_ready_for_dus_seal` 收 `missing_traits`，缺任一即 409「性状覆盖不足，禁止封存 DUS：缺 …」）→ `dus_reviews` 置 sealed 并写 `sealed_at/sealed_by` → change_history + 封存DUS 审计 → 提交。覆盖不足时事务回滚：无封存戳、无历史、无审计、无锁残留，正式证链亦因无 sealed DUS 而零增。
- 补齐 T-RS/T-GL 记载使覆盖齐套后，同一事务链路方可封存；随后正式发证落库，`formal_after = formal_before + 1`。
- 乙路径（不足时只写独立影子齐套清单、正式封存静默至齐套后服务端原子盖戳）与本事故「不足即拒、补齐再封、落库可验」的验收口径冲突，本枪不采用；既有影子草案能力保留，但其升正同样受封存与覆盖闸约束。

## seedtrial-11 复现与验证（并发段另起，不入取舍正文）

- 事故复现/甲路径失败测：`tests/st_f11_cover_thin.py`（红→绿；薄覆盖拒封且无新戳，补齐后放行）。
- 假绿分属服务端口径与审查页渲染：`tests/st_f11_mirage_cover.py`（`coverage_complete/coverage_mismatch/missing_traits` 由 `/api/dus` 下发，`frontend/js/views/dus_view.js` 按字段显红，禁止只改覆盖灯）。
- 覆盖封存互斥争用与 P6 压迫：`tests/st_f11_race_cover.py`（120 路 > 110 全拒；双路抢键仅一路写成，败方留「覆盖锁争用」痕）。
- 并发双请求脚本（强制运行）：`.venv/bin/python race_st_f11_cover.py`（P0 事故复现 + P1 Barrier 双路 + P6 120 路压迫，22 项断言全过，退出码 0）。
- 全量回归：`.venv/bin/python -m pytest -q`（既有 8 测 + 新增 8 测）。

## 模块

- `trial_svc` 试验季与品种入试
- `plot_svc` 小区布设与重复
- `phenotype_svc` 性状记载
- `dus_svc` DUS 审查与封存
- `certificate_svc` 审定证书草案/升正/正式
- `locks_svc` 行级争用
- `audit_svc` 审计
- `stubs_molab` / `stubs_weather` 分子标记实验室与气象站空桩
