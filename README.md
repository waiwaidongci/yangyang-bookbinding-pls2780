# 手工装订封面板样块选配

梧岫装订工作室的四人封面配板组的纯后端工作流。每批纸板先测含水、回直、翘曲和板厚，再试糊选封面。单按硬度选板会漏过合页回弹，按全部六项逐板挑选费时，同批取样也会虚高留出效果。交接按整批纸板留出验证的低维轴、两项典型装订结果及按样册格式安排的试装切样单。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18303/healthz
curl --fail http://127.0.0.1:18303/api/workflow
```

直接访问 API 使用端口 19303，通过网关使用 18303，PostgreSQL 映射至 17803。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `wuxiu-board-coupon-c18.json` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-bookbinding-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/cover-board-coupons` 定位 `wuxiu-board-coupon-c18.json`。自有批次通过 `POST /api/cover-board-coupons` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 偏最小二乘降维（PLS） 指标 `holdout_gap_mae_mm`。门槛为 ≤ 0.70，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18303/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-bookbinding-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/cover-board-coupons?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

纸板样块的六项量测与试装本的封面缝隙、合页反弹配对。以每个有多个批次的供应点的部分整批纸板为留出，PLS 在其他批次对纸板量测和两个试装指标做标准化与降维。载荷矩阵与样块低维得分供比较；发布检查完全留出的纸板批次平均缝隙绝对误差。两项试装指标任一恒定、组件数超过可用秩或没有足够训练和验证样板时打回。训练量程外和试装预测超界的板需要复测。

容量是本班可组装的封面样本数。平贴相册、口袋本、精装硬封面轮流取一块，分别按可接受缝隙、合页反弹和最小板厚决定条件。满足条件者按三项归一化裕度中的最小值挑安全空间最大的纸板。同一纸板批次只用一个切样名额，便于拿到不同批次的确认结果。输出每种格式的测试上限、已排数量和未排容量。

模拟样本来自 12 个批次，每批 15 个纸板样块。用默认组件数核验整批隔离，打乱样块次序后比较预测，复制测量列核查秩不足，提交零容量或超出批次总量的容量核对份数。

## 授权撤回与重训恢复

供应商撤回某纸板批次（`lot`）的量测授权后，合规流程在同一套 API 内闭环（分析员或审核员均可登记撤回，读者只读）：

1. 登记撤回：`POST /api/authorizations/withdraw`，请求体含 `lot`（必填，`A-Za-z0-9._-`）、可选 `supplier` 与 `reason`。等价路径还有 `POST /api/withdrawals`、`POST /api/authorizations`、`POST /api/lot-authorizations/withdraw`、`POST /api/lots/{lot}/withdraw`（路径带 `lot`，体可只给 `supplier`/`reason`）。重复登记同一 `lot` 幂等返回 `already_withdrawn`；未知批次返回 `404 lot_not_found`。
2. 立即停发：每个成功作业按批次记录拟合/验收角色（`run_batch_usage`，迁移 `002_authorization.sql`）。凡用过撤回批拟合或验收的作业，其 `GET /api/runs/{id}/release`、`/release.csv` 与 `/release/cover-board-coupons` 一律返回 `409 authorization_withdrawn`；已算完的旧作业不会因撤回而补发。
3. 清除受限数据、保留交接回读：撤回事务删除所有数据集 `rows` 中该 `lot` 的原始量测（并重算输入 SHA-256 与行数），同时清除所有作业报告 `artifact.records` 中该批的逐样预测；冻结的 `handoff` 放行结论与 `metrics` 整体验收误差不动。已发交接单改由 `GET /api/runs/{id}/handover` 回读原放行结论（审核结论、门槛、`observed`、`eligible`、动作）、两项整体 MAE、逐留出批误差与当前 `issuance` 状态；别名 `/api/runs/{id}/receipt`、`/api/runs/{id}/handover-receipt`、`/api/handovers/{run_id}`、`/api/handover-orders/{run_id}` 指向同一回执。
4. 用其余授权批重训：`POST /api/runs/{original_run_id}/retrain`（可选体 `{"parameters": {"components": 1..3}}`）自动把撤回后的观测复制为新数据集，沿用原组件数，并把“仍有授权的原留出批”按原顺序固定为留出集（报告 `diagnostics.split_mode = inherited_original_holdout`，`holdout_lots` 即幸存原留出批）。也可走原提交口 `POST /api/runs`，在顶层传 `holdout_lots` 与 `baseline_run_id` 达到同样效果。
5. 连续性双门槛：新作业报告新增 `continuity`，除原放行门槛 `holdout_gap_mae_mm <= 0.70` 外，每个幸存原留出批的缝隙 MAE（`holdout_gap_mae_mm`）与回弹 MAE（`holdout_rebound_mae_deg`）都必须不高于原版同批值（逐项 `gap_not_higher`、`rebound_not_higher`，比较基于六位小数报告值并带 `1e-9` 舍入容差）。任一不满足时 `handoff.eligible` 被折叠为 `false`，审核员 `PUT /api/runs/{new_id}/review` 批准会得到 `409 continuity_not_met`，发单不恢复。
6. 恢复发单：新版同时过原门槛与逐批连续性后，由审核员照常 `PUT /api/runs/{new_id}/review` 写入 `approve`，`/release` 与容量切样计划即恢复 200；新作业的批次使用记录不再包含已撤回批。
7. 留出批撤完即停：当原版全部留出批都已撤回，重训返回 `409 holdout_exhausted`（无验收集可比较），`GET /api/issuance/overview` 的 `holdout_exhausted_run_ids` 与 `suspended_run_ids` 汇总停发范围，系统不再恢复发单。

查询入口：`GET /api/authorizations`（`limit`/`offset` 分页）、`GET /api/authorizations/lots/{lot}`（含 `used_by_runs`）、`GET /api/issuance/overview`。流程与数值规则分别在 `backend/src/services/authorizations.py`、`backend/src/routes/authorizations.py`、`backend/src/domain/continuity.py`，显式留出拆分与逐批 MAE 在 `backend/src/domain/algorithm.py`；`backend/tests/test_authorization_domain.py` 用固定种子样例覆盖拆分、连续性通过/失败与耗尽情形（`pytest -q backend/tests`）。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `supplier` | 类别字符串 |
| `lot` | 类别字符串 |
| `board_mm` | 0.8–5 |
| `moisture_pct` | 2–13 |
| `bend_n` | 4–75 |
| `warp_mm` | 0–8 |
| `grain_delta_n` | 0–40 |
| `absorb_s` | 1–120 |
| `prototype_gap_mm` | 0–15 |
| `hinge_rebound_deg` | 0–50 |

调优字段为 `components`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛、授权撤回后的逐批连续性规则和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询；授权撤回编排见 `routes/authorizations.py` 与 `services/authorizations.py`。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束（`002_authorization.sql` 增加撤回记录、作业批次使用与重训谱系）。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发使用 Python 3.11.2，容器构建时验证补丁版本。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
