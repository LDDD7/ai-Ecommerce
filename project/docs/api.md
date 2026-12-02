# 接口说明

> 共 **93 个接口**，按域分组。所有接口都在 `/api` 前缀下（`/api/health`、`/api/diagnose` …）。
> 本文只写「怎么调、返回什么、什么情况会报错」；字段为什么这么设计看 [architecture.md](./architecture.md) 与 [data-model.md](./data-model.md)。

## 0. 约定

| 项 | 约定 |
|---|---|
| 基地址 | 本机 `http://127.0.0.1:8000`；前端 dev 用 Vite 代理 `/api` |
| 认证 | 登录后下发 Cookie `sd_session`（HttpOnly、`SameSite=Lax`），后续请求浏览器自动带；脚本用 `-c/-b cookie.txt`。`AUTH_MODE=off` 时全部放行 |
| 角色 | `staff`（运营）< `manager`（店长）< `owner`（店主）；写接口在表里标了最低角色 |
| 请求体 | JSON（导入预览是 `multipart/form-data`） |
| 错误格式 | `{"error": "<code>", "message": "...", "detail": [...]}`；HTTP 状态码：400 参数错、401 未登录、403 权限不足、404 不存在、409 需要确认/状态冲突、503 依赖不可用 |
| 金额 | 单位元，两位小数；比率是 0~1 的小数（`0.0452` = 4.52%） |
| 时间 | `YYYY-MM-DD`；不传 `as_of` 用配置里的演示基准日（默认 `2026-11-17`） |

## 1. 认证与账号（8）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| POST | `/api/auth/login` | 公开 | `{username, password}` → 下发 Cookie，返回用户（含 `must_change`） |
| POST | `/api/auth/logout` | 登录 | 删会话，清 Cookie |
| GET | `/api/auth/me` | 公开 | 当前用户；未登录返回 401（前端用它判断是否要显示登录页） |
| POST | `/api/auth/password` | 登录 | `{old_password, new_password}`；改完踢掉其它会话 |
| GET | `/api/auth/users` | owner | 账号列表（不含任何密码信息） |
| POST | `/api/auth/users` | owner | `{username, display_name, password, role}` |
| PATCH | `/api/auth/users/{user_id}` | owner | `{role?, disabled?, password?, display_name?}`，至少一项 |
| GET | `/api/auth/whoami` | 公开 | 调试用：返回是否启用鉴权、用户名 |

```bash
curl -c cookie.txt -X POST http://127.0.0.1:8000/api/auth/login \
  -H 'content-type: application/json' \
  -d '{"username":"admin","password":"StoreDoctor2026"}'

curl -b cookie.txt http://127.0.0.1:8000/api/auth/me
```

防爆破：同一用户名 5 次失败锁 5 分钟（内存计数，重启清零）。

## 2. 只读查询（8）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 库大小、订单数、最后日期、指标数、LLM 状态、planner 名称 |
| GET | `/api/metrics/catalog` | 24 个指标：名称、中文标签、单位、可用维度、同义词 |
| GET | `/api/overview?days=7&as_of=` | 健康分（0~100 + 等级）、告警、6 个核心 KPI、环比 |
| POST | `/api/query` | `{spec: QuerySpec}` → 行数据 + 解析后的 SQL 摘要 |
| POST | `/api/query/nl` | `{question, as_of?, window_days?, use_llm?}` → 解析出的 spec + 直接跑结果 |
| POST | `/api/playbook/search` | `{query?, root_causes?, metrics?, risk_max?, limit?, mode?}` → 策略卡 |
| GET | `/api/images/{sku_id}?role=main` | 主图 PNG；缺图 404 `image_missing`，role 非法 400 `invalid_role` |
| GET | `/api/llm/probe` | 真发一次「只回四个字」，返回耗时与 token；`mock` 模式返回 `ok:false` |

### QuerySpec

```json
{
  "metrics": ["gmv", "paid_orders"],
  "dimensions": ["dt"],
  "time": {"start": "2026-11-11", "end": "2026-11-17"},
  "filters": [{"field": "style", "op": "=", "value": "甜美"}],
  "order_by": [{"field": "gmv", "dir": "desc"}],
  "limit": 100
}
```

- 上限：`metrics ≤ 6`、`dimensions ≤ 3`、`filters ≤ 8`、`order_by ≤ 2`、`limit ≤ 5000`、时间跨度 ≤ 400 天；
- **未知字段是硬错误**：多传一个 `dims` 会得到
  `400 {"error":"invalid_spec","detail":[{"loc":"body.spec.dims","msg":"未知字段「dims」；只接受 metrics / dimensions / time / filters / order_by / limit"}]}`；
