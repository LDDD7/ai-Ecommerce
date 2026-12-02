# StoreDoctor · 电商店铺经营诊断与动作闭环 Agent

> 一个能自己查数、归因、给方案、等人批准、执行、再复盘的店铺经营 Agent。
> 不是又一个「问问 RAG」——它要能**指出问题、拿出证据、动手执行**。

## 当前进度（2026-12-02）

单店、本机自用版本已收尾：**832 项后端测试全绿**，`tools.check_all --full` 7/7，前端十视图完成，180 天回测 **检出 7/10、精度 52%、误报 0.26 张/天**。

一页看完「能做什么 / 怎么跑 / 哪里不行」：[交付说明](project/docs/delivery.md)。

## 快速开始

```powershell
cd E:\llm\third\Ecommerce\project
python -m tools.dev --skip-checks      # 起后端 8000（前端构建产物存在时同端口托管）
python -m tools.check_all --full       # 离线自检：测试 + 策略卡 + 素材 + 诊断 + 环境（不花额度）
```

- 只想起前端热更新：另开终端 `cd web; npm run dev` → http://localhost:5173 ；
- 想直接看：打开 http://127.0.0.1:8000 （端口与运行手册里的 `tools.dev` 一致）。

**首次打开会要求登录**，账号 `admin`：

- 本仓库自带的演示库：密码已改成 `StoreDoctor2026`（`must_change=0`），可以直接登；
- 全新库：启动时若没配 `AUTH_ADMIN_PASSWORD`，会随机生成密码并写到 `project/.tmp/first-run.txt`，首次登录必须改密；
- 换库 / 重 seed 之后按第二种情况走。

### 角色与权限

| 角色 | 能做什么 |
|---|---|
| 运营 `staff` | 查数、看诊断、问诊、让 Agent 起草动作、看链路 |
| 店长 `manager` | 上一档 + 审批、执行、驳回、回滚 |
| 店主 `owner` | 上一档 + 设置（含 key）、数据导入与撤销、促销日历、账号管理 |

登录态是 HttpOnly Cookie（页面拿不到 token，也不存 token）；密码用 scrypt 哈希；同一账号 5 分钟内连错 5 次会被锁 5 分钟。本机调试可设 `AUTH_MODE=off` 关掉鉴权（接口全部放行，仅用于自动化测试）。

完整步骤、配置项、评测命令、已知坑：[运行手册](project/docs/runbook.md)。

## 现在能做什么

