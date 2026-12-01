> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 社区种子图书馆配包

社区种子管理员在处理园艺教学活动提交的育苗套餐草单时，需要获得按可播种期和品类限额生成的借种篮。本服务包含样本登记、变更发布、查询裁决和运行回执，适合在本地进行班次重放。

## 运行演示

使用 Python 3.11。从项目根目录运行以下命令。

```sh
export PYTHONPATH=src
python3 -m seedround demo
python3 -m seedround demo --degraded
python3 -m seedround risk-demo
python3 -m unittest
```

第二条演示发布迟到修订、隔离坏行和撤回旧条目，输出前后决定、采用的版本和退化原因。演示使用临时目录。`risk-demo` 重放"收回出苗失败回执 → 风控裁决 → 当天配包"班次：在临时库发布 `sample_data/risk/register.json`，为 13 条归因回执各建一个配包决定，记录一次人工解除，再输出当天结果。输出中：

- `daily.main_basket` / `daily.main_keys` 是当天可领主篮，只保留裁决放行的种源（样例为 `good_bean`、事故已滑出窗口的 `old_brassica`）；
- `daily.exploration_slots` / `daily.exploration_keys` 是探索位，承接样本稀少的实验科属（`fern_trial`、同科新批 `fern_seedling`、`moss_trial`），一次失败不判死；
- `daily.blocked_keys` 与 `daily.risk_controls` 是证据充分且持续越界、被移出主篮的种源（`bad_pea`），以及解除后再失败被同步回控的 `tomato_lot`（`daily.syncs` 给出 `POST_RELEASE_FAILURE` 同步记录）。

日常操作可用 `publish`、`hold`、`rollback`、`outcome`、`recommend-seed` 子命令，参数接受 JSON 文件或标准输入；风控班次另有 `daily`（别名 `daily-basket`/`triage`）、`risk-board`（别名 `risk-status`/`adjudicate`）、`risk-release`（别名 `release-risk`）。`outcome` 回执除原有字段外可带 `key`（种源）与 `taxon`/`group`（科属）归因。若环境已预置 pytest，可再运行 `pytest -q`。

## HTTP

```sh
docker compose up -d --build
curl -fsS http://127.0.0.1:18203/healthz
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/register.json http://127.0.0.1:18203/releases
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/request.json http://127.0.0.1:18203/recommend-seed
```

风控班次入口为 `POST /daily-basket`（当天主篮 + 探索位）、`POST /risk-board`（裁决看板）与 `POST /risk-release`（人工解除）；完整自包含重放见上文 `python3 -m seedround risk-demo`。

`GET /routes` 列出入口。两个本地 SQLite 数据库使用 WAL，容器将状态写入专用数据卷；宿主机端口仅监听本机。HTTP 面向受信任的运营调用方，角色声明由受信任的调用方提供，服务部署在受保护的本地网络中。调用方需先核验用户身份再传入相应角色。`GET /activity` 可查看代际和当天最近的决定编号。

- [接口契约](docs/SPEC.md)
- [模块与故障回归](docs/DEPTH.md)