- 只能查 24 个指标和 5 个视图（`traffic/orders/ads/reviews/inventory`）能提供的维度与度量，别的字段一律 400，不拼 SQL。

## 3. 诊断（3）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/diagnose` | 见下 |
| GET | `/api/diagnose?as_of=&window_days=7&max_cards=5&critic=rules&material=true&replan=true` | 同上，查询参数版（方便浏览器直开） |
| POST | `/api/vision/inspect` | `{sku_id, role, mode?}` → 素材属性 + 问题码 + 折算根因/建议 |

`/api/diagnose` 入参（全部可选）：

| 字段 | 默认 | 说明 |
|---|---|---|
| `as_of` | 配置演示日 | 诊断基准日（含当天） |
| `window_days` | 7 | 诊断窗口 |
| `max_cards` | 5 | 最多返回几张卡 |
| `critic` | `rules` | `rules` 规则版反方审查（~0.6s）；`llm` 再让模型反驳一遍（+2s，只降不升） |
| `material` | false | 给 SKU 级卡补素材块（读 `image_feature`，不发视觉请求） |
| `replan` | true | 二轮复审：同 scope 扩到 14 天找必需辅证（+0.85s） |

返回骨架：

```json
{
  "as_of": "2026-11-17",
  "window": {"start": "2026-11-11", "end": "2026-11-17", "days": 7},
  "decomposition": {"gmv_now": 1014014.07, "delta_pct": -0.532, "expanded": [...]},
  "funnel": {"steps": [...]},
  "cards": [
    {
      "card_id": "card_001", "code": "R7", "title": "大促后透支",
      "scope": {"dim": "style", "value": "度假"},
      "confidence": 0.57, "severity": "high",
      "gmv_impact": -263681.0, "impact_share": 0.23,
      "narrative": "…", "evidence": [{"metric": "paid_orders", "baseline": 276.7, "current": 149.4, "delta_pct": -0.46, "z": -4.2}],
      "caveats": ["窗口内促销日占比变化 -0.57，量价对比需谨慎", "反方：…"],
      "critic": {"verdict": "weaken", "confidence_before": 0.64, "factor": 0.89, "objections": ["…"]},
      "material": {"score": 0.75, "findings": [...], "evidence": [...], "compare_summary": "…"}
    }
  ],
  "meta": {
    "cards_before_critic": 6,
    "critic": {"engine": "rules-v1", "checked": 5, "support": 3, "weaken": 2, "reject": 0, "elapsed_ms": 320},
    "replan": {"upgraded": 1, "demoted": 1, "dropped": 0, "elapsed_ms": 850},
    "material": {"requested": true, "attached": 2, "targets": 2, "degraded": false},
    "elapsed_ms": 2111
  }
}
```

被 Critic 驳回的卡不会出现在 `cards` 里，但记录在 `meta.critic.rejected` —— 结论可追溯。

## 4. 问诊 / SSE（1）

`POST /api/chat`，`{message, as_of?, window_days?}`，返回 `text/event-stream`。每个事件一行 `data: {...}`：

| 事件 | 关键字段 | 用途 |
|---|---|---|
| `plan` | `steps[{tool,args,why}]`、`planner_trace` | 先给用户看「准备怎么查」 |
| `tool_call` | `tool`、`args` | 开始调工具 |
| `tool_result` | `tool`、`ms`、`brief` | 工具完成与摘要 |
| `diagnosis` | `cards`、`meta` | 诊断卡（前端就地渲染） |
| `evidence` | 每条证据 | 证据表逐行推 |
| `critic` | `verdicts` | 反方意见 |
| `playbook` | `actions[{card_id,title,risk,expected_effect}]` | 建议动作 |
| `action_draft` | `type`、`params`、`risk_level` | 起草的待审动作 |
| `token` | `text` | 报告正文增量 |
| `done` | `elapsed_ms`、`planner`、`report_source`、`report_reason` | 收尾；`report_source` 是 `llm` 或 `template` |

```bash
curl -N -b cookie.txt -X POST http://127.0.0.1:8000/api/chat \
  -H 'content-type: application/json' \
  -d '{"message":"最近为什么掉得这么厉害","as_of":"2026-11-17"}'
```