| 能力 | 入口 | 实测 / 说明 |
|---|---|---|
| 体检台：健康分、成交额恒等式、异常预警 | 体检台页 / `GET /api/overview` | 演示日 2026-11-17：健康分 50（D）、6 张预警 |
| 诊断：7d vs 28d 检测 → 恒等式分解 → 维度贡献 → 漏斗 → 证据链 → 根因 → Critic → 两轮复审 → 硬门槛 → 分流 | 诊断页 / `GET /api/diagnose` | 回测 171 天：检出 7/10、精度 52%、误报 0.26 张/天 |
| 三档措辞 + 对 / 错 / 说不清 + 每日巡检摘要 | 诊断页 / `POST /api/diagnose/feedback` | 措辞由最终置信度决定（≥0.75 确定 / ≥0.55 倾向 / 其余只给方向） |
| 口碑观察（R6 降级：只提示，不下结论） | 诊断页 / `GET /api/diagnose/reputation` | 合成数据密度下几乎不出货，诚实写在交付说明里 |
| 问诊：意图 → 计划（规则 / 模型）→ 工具 → 报告（模板 / 模型改写）→ SSE | 问诊页 / `POST /api/chat` | 冷启动 5.8s / 命中缓存 1.8s |
| 查数：结构化勾选 + 自然语言 + 过滤器 | 查数页 / `POST /api/query`、`/api/query/nl` | 规则 22~82ms；模型 4.2~5.5s（同句 120s 内 26ms） |
| 策略库 27 张卡 + 混合检索 + 三级重排 | `POST /api/playbook/search` | 冷启动已修：首次请求只走 FTS（约 0.2s），模型就绪后自动混合（约 0.3s） |
| 执行闭环：五类动作、风险分级、审批、mock 执行、回滚、审计、链路 | 执行台页 / `/api/actions*` | 幂等键 `sha256(type + store + sku + day + params)`，动作全 mock |
| 动作效果回看：3 / 7 / 14 天对比目标指标 | 动作抽屉 / `GET /api/actions/{id}/effect` | 有效 / 无明显变化 / 变差 / 待观察，说明「为什么」 |
| 数据接入：CSV / XLSX 自动识别 → 映射模板 → 质量闸 → 幂等入库 → 撤销 | 数据导入页 / `/api/ingest/*` | 四份样例全 pass；同文件二导「无变化 15 行」 |
| 平台直连：Shopify / WooCommerce 配置驱动拉取 | 数据导入页 / `/api/ingest/pull` | 离线 MockTransport 验证；**没有真实令牌，未接真店** |
| 数据体检：覆盖范围、断档、过期、可用指标与根因 | 数据导入页 / `GET /api/ingest/health` | 演示库 100 分 / 24 指标 / 10 根因全可用 |
| 素材诊断：属性抽取、同行对比、问题折回 R2 / R4 | 诊断卡素材块 / `/api/vision/*` | mock 10/10；真机字段 88.3%（detail=low） |
| 内容生产：工单 → 出图（local/PIL）→ 质检 → 文案 → 合规 → 上架草稿 + CSV | 工作台页 / `/api/studio/*` | 出图 126ms、质检分 1.0、合规不过 422 |
| 知识库：8 类解析（含 PDF / DOCX / URL）→ 切块 → 带引用问答 | 知识库页 / `/api/studio/kb/*` | 29 项测试；无引用不回答 |
| 促销日历：商家声明 → 回写 `dim_date.is_promo` | 设置页 / `/api/promo*` | 演示库 3 段 / 50 天；改了会改变 R7 判定 |
| 登录鉴权 + 账号管理 | 登录页 / `/api/auth/*` | 三角色、HttpOnly 会话、首次改密 |
| 可观测：请求 ID、慢请求日志、health 计数 | 响应头 / `GET /api/health` | 每次响应带 `X-Request-ID`；≥1s 记慢请求 |
| 模型日预算：50 次/人/天、800 次/店/天 | `GET /api/llm/usage` | 超额自动降级为规则版，不报错 |

## 它解决什么问题

女装店铺运营每天要回答三个问题：**为什么掉了？是哪个 SKU / 渠道 / 环节掉的？现在该动什么、动了会怎样？**

传统 BI 停在看板，通用 chatbot 停在给一段分析。这个项目做完整闭环：

```
巡检发现异常 → 拆解归因 → 定位到证据 → 匹配策略卡 → 人工审批 → 执行(mock) → 复盘
```

## 四个设计取舍

| 取舍 | 选择 | 理由 |
|---|---|---|
| Agent 是否直接写 SQL | **否**，只输出 `QuerySpec`，由语义层编译 | 口径唯一、防注入、可审计 |
| 是否让 Agent 自己改价 | **否**，人审闸门 + dry-run + 幂等 + 可回滚 | 真实业务红线，也是岗位 JD 关键词 |
| 是否用 LangGraph | **否**，显式状态机 | 编排要能在链路页逐帧回放，黑盒反而碍事 |
| 诊断结论要不要被质疑 | **要**，Critic 先规则后模型，再过硬门槛 | 只给结论不给反方意见的诊断，不可信 |

## 目录结构

