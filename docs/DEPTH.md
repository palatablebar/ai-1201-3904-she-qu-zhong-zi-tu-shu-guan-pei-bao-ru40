# 社区种子图书馆配包的模块与故障回归

- 领域：AI/ML - 搜索与推荐
- 社区种子管理员根据园艺教学活动提交的育苗套餐草单生成按可播种期和品类限额生成的借种篮。

## 功能模块

| 模块 | 操作 | 入口 | 核心文件 | 测试 |
| --- | --- | --- | --- | --- |
| M1 seed_editions | 增量登记、发布、回滚并记录当前激活代际 | `POST /releases` | `src/seedround/seed_editions/contracts.py`  `src/seedround/seed_editions/service.py` | `tests/test_seed_editions.py` |
| M2 garden_facets | 按字典改写查询，分面路径可按祖先筛选，同字段并集跨字段交集 | `POST /recommend-seed` | `src/seedround/garden_facets/contracts.py` `src/seedround/garden_facets/field_index.py` `src/seedround/garden_facets/service.py` | `tests/test_garden_facets.py` |
| M3 sowing_proximity | 按半衰期折算观测信号，近期开场作小幅时效加成 | `POST /recommend-seed` | `src/seedround/sowing_proximity/contracts.py` `src/seedround/sowing_proximity/freshness.py` `src/seedround/sowing_proximity/service.py` | `tests/test_sowing_proximity.py` |
| M4 kit_check | 逐项校验配包件的有效期、总件数、必备项与禁止项 | `POST /recommend-seed` | `src/seedround/kit_check/contracts.py` `src/seedround/kit_check/kit.py` `src/seedround/kit_check/service.py` | `tests/test_kit_check.py` |
| M5 variety_basket | 按相关性、覆盖和截止时点重排，候选上限按品类约束 | `POST /recommend-seed` | `src/seedround/variety_basket/contracts.py` `src/seedround/variety_basket/mix.py` `src/seedround/variety_basket/service.py` | `tests/test_variety_basket.py` |
| M6 loan_manifest | 记录决定与后续结果，按窗口查阅去重后的观测 | `GET /activity` | `src/seedround/loan_manifest/contracts.py`  `src/seedround/loan_manifest/service.py` | `tests/test_loan_manifest.py` |
| M7 growing_calendar | 参考地温、仓储周期和借用份额核对种袋可领性 | `POST /recommend-seed` | `src/seedround/growing_calendar/contracts.py` `src/seedround/growing_calendar/growing_calendar_rules.py` | `tests/test_growing_calendar.py` |
| M8 risk_round | 收回出苗失败回执，按样本量/连续失败/窗口滑出裁决种源与科属，复用 M2–M5/M7 产出当天主篮与探索位，台账同步解除后复发 | `POST /daily-basket` `POST /risk-board` `POST /risk-release` `python3 -m seedround risk-demo` | `src/seedround/risk_round/contracts.py` `src/seedround/risk_round/adjudicate.py` `src/seedround/risk_round/ledger.py` `src/seedround/risk_round/service.py` `src/seedround/risk_round/scenario.py` | `tests/test_risk_round.py` |

## 边界回归