## 5. 动作闭环（12）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/api/actions/types` | 登录 | 五类动作的定义、参数、风险等级、可执行条件 |
| POST | `/api/actions/dry-run` | 登录 | 只校验不改库：`{type, params, sku_id?}` |
| POST | `/api/actions` | 登录 | 直接建动作（跳过 LLM 起草） |
| POST | `/api/actions/draft` | 登录 | 按诊断上下文起草（`{sku_id, code, ...}`），body 是自由 JSON |
| GET | `/api/actions?status=&type=&limit=50&offset=0` | 登录 | 列表 + `status_counts` + `total` + `offset` + `has_more` |
| GET | `/api/actions/{action_id}` | 登录 | 单个动作（含审计时间线） |
| POST | `/api/actions/{action_id}/approve` | manager | `{approver?, role?, note?}`；risk 2 需 owner |
| POST | `/api/actions/{action_id}/reject` | manager | `{actor?, reason}` |
| POST | `/api/actions/{action_id}/execute` | manager | mock 执行，写 `store_state` 与 diff |
| POST | `/api/actions/{action_id}/rollback` | manager | 按审计里的 revert 写回 |
| GET | `/api/audit?action_id=&limit=50` | 登录 | 审计事件（`drafted/approved/rejected/executed/rolled_back`） |
| GET | `/api/trace/{trace_id}` | 登录 | 一条链路：`{trace_id, actions[], events[], count}`；事件顺序不保证，按 `created_at` 排 |

操作人（`actor/approver`）优先取登录用户，未登录（`AUTH_MODE=off`）才用请求体里的名字。

## 6. 创意工单（5）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| POST | `/api/creative/draft` | manager | `{sku_id, issues[], target, provider?, constraints?, note?}` |
| GET | `/api/creative?sku_id=&limit=20` | 登录 | 草稿列表 |
| GET | `/api/creative/{draft_id}` | 登录 | 单个草稿（图 + 文案 + 合规 + 改法） |
| GET | `/api/creative/asset/{draft_id}` | 登录 | 出图 PNG |
| POST | `/api/creative/{draft_id}/apply` | manager | 把草稿转成一条 `swap_creative` 待审动作 |

`provider`：`local`（PIL 本地改图，默认）/ `dashscope`（百炼生图，要 key）/ 不传按设置页。合规 `fail` 时不能起草。

## 7. 数据接入（14）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/api/ingest/schema` | 登录 | 四类数据（orders/traffic/products/refunds）的字段、别名、质量规则 |
| POST | `/api/ingest/preview` | owner | `multipart`：`file`、`dataset?`、`mapping?`（JSON 串）、`template_id?` → 识别 + 质量报告 + token；返回 `templates`（推荐模板）与 `template_used` |
| POST | `/api/ingest/commit` | owner | `{token, allow_warn?, confirm_changes?}`；有行会改已有数据时 **409** 要确认 |
| POST | `/api/ingest/undo` | owner | `{run_id}` 撤销这一批（删新增行、还原改动行） |
| GET | `/api/ingest/runs?limit=20` | 登录 | 批次记录：新增/变更/无变化、状态 |
| GET | `/api/ingest/capabilities` | 登录 | 已有数据与缺失指标（缺流量就算不出曝光类根因） |
| GET | `/api/ingest/health` | 登录 | 数据体检：每个数据集的覆盖 / 断档 / 新鲜度 / 状态，以及可用指标、可用根因、健康分 |
| GET | `/api/ingest/templates?dataset=` | 登录 | 已保存的列映射模板 |
| POST | `/api/ingest/templates` | owner | `{name, dataset, mapping, headers}` → 保存/覆盖（同数据集同名） |
| DELETE | `/api/ingest/templates/{template_id}` | owner | 删除模板；不存在 → 404 `template_not_found` |
| GET | `/api/ingest/profiles` | 登录 | 已配置的平台（Shopify / WooCommerce）：支持哪些数据集、还缺什么；密钥只回掩码 |
| GET | `/api/ingest/profiles/{profile_id}` | 登录 | 单个平台的配置与就绪状态；未知 → 404 `profile_not_found` |
| PUT | `/api/ingest/profiles/{profile_id}/config` | owner | `{vars?, secrets?}`；密钥传空串 = 删除；返回掩码与 `ready` |
| POST | `/api/ingest/pull` | owner | `{profile_id, dataset?, vars?, since?, until?, dry_run?, max_pages?}`；默认 `dry_run=true` 只预览，`false` 才写库 |