```
project/
  app/
    core/config.py      # pydantic-settings 配置（全部环境变量）
    core/llm.py         # OpenAI 兼容网关：重试、缓存、关思考、结构化 JSON、日预算
    core/auth.py        # 账号 / 角色 / 会话（scrypt + HttpOnly Cookie）
    core/guards.py      # require_role / actor_of（审计取登录用户）
    core/observability.py  # 请求 ID、慢请求、计数
    core/budget.py      # 模型日预算（按人 + 全店）
    diagnose/           # 检测 / 分解 / 贡献 / 漏斗 / 证据 / 假设 / 诊断卡 / Critic / 复审
                        # + guard（硬门槛、分流、出卡门槛）+ feedback + digest + reputation
    playbook/           # 27 张策略卡（YAML）+ 严格 schema + 检索
    retrieval/          # FTS5(trigram) + bge-m3 + RRF 混合召回 + 三级重排（后台预热）
    orchestrator/       # 意图 → 计划（rule-v1 / llm-v1）→ 工具 → 报告（模板 / 模型改写）→ SSE
    vision/             # 素材诊断：属性抽取（mock 回放 / VLM）、同行对比、问题折回根因
    ingest/             # 数据接入：canonical + 表头识别 + 质量闸 + 幂等入库 + 撤销
                        # + 映射模板 + 数据体检 + remote/（平台直连）
    studio/             # 生产域：工单 / 生图 / 质检 / 文案 / 合规 / 上架草稿 / 知识库（P0–P3）
    actions/            # 五类动作：schema / 护栏 / 幂等 / 执行 / 回滚 / 审计 / 效果回看
    query/              # 自然语言 → QuerySpec（模型出 JSON，规则兜底）
    data/               # schema.sql + generator.py + seed.py
    metrics/            # catalog.yaml（24 指标）+ views + spec + compiler
    insights/overview.py# 体检台概览：健康分、异常卡、30 天趋势、款式分布
    api/                # routes / actions_routes / creative_routes / auth_routes / promo_routes
  tools/                # dev / check_all / load_test / vision_eval / backtest / backtest_report …
  tests/                # 832 项 pytest（全部离线，不打真模型）
  samples/              # 四份仿真导入样例（淘宝订单 / 抖音流量 / Shopify 商品 / ERP 退款）
  docs/                 # 项目文档（交付 / 架构 / 接口 / 数据模型 / 开发 / 运行 / 设计）+ 评测与压测报告
  docker/               # Dockerfile + entrypoint（镜像未在本机构建验证）
  web/                  # React 18 + Vite 7 + TS 5.9（十视图）
```

## API

共 **93 个接口**（`/api` 前缀），完整参数、错误码、curl 示例见 [接口说明](project/docs/api.md)。按域分组：

| 组 | 数量 | 代表接口 |
|---|---|---|
| 认证与账号 | 8 | `/api/auth/login`、`/me`、`/password`、`/users` |
| 只读与语义层 | 10 | `/api/health`、`/api/metrics/catalog`、`/api/query`、`/api/query/nl`、`/api/settings`（4 个）、`/api/llm/probe`、`/api/llm/usage` |
| 体检台 | 1 | `/api/overview` |
| 诊断 | 6 | `/api/diagnose`（GET/POST）、`/feedback`、`/accuracy`、`/digest`、`/reputation` |
| 问诊与检索 | 2 | `/api/chat`（SSE）、`/api/playbook/search` |
| 动作闭环 | 15 | `/api/actions*`、`/api/audit`、`/api/trace/{id}`、`/api/effects`、`/api/actions/{id}/effect` |
| 素材与创意 | 7 | `/api/images/{sku}`、`/api/vision/inspect`、`/api/creative/*` |
| 数据接入 | 14 | `/api/ingest/{schema,preview,commit,undo,runs,capabilities,health,templates,profiles,pull}` |
| 促销日历 | 5 | `/api/promo` CRUD + `/rebuild` |
| 生产域 Studio | 25 | `/api/studio/briefs*`、`/assets*`、`/listings*`、`/kb/*`、`/providers`、`/health` |

