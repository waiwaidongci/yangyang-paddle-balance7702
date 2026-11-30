# 皮艇桨叶配平复核

南汊水上器材工作室的纯后端工作流。将左右桨叶质量差、静置弯曲差及转动配重合并复核，单轴合格的桨也可能在组合上偏离常见配平关系。向复秤工位交接稳健协方差、主偏差方向与拟退回复检桨号。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18269/healthz
curl --fail http://127.0.0.1:18269/api/workflow
```

直接访问 API 使用端口 19269，通过网关使用 18269，PostgreSQL 映射至 17769。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `paddle-trim-H5.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-paddle-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/paddle-checks` 定位 `paddle-trim-H5.csv`。自有批次通过 `POST /api/paddle-checks` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/paddle-checks/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 最小协方差行列式异常检测 指标 `inlier_share`。门槛为 ≥ 0.75，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。批准即发布：审核、整班派单或整班切换、以及本批台账在同一事务内提交。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。传 `batch=true` 可取本班当前生效判定，无论手里是哪一代运行。

## 基准桨更正与签收

一次批准的运行开启一个交班批次，每支桨一条派单（`release` 放行或 `recheck` 退回复检）。

1. 发现基准桨变形，值班员 `POST /api/runs/{id}/corrections` 登记更正，写入 `paddle_id` 与 `reason`，可带 `Idempotency-Key`。登记即计入台账并暂停旧单签收，后台以**累计剔除**的基准桨重新拟合，产出新一代 `refit` 运行。原班各桨仍照原读数重判，观测不被改写。
2. 重拟合期间再报变形，会累计为更高一代；过期一代的结果不可发布（`409 stale_result`）。
3. 审核员对新一代 `refit` 运行照常 `PUT /review` 批准。批准即整班一次性切换：判定未变的订单沿用原单，判定翻转且尚未签收的直接改派。
4. 已签收的订单照原单保留回执。判定翻转时先挂起补派/撤回意向，等原单 `POST /api/runs/{id}/orders/{order_id}/settle` 结清后再补派复检或撤回复检。
5. 签收用 `POST /api/runs/{id}/orders/{order_id}/sign`，写回执；`Idempotency-Key` 或重复调用只回放回执，不重复派单。签收与更正并发时按批次行锁的入账先后判定。
6. 按桨号回读：`GET /api/runs/{id}/paddles/{paddle_id}` 返回各代新旧判定、派单、回执与当前去向。批次摘要见 `GET /api/runs/{id}/batch`，派单列表见 `GET /api/runs/{id}/orders`，台账见 `GET /api/runs/{id}/ledger`。
7. 只有 analyst 与 reviewer 可签收或登记更正；所有登录用户可回读。

登录请求样例

```bash
curl --fail http://127.0.0.1:18269/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-paddle-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 下游接口

批准后可从 `GET /api/runs/{id}/release/pattern-catalog` 获取群组与异常分数目录。下游可按 `mode=all|routine|review` 筛选，并以 `limit` 和 `offset` 分页。每次分页都返回发布批次 SHA-256。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `mass_asym_g` | -70–70 |
| `flex_asym_mm` | -40–40 |
| `trim_moment_ncm` | -80–80 |

调优字段为 `confidence`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。交班批次、更正、派单、回执与台账位于 `handover` 同名模块。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`，交班枚举见 `backend/src/handover_enums.py`。
- `backend/tests/` 覆盖更正、整班切换、回执幂等与并发入账。测试需要空闲的 PostgreSQL 与 Redis，并会重置 `public` 架构：

```bash
cd backend
DATABASE_URL=postgresql://lab@127.0.0.1:5432/lab REDIS_URL=redis://127.0.0.1:6379/0 \
JWT_SECRET=$(python -c 'print("x"*40)') DEMO_PASSWORD='Local-paddle-2026!' \
python -m pytest tests -q
```

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