平台直连的流程是 **先试拉（`dry_run=true`）看条数与映射 → 再 `dry_run=false` 写入**；写入走同一套质量闸与幂等逻辑，失败时 `detail.code` 会是 `missing_secret` / `invalid_profile` / `missing_profile` / `pull_failed`（400）或 `remote_error`（502）。

映射的优先级是 **界面手改 > 选中模板 > 自动识别**；用模板的典型流程是「先传一次让它自动识别 → 把识别结果存成模板 → 下个月的导出文件直接选模板」。

```bash
curl -b cookie.txt -X POST http://127.0.0.1:8000/api/ingest/preview \
  -F file=@samples/taobao_orders.csv
```

409 的响应体带 diff：

```json
{"detail": {"code": "changes_need_confirm", "message": "1 行会覆盖已有数据，需要确认后再提交",
            "diff": {"inserted": 0, "updated": 1, "unchanged": 14,
                     "samples": [{"key": "TB20261110002", "changes": [{"field": "qty", "before": 1, "after": 2}]}]}}}
```

## 8. 促销日历（5）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/api/promo` | 登录 | `{periods[], count, range, promo_days, max_days, kinds}` |
| POST | `/api/promo` | owner | `{name, kind, start_dt, end_dt, note?}` → 201 + `sync` |
| PATCH | `/api/promo/{promo_id}` | owner | 改任一段，旧日期自动清标记 |
| DELETE | `/api/promo/{promo_id}` | owner | 删一段并清标记；删空后清掉全部 |
| POST | `/api/promo/rebuild` | owner | 全量重算（兜底） |

`kind`：`campaign`（平台大促）/ `store`（店铺活动）/ `other`；单段 ≤ 90 天。

## 9. 设置（4，均仅 owner）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/settings` | 当前生效配置；key 只回掩码（`sk-591…db05`）与 `has_key` |
| PUT | `/api/settings` | 改一项或多项；**传空串=删除该覆盖**，回到 `.env` |
| POST | `/api/settings/reset` | 清掉全部数据库覆盖 |
| POST | `/api/settings/test` | `{target:"chat"|"creative", base_url?, api_key?, model?}` 用 1 个 token 验 key |

## 9.5 诊断反馈与巡检摘要（3）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/diagnose/feedback` | 对一张卡表态：`{card_key, as_of?, verdict: correct\|wrong\|unclear, note?}`；同 `(card_key, as_of)` 覆盖 |
| GET | `/api/diagnose/accuracy?days=30&as_of=` | 人工判断的准确率（整体 + 分根因）；`unclear` 不计入分母 |
| GET | `/api/diagnose/digest?as_of=&max_cards=5` | 每日巡检摘要：一段可直接贴群的话 + 卡片清单（`is_new` 由 `diagnosis_seen` 判定） |

诊断卡现在带两个新字段：`card_key`（`code|dim|value`，反馈按钮的键）与
`wording`（`{tier: firm|lean|lead, label: 确定|倾向|只能给方向, hint}`）。

## 9.7 分页约定（M3，2026-12-01）

列表类接口统一用 `limit + offset`，响应带三个字段：

| 字段 | 含义 |
|---|---|
| `total` | 当前过滤条件下的总条数（不受 limit 截断） |
| `offset` | 本次起点 |
| `has_more` | `offset + len(items) < total`；前端只看这个字段决定要不要显示「加载更多」 |

覆盖：`/api/actions`、`/api/effects`、`/api/studio/listings`、`/api/studio/kb/docs`。
`limit` 上限 200（知识库 / 上架草稿）或 100（动作 / 效果），超出按上限处理，不报错。

## 9.6 口碑观察（1）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/diagnose/reputation?as_of=&window_days=14&baseline_days=28&limit=10` | 近 14 天均分明显下滑的 SKU 清单；**不是诊断结论**，仅提示人工查看。窗口 7~60、基线 14~180，越界返回 400 `invalid_window` |

## 9.7 可观测与预算（2）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 已含 `observability`：进程内请求数 / 5xx 数 / 慢请求数（≥1s）/ p95 / 最近慢请求清单；响应头带 `X-Request-ID` |
| GET | `/api/llm/usage?day=` | 今天的模型调用额度：自己用了几次、全店几次、还剩多少、按人拆分 |

所有接口的响应头都会回写 `X-Request-ID`：调用方传了就沿用，没传就生成 12 位。

## 9.8 动作效果回看（3）