几个值得单独说的：

- **未知字段是硬错误**：`POST /api/query` 传 `dims` 会 400 并告诉你「只接受 metrics / dimensions / time / filters / order_by / limit」，不会静默退化成全量汇总；
- **`/api/chat` 是 SSE**：`plan / tool_call / tool_result / diagnosis / evidence / critic / playbook / action_draft / token / done / error`；
- **`/api/ingest/commit` 有 409**：会覆盖已有数据时必须带 `confirm_changes`，返回差异样本；`/api/ingest/undo` 可按批次撤销；
- **`/api/studio/briefs/{id}/listings` 有 422**：合规不过不落库，返回逐条 `checks` 与要改的字段。

## 合成数据与注入根因

单店、女装·连衣裙、300 SKU、180 天（2026-05-23 ~ 2026-11-18，当前库到 2026-12-02）、约 19.6 万单。生成器按业务规则下推：曝光 → 点击 → 详情 → 加购 → 支付 → 退款 → 评价，带渠道差异、帕累托热度、周内 / 月度季节性、大促（618 / 99 / 双 11）。

注入 **10 类已知根因**作为 ground truth（`anomaly_gt`），让归因可以被客观打分：

| 代码 | 根因 | 注入信号 |
|---|---|---|
| R1 | 竞品降价战 | cvr ×0.80，竞品价 ×0.88 |
| R2 | 主图素材衰减 | ctr ×0.62 |
| R3 | 热销断货 | 订单 ×0.38 |
| R4 | 尺码信息缺失 | 退款率 ×1.9 |
| R5 | 投放 ROI 恶化 | 花费 ×1.45 |
| R6 | 差评爆发 | cvr ×0.85 |
| R7 | 大促后疲劳 | 曝光 ×0.60（全店） |
| R8 | 竞争加剧 | 曝光 ×0.72 |
| R9 | 价格带错配 | cvr ×0.78，价格 ×1.12 |
| R10 | 物流时效恶化 | 退款率 ×1.5 |

R6 的诚实结论：**在当前数据密度下不可检出**（每 SKU 每周 3.77 条评价，7 天窗口 3~4 条），只保留「口碑观察」入口，见 [评测报告 §9.1](project/docs/eval-report.md)。

## 实测数字（可直接引用）

| 项 | 数字 |
|---|---|
| 后端测试 | **832 passed**（全部离线） |
| 自检门禁 | `tools.check_all --full` **7/7 PASS**（约 60s） |
| 诊断回测（171 天） | 检出 **7/10** · 精度 **52%** · 误报 **0.26 张/天** · 0.51 卡/天（[评测报告](project/docs/eval-report.md)） |
| 诊断 top-3（70 条评测集） | 0.52（**低于目标 0.80，是当前最大差距**） |
| 数据 | 300 SKU / 180 天 / 约 19.6 万单 / 24 指标 / 49 张表 |
| 归因精度（6 个诊断日） | 加 Critic 前 33% → 加 Critic 后 53%；两轮复审后 77% |
| 素材诊断 | mock 10/10（字段 60/60）；真机 VLM 字段 88.3%（detail=low，1.3s/图） |
| 一次问诊端到端 | 冷启动 5.8s / 命中缓存 1.8s |
| 压测 light（20 并发 200 请求） | P50 64ms / P95 103ms / 0% 错误 / RPS 294 |
| 压测 mixed（50 并发 200 请求） | P50 582ms / **P95 860ms** / P99 883ms / 0% 错误 / RPS 82.5 |
| 压测 heavy `/api/diagnose` | 冷缓存 P95 2842ms（加缓存前 17360ms）/ 热缓存 P95 56ms / 0% 错误 |
| 压测 heavy（50 并发 100 请求，热缓存） | P95 131ms / 0% 错误 / RPS 453 |
| 策略检索冷启动 | 首次 0.19s（FTS 兜底）/ 模型就绪后 0.3s（修前 17.5s） |
| Studio 出图 + 质检 | 126ms、800×800、质检分 1.0（可解释四项） |
| 知识库 | 8 类解析、29 项测试、问答必带引用 |