| 编号 | 故障 | 处理位置 | 测试 |
| --- | --- | --- | --- |
| TRAP-23 | 闭区间会重复纳入已经到期的记录 | `src/seedround/kit_check/service.py` | `tests/test_kit_check.py::TestVisibility::test_explicit_end_is_exclusive` |
| TRAP-26 | 陈旧激活代际覆盖新变动 | `src/seedround/seed_editions/service.py` | `tests/test_seed_editions.py::TestCatalog::test_adjacent_versions_compare_epoch` |
| TRAP-41 | 进程重启不能丢失已发布代际 | `src/seedround/seed_editions/service.py` | `tests/test_seed_editions.py::TestCatalog::test_commit_and_restart` |
| TRAP-42 | 未来的运营数据不能影响当前请求 | `src/seedround/sowing_proximity/service.py` | `tests/test_sowing_proximity.py::TestSignal::test_future_clock_does_not_enter_decay` |
| TRAP-43 | 空查询无候选也有确定结果 | `src/seedround/garden_facets/service.py` | `tests/test_garden_facets.py::TestRetrieval::test_empty_request_distinct_from_dirty_row` |
| TRAP-53 | 加入其他候选不改变已存在候选的信号 | `src/seedround/sowing_proximity/service.py` | `tests/test_sowing_proximity.py::TestSignal::test_candidate_invariance_in_mixed_batch` `tests/test_garden_facets.py::TestRetrieval::test_facet_mask_isolates_scores` |
| TRAP-54 | 修改字典后下游不复用上一份索引 | `src/seedround/garden_facets/service.py` | `tests/test_garden_facets.py::TestRetrieval::test_upstream_dictionary_replacement` |
| TRAP-61 | 样本稀少的实验科属因一次失败被直接判死 | `src/seedround/risk_round/adjudicate.py` | `tests/test_risk_round.py::RiskScenarioTest::test_sparse_taxon_single_failure_is_not_condemned` `tests/test_risk_round.py::AdjudicationEngineTest::test_sparse_taxon_protects_sibling_source` |
| TRAP-62 | 证据充分且连续越界的种源仍留在主篮 | `src/seedround/risk_round/adjudicate.py` `src/seedround/risk_round/service.py` | `tests/test_risk_round.py::RiskScenarioTest::test_sufficient_persistent_source_leaves_main_basket` |
| TRAP-63 | 旧事故未滑出/已滑出窗口被错误加权 | `src/seedround/risk_round/adjudicate.py` | `tests/test_risk_round.py::RiskScenarioTest::test_incidents_sliding_out_of_window_clear_source` `tests/test_risk_round.py::AdjudicationEngineTest::test_old_incidents_slide_out` |
| TRAP-64 | 解除风控后再失败，主篮与风控状态不一致 | `src/seedround/risk_round/adjudicate.py` `src/seedround/risk_round/ledger.py` | `tests/test_risk_round.py::RiskScenarioTest::test_post_release_failure_syncs_basket_and_control_state` |
| TRAP-65 | 旧版回执表一张决定只能挂一条结果，迁移后多条归因回执丢失 | `src/seedround/loan_manifest/service.py` | `tests/test_risk_round.py::CorrelationMigrationTest::test_old_schema_migrates_and_allows_multiple_receipts_per_run` |

## M8 裁决口径

- 回执在原有 `event/run/epoch/at/failed` 上增加可选归因 `key`（种源）与 `taxon`（科属，也接受 `group`）；缺省归因的回执只进窗口漏斗，不裁决具体主体。
- 窗口为左闭右开 `[at-risk.window_seconds, at)`，默认 86400 秒；窗口内样本数 `< risk.min_samples`（默认 3）即为样本不足。
- 样本不足且存在失败时裁决 `EXPERIMENT`：不产生 `controlled`，该种源及其同科属候选进入探索位（上限 `risk.exploration_slots`，默认 2）；一次失败不得判死。
- 样本充分且满足末端连续失败 `streak >= risk.streak_limit`（默认 2），或失败率 `>= risk.failure_rate`（默认 0.6）且失败数 `>= risk.min_failures`（默认 2）时裁决 `CONTROL`，种源以 `RISK_CONTROLLED_SOURCE` 移出主篮；探索位同样拒收已控制种源，防止劣种回流。
- 最近一次失败也早于窗口起点时标记 `INCIDENT_SLID_OUT_OF_WINDOW`，主体恢复主篮资格。
- `risk-release` 记录人工解除覆盖；解除时刻之后出现新的失败回执时，同一次 `daily` 裁决把覆盖判为失效并生成 `POST_RELEASE_FAILURE` 同步记录，主篮剔除与 `risk_controls` 状态在同一裁决结果中一致，同步状态落 `risk.db`，重启不丢。

发布安装同一个版本的索引、信号、限制与排序策略。服务以一次读取获得内容和实时限制，每张回执记录使用的版本与激活代际。