动作执行后，用这个动作自己的目标指标（`effect_metric`）对比执行前 7 天，
看 3 / 7 / 14 天三个窗口。执行日当天不计入（当天已经受动作影响）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/actions/{id}/effect?refresh=false` | 单个动作的效果；默认读缓存，`refresh=true` 重算；动作不存在 404 |
| GET | `/api/effects?limit=50` | 已经算过的结论列表 + 按结论计数（**不会**临时重算） |
| POST | `/api/effects/refresh` | 重算所有已执行动作；店长及以上（`require_role("owner")`） |

返回骨架：

```json
{
  "action_id": "act_374ad1791b4b",
  "type": "restock_alert",
  "metric": "stockout_rate",
  "day": "2026-11-21",
  "verdict": "pending",
  "verdict_label": "待观察",
  "windows": [
    {"days": 3, "ready": false, "before": 0.2, "after": null,
     "delta": null, "verdict": "pending",
     "window": {"before": ["2026-11-14", "2026-11-20"],
                "after": ["2026-11-22", "2026-11-24"]}}
  ],
  "note": "动作在 2026-11-21 执行，但库里最新数据只到 2026-11-18，还没有效果数据"
}
```

判定口径：

- 改善 ≥ **+10%** → `effective`（有效）；恶化 ≥ 10% → `worse`（变差）；中间 → `no_effect`（无明显变化）；
- 越低越好的指标（断货率、退款率、退货率、点击成本）方向自动反过来；
- 窗口没走完 → `pending`（待观察），**没有数就写「没有数」，不写「无效」**；
- 基准是 0 时算不了百分比，但方向明确（断货率从 0 变成 0.5 → 变差），`delta` 为 `null`、`note` 说明原因。

## 10. 生产域 Studio（24，P0 + P1 + P2 + P3）

Studio 是「把问题变成能上的素材与文案」那一半。P1 起生成链已通：建工单 → `/run` 出图 + 质检 → 采纳进审批。知识库问答（P3）仍返回 501 `not_ready`；P2 的文案、合规、上架草稿与 CSV 已可用（**不假装成功**）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/studio/health` | 就绪状态（`ready` 五项）+ 六张表行数；登录可见 |
| POST | `/api/studio/briefs` | 建工单，body `{sku_id, goal, channel?, style?, size?, constraints?}`；店长及以上；`sku_id` 必须形如 `SKU0292` |
| GET | `/api/studio/briefs?limit=20` | 工单列表（按创建时间倒序） |
| GET | `/api/studio/briefs/{brief_id}` | 工单详情；不存在 404 `brief_not_found` |
| GET | `/api/studio/assets/{asset_id}` | 素材 + 质检记录 + `usable`；不存在 404 `asset_not_found` |
| POST | `/api/studio/briefs/{brief_id}/run` | **跑生成链**（需求 → 规划 → 出图 → 质检），返回 `{brief, requirement, plan, asset, review, verdict, score}`；店长及以上；媒体失败 502 `media_error` |
| POST | `/api/studio/briefs/{brief_id}/generate` | `/run` 的旧名字，行为相同（P0 时是 501） |
| GET | `/api/studio/assets?brief_id=xx` | 某张工单的素材列表；缺 `brief_id` 400 `missing_brief_id` |
| POST | `/api/studio/assets/{asset_id}/review` | 重跑质检，body `{must_fix?}`；返回 `{asset, review, verdict, score}` |
| POST | `/api/studio/assets/{asset_id}/accept` | 采纳：生成 `swap_creative` 待审动作；body `{reason?}`；非图片素材 400 `invalid_asset` |
| GET | `/api/studio/providers` | 可用生图通道与不可用原因（`local` 可用、`dashscope` 未接入） |
| POST | `/api/studio/briefs/{id}/copy` | 出文案，body `{asset_id?, use_llm?}`；返回 `{copy, asset}`，`copy.source` 为 `rules-v1` 或 `llm` |
| POST | `/api/studio/briefs/{id}/listings` | 组装上架草稿，body `{asset_id?, price?, stock?, title?, description?, bullets?}`；201；合规不过 **422** `compliance_failed`（带 `report` 与 `draft`） |
| GET | `/api/studio/listings?status=&limit=&offset=` | 上架草稿列表（含 `total` / `has_more`） |
| GET | `/api/studio/listings/{listing_id}` | 草稿详情（含 `compliance` 报告）；404 `listing_not_found` |
| PATCH | `/api/studio/listings/{listing_id}` | 改状态，body `{"status":"draft|ready|exported"}` |
| POST | `/api/studio/listings/{listing_id}/recheck` | 改完文案后重跑合规 |
| GET | `/api/studio/listings/{listing_id}/export.csv` | 导出 CSV（`text/csv`，带 BOM）；导出后状态置 `exported` |
| GET | `/api/studio/assets/{id}/file` | 取生成图（`image/png`，只允许读 `data/studio/` 下文件） |
| GET | `/api/studio/kb/docs?limit=&offset=` | 知识库资料列表（含 `total` / `has_more` 与 `stats{docs,chunks,chars}`） |
| POST | `/api/studio/kb/docs` | 上传资料（multipart：`file`、`title`）；201；400 `kb_rejected`（格式 / 大小 / 扫描件） |
| POST | `/api/studio/kb/url` | 抓网页入库，body `{url, title}`；201；400 `kb_rejected` |
| GET | `/api/studio/kb/docs/{doc_id}` | 资料详情（含全部切块）；404 `doc_not_found` |
| DELETE | `/api/studio/kb/docs/{doc_id}` | 删除资料（连带切块） |
| POST | `/api/studio/kb/ask` | 带引用问答，body `{question, evidence_ids?}` → `{status, answer, citations[]}` |