## 已知局限

1. **诊断精度 52%**：上限由 R6 决定——差评检不出，窗口内其他波动被填进版面；
2. **top-3 命中 0.52**，低于 spec 的 0.80；
3. **素材真机 88.3%** 是在合成图上测的，换真实主图要重测；
4. **单进程**：SQLite + 内存缓存，50 人同时用没问题，上百人需要换 PG + 多实例；
5. **无调度**：巡检摘要要人点，没有「每天 9 点自动发」；
6. **没有真实数据校准**：所有数字来自合成数据，接真实店铺前不要引用精度。

## 文档

| 想知道 | 看这份 |
|---|---|
| 一页看完：能做什么、怎么跑、哪里不行 | [交付说明](project/docs/delivery.md) |
| 怎么跑起来、怎么演示、踩过哪些坑 | [运行手册](project/docs/runbook.md) |
| 这东西怎么拼起来的、为什么这么设计 | [架构说明](project/docs/architecture.md) |
| 93 个接口怎么调、错误码是什么 | [接口说明](project/docs/api.md) |
| 库里有什么表、24 个指标怎么算 | [数据模型与指标口径](project/docs/data-model.md) |
| 要改代码：环境、测试、约定、改动配方 | [开发指南](project/docs/development.md) |
| 评测怎么打分、准确率到底多少 | [评测报告](project/docs/eval-report.md) |
| 压测数据与容器化 | [压测报告](project/docs/load-report.md) |
| 完整设计（36 节，含每条阈值的依据） | [设计说明](project/docs/superpowers/specs/2026-11-18-storedoctor-design.md) |
| 版本演进 | [CHANGELOG](CHANGELOG.md) |

文档索引与术语表在 [project/docs/README.md](project/docs/README.md)。

## 部署

```powershell
cd project
docker compose up --build     # 首次自动生成数据；需要 Docker Desktop 在跑
```

镜像只含后端 API（`python:3.12-slim`，非 root），前端用 `npm run build` 出 `dist/` 后交给任意静态服务器。
容器里默认 `EMBED_MODE=off`、`RERANK_MODE=rule`（不装 2.5GB 本地模型，检索自动降级到 FTS + 规则分）。

**当前状态：本机自用，Docker 镜像未构建验证**（按你的要求暂不做）；本机构建前端用 `node web/scripts/build_prod.mjs`（绕开沙箱的 spawn EPERM）。

## 路线图

| 阶段 | 内容 | 状态 |
|---|---|---|
| W1 | 数据 / 语义层 / 诊断四件套 / 体检台与诊断页 | ✅ |
| W2 | 策略卡 + 混合检索 + 编排与 SSE + LLM 网关 / 规划器 / 报告改写 + Critic | ✅ |
| W3 | 动作闭环（审批 / 执行 / 回滚 / 审计）+ 执行台 + 链路 + 压测 + 容器化文件 | ✅ |
| 阶段 2 | 素材诊断 + 创意工单 + 数据导入 + 促销日历 + 登录鉴权 | ✅ |
| 阶段 2 | 映射模板 + 数据体检 + 平台直连（L2）+ 自然语言查数 | ✅ |
| 阶段 3 | 180 天回测 + 硬门槛 / 分流 + 三档措辞与反馈 + 巡检摘要 + 动作效果回看 + 口碑观察 | ✅ |
| 阶段 3 | 50 并发分页与二次确认 + 可观测 + 模型日预算 + 检索冷启动修复 + 交付说明 | ✅ |
| 待办 | 归因 top-3 0.52 → 0.80（需真实数据或更强的 R6 检测）、平台写入、自动巡检调度 | ⏳ |
