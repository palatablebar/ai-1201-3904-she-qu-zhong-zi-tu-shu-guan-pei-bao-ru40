# 社区种子图书馆配包接口契约

## 请求与状态

`at`、`starts`、`ends` 使用同一时钟的整数秒，区间包含开始、不包含结束。`region` 与 `roles` 由运营入口提供。`actor` 表示业务主体，`request_id` 是一次决定的幂等键，在同一个激活代际内必须绑定相同请求体。

`records[]` 是登记的完整修订，含 `key`、`revision`、`title`、`body`、有效区间、敏感角色、展示分组、标签、分面和业务属性。删除写入 `remove[]`，元素只需业务键和新修订号。发版、回滚和实时冻结均比较 `expected_epoch`。固定 `version` 标识内容版本，`epoch` 则在激活内容版本或实时冻结变化时前进。

出苗失败回执沿用 `POST /outcomes`（CLI `outcome`）的 `event/run/epoch/at/failed` 契约，另带可选归因字段 `key`（种源业务键）与 `taxon`（科属分组，别名 `group`）。`correspondence` 以自增回执号为主键、`handle` 唯一保证同一事件幂等；一张配包决定可以收回多条归因到不同种源的回执。未带归因的回执仍计入路线窗口漏斗，但不参与种源/科属裁决。

## 决策

- 逐项校验配包件的有效期、总件数、必备项与禁止项。
- 按字典改写查询，分面路径可按祖先筛选，同字段并集跨字段交集。
- 按半衰期折算观测信号，近期开场作小幅时效加成。在线得分是候选相关性与信号权重之积。`signals.origins` 声明各信号来源及退化原因计数。
- 参考地温、仓储周期和借用份额核对种袋可领性。通过的条目在 `operator_check` 证据中附带该场景的计算结果。
- 按相关性、覆盖和截止时点重排，候选上限按品类约束。候选分数必须有限，`selection_metrics` 来自当前可见集合及最终展示条目。

## 风控班次（M8）

`POST /daily-basket`（CLI `daily`/`daily-basket`/`triage`）在一次裁决中复用上述全部配包环节，返回当天主篮与探索位。请求包：

```json
{
  "at": 365200,
  "request": {"query": "育苗", "at": 365200, "limit": 6, "request_id": "daily-shift", "facets": {"class": "菜园"}},
  "risk": {"window_seconds": 86400, "min_samples": 3, "streak_limit": 2,
           "failure_rate": 0.6, "min_failures": 2, "exploration_slots": 3},
  "exploration": {}
}
```

`at` 是裁决截止时钟；`request` 是标准配包请求（也支持把请求字段平铺在顶层），其 `at` 强制等于裁决 `at`。`risk` 缺省值取登记策略 `policy.risk`，请求内字段覆盖之。

裁决对每个种源（`key`）和科属（登记行 `group`）输出 `samples/failures/error_rate/streak/last_failure_at/incident_slid_out/evidence_sufficient/persistent/computed/effective/disposition/reasons`：

- 窗口左闭右开 `[at-window, at)`；窗口内零回执且最近失败早于窗口起点为滑出（`INCIDENT_SLID_OUT_OF_WINDOW`），恢复主篮资格。
- 样本不足（`samples < min_samples`）且有失败：`computed=EXPERIMENT`，不判死；该种源与同科属候选进入 `exploration_slots` 配包（同一套检索/信号/品控/日历/排序，`limit=exploration_slots`），主篮以 `RISK_SPARSE_EVIDENCE` 剔除避免重复陈列。
- 样本充分且连续失败达 `streak_limit`，或失败率越界且失败数达 `min_failures`：`computed=CONTROL`、`effective=controlled`，种源以 `RISK_CONTROLLED_SOURCE` 移出主篮，且不得进入探索位。
- `POST /risk-release`（CLI `risk-release`）写入人工解除覆盖 `{at, kind:"source"|"taxon", subject, operator, reason, revision?, expected_epoch?}`，修订号单调，代际不匹配返回 409。解除后无新失败时种源以 `released_main` 回到主篮；解除时刻之后出现失败回执时，`daily` 生成 `syncs[]`（`POST_RELEASE_FAILURE`）把状态同步回 `controlled`，主篮与 `risk_controls` 取自同一次裁决，同步状态写入 `risk.db`。
- `POST /risk-board`（CLI `risk-board`/`adjudicate`）只裁决不配包，返回 `sources/taxa/risk_controls/syncs_pending/ledger_states`。

`daily-basket` 响应含 `status`（有任一篮子为 `ready`，否则 `no_match`）、`main_basket`（标准决定结构，条目带 `risk` 注解，`filtered` 含风险剔除计数）、`exploration_slots`（探索位标准决定结构）、`main_keys/exploration_keys/blocked_keys`、`adjudication`、`risk_controls`、`syncs` 与 `summary`。

## 返回状态

- `ready` 返回可执行的条目，`no_match` 返回空列表和解释字段。
- 发布回执中的 `rejected` 标识未进入状态的坏行，歧义变更与陈旧输入分别返回 422 与 409。
- 不可见的条目由后台在召回前排除。实时冻结在回滚时继续生效。已提交的决定可以通过原来相同条件重试，当前登记代际变化后使用新状态重新求值。

## 本地样本

`register.json` 初始化在班记录以及策略，`request.json` 重放园艺教学活动提交的育苗套餐草单，`late_changes.json` 同时携带修订、撤回和期限上下界颠倒的坏行。`hold.json` 适合交接时临时冻结备用项。`sample_data/risk/` 是 M8 风控班次的自包含场景：`register.json` 定义七个种源与 `risk` 阈值，`shift.json` 携带当天包、锚定请求、13 条归因失败回执和一次解除操作；`python3 -m seedround risk-demo` 在临时目录重放整条链路并输出主篮、探索位、裁决与同步记录。