建工单的返回：

```json
{"brief_id": "brf_559122a68123", "sku_id": "SKU0292", "status": "draft",
 "ready": {"brief": true, "image": true, "copy": false, "listing": false, "kb": false},
 "note": "工单已建；用 POST /api/studio/briefs/{id}/run 跑生成链"}
```

分析域调 Studio 不经过 HTTP，而是 `app.studio.ports` 的三个函数（`request_creative` /
`creative_result` / `answer_with_evidence`）；这条边界由 `tests/test_domain_boundaries.py`
用 AST 扫描 import 强制。

## 11. 错误码

| 码 | HTTP | 含义 |
|---|---|---|
| `unauthorized` | 401 | 没登录 / 会话过期 |
| `invalid_spec` | 400 | QuerySpec 字段或取值不对（含未知字段） |
| `invalid_query` | 400 | SQL 编译或执行失败 |
| `invalid_window` / `invalid_date` | 400 | 窗口或日期不合法 |
| `invalid_critic` / `invalid_mode` / `invalid_role` / `invalid_risk` / `invalid_setting` | 400 | 枚举值不在允许范围 |
| `invalid_question` | 400 | 自然语言问题为空或过长 |
| `invalid_period` | 400 | 促销期不合法 |
| `index_missing` | 400 | 检索索引缺失（先跑 `python -m app.retrieval.build_index`） |
| `empty_update` | 400 | 改账号时一个字段都没传 |
| `sku_not_found` / `promo_not_found` / `run_not_found` | 404 | 目标不存在 |
| `image_missing` | 404 | 这个 SKU 没有主图 |
| `changes_need_confirm` | 409 | 导入会覆盖已有数据，要 `confirm_changes` |
| `undo_refused` | 409 | 这一批不可撤销（已撤过 / 状态不允许） |
| `vision_unavailable` | 503 | 视觉依赖不可用（无 key 且未装本地栈） |
| `invalid_ingest_file` | 400 | 文件太大 / 扩展名不支持 |

## 12. 最小可用调用序列

```bash
BASE=http://127.0.0.1:8000

# 1) 登录
curl -c c.txt -s -X POST $BASE/api/auth/login \
  -H 'content-type: application/json' -d '{"username":"admin","password":"StoreDoctor2026"}' >/dev/null

# 2) 一眼看健康
curl -b c.txt -s "$BASE/api/overview?days=7&as_of=2026-11-17"

# 3) 看诊断（带素材块）
curl -b c.txt -s "$BASE/api/diagnose?as_of=2026-11-17&material=true"

# 4) 问一句（流式）
curl -N -b c.txt -s -X POST $BASE/api/chat \
  -H 'content-type: application/json' -d '{"message":"为什么掉这么多"}'

# 5) 审批 → 执行 → 回滚
curl -b c.txt -s -X POST $BASE/api/actions/act_xxx/approve \
  -H 'content-type: application/json' -d '{"note":"同意"}'
curl -b c.txt -s -X POST $BASE/api/actions/act_xxx/execute
curl -b c.txt -s -X POST $BASE/api/actions/act_xxx/rollback \
  -H 'content-type: application/json' -d '{"reason":"再想想"}'
```
