# 双域拆分设计：经营分析（Analysis）× 内容生产（Studio）

- 状态：**方案已确认（v2，2026-11-24）**，待开工 P0
- 日期：2026-11-24（v1 同日）
- 范围：单仓双域（同一个 FastAPI、同一个 SQLite、同一套鉴权与审计），不拆微服务
- 关联：`2026-11-18-storedoctor-design.md`（现有 28 节主设计）、`project/docs/architecture.md`

---

## 1. 为什么拆

现有系统是「一条链」：查数 → 归因 → 策略 → 审批 → 执行。素材诊断（`app/vision`）与创意工单（`app/creative`）被挂在诊断卡下面，只是这条链的尾巴。

要接上 AgenticCommerce 那类能力（创意生成、上架、知识库），如果继续往同一条链上加，会出现三个问题：

1. 职责混：`/api/creative/draft` 到底算「诊断的补充」还是「独立生产任务」说不清；
2. 数据混：工单、素材、上架草稿和 `fact_orders` 挤在一个库里，没有命名边界；
3. 演示混：一个导航栏里既看经营又做图，讲故事时拉不开层次。

拆成两个域之后，产品叙事变成一条完整闭环：

> **分析域**发现「SKU0292 缺尺码表、主图文字过多」→ 派工单 → **生产域**出图、写文案、生成上架草稿 → 人工审批 → 回到**分析域**复盘换图后的转化变化。

## 2. 域定义

### 2.1 分析域（Analysis）

回答「出了什么问题、为什么、该做什么、做了有没有用」。

- 现有模块：`metrics` `diagnose` `query` `ingest` `orchestrator` `playbook` `retrieval` `actions` `promo` `eval` `insights`
- 现有接口：`/api/health` `/api/metrics/*` `/api/query*` `/api/overview` `/api/diagnose` `/api/chat` `/api/playbook/*` `/api/actions/*` `/api/audit` `/api/trace/*` `/api/ingest/*` `/api/promo/*` `/api/llm/probe` `/api/images/*` `/api/vision/inspect`
- 前端：体检台 / 诊断与证据 / 问诊 / 查数 / 数据导入 / 执行台 / 链路 / 设置

### 2.2 生产域（Studio）

回答「缺的素材、文案、上架信息，怎么把它做出来」。

- 新增模块：`app/studio/`（`agents` `media` `listing` `kb`）
- 新增接口：`/api/studio/*`（见 §6）
- 前端：内容生产（工作台 / 素材库 / 上架草稿 / 知识库）
- 迁入：`app/creative/` 的工单与渲染能力（改为 Studio 的 `media` 适配器之一，旧接口保留兼容）

### 2.3 明确不做（本期）

- 短视频生成（可灵等），只预留 `media` 适配器接口；
- 平台上架的**写入**（直接调用 Amazon/Shopify/抖店后台接口发布商品）：本期只做「适配器骨架 + CSV 导出 + 平台字段映射」，写入留到有商家授权后（见 §15）；
- Graph RAG（实体/关系/社区），本期用 FTS + 向量混合，图结构后置；
- LangGraph：沿用现有 `orchestrator` 的显式状态机 + 工具白名单，不引入新框架。
- 扫描件 OCR：PDF 只抽取文本层，图片型 PDF 会明确报「没有可抽取文本」，不做 OCR。

## 3. 目录与依赖规则

```
project/app/
  core/            # 共享内核：config / llm / auth / guards / settings_store / runtime / cache
  data/            # 合成数据与 schema
  metrics/         # 指标目录 + 视图 + QuerySpec + 编译器
  diagnose/ ...    # ↓ 分析域
  query/ ingest/ orchestrator/ playbook/ retrieval/ actions/ promo/ eval/ insights/ vision/
  studio/          # ↓ 生产域（新增）
    __init__.py
    schema.py      # pydantic 模型：Brief / Asset / Review / Listing / KbDoc
    store.py       # studio_* 表读写（单事务、可回滚）
    agents/
      requirement.py    # 工单 → 结构化需求
      planner.py        # 需求 → 创意方案（构图/文案要点/约束）
      image.py          # 方案 → 生图调用（provider 适配）
      review.py         # 质检（尺寸、文字占比、合规、与需求一致性）
      copy.py           # 标题 / 卖点 / 属性文案
      listing.py        # 组装上架草稿（CSV）
      kb.py             # 文档切片 + 检索 + 问答
    media/
      base.py           # ImageProvider 协议
      local.py          # 本地 PIL（现有 creative/local 迁入）
      dashscope.py      # 百炼万相（现有 creative/dashscope 迁入）
    api.py              # /api/studio/* 路由
```

**依赖方向（硬规则，用测试守住）**：

```
studio  ──→  kernel(core/data/metrics)  ←── analysis
   ↑                                        │
   └────────── 只通过 ports.py 的 3 个函数 ──┘
```

- `studio/` **不得** import `diagnose` / `actions` / `orchestrator` 的内部模块；
- `analysis` **不得** import `studio/agents` 的内部模块，只能调 `studio/ports.py`；
- `kernel` 不得 import 任何一域；
- 新增 `project/tests/test_domain_boundaries.py`：用 `ast` 扫描 import，违反即失败。

## 4. 域间契约（只有三个）

`app/studio/ports.py` 暴露，分析域与生产域都只认这三个函数：

```python
def request_creative(brief: dict) -> dict:      # 分析域 → 生产域：派工单
def creative_result(asset_id: str) -> dict:     # 生产域 → 分析域：产物 + 质检结论
def answer_with_evidence(question: str, *, evidence_ids: list[str]) -> dict:  # 知识库问答
```

| 契约 | 输入 | 输出 | 谁调 |
|---|---|---|---|
| `request_creative` | `{sku_id, issues[], target, constraints, source_card_id}` | `{brief_id, status, queued_at}` | 诊断卡「生成改进素材」按钮、`swap_creative` 动作 |
| `creative_result` | `asset_id` | `{asset_id, sku_id, image_path, copy, review{score, findings[]}, listing_draft_id}` | 分析域的效果复盘、执行台详情 |
| `answer_with_evidence` | `question`, `evidence_ids[]` | `{answer, citations[], confidence, degraded}` | 问诊页「问知识库」、设置页帮助 |

**事件**（复用现有 `audit_log`，不新建消息总线）：`studio.brief_created`、`studio.asset_generated`、`studio.review_failed`、`studio.listing_drafted`、`studio.applied`（人工采纳后回写分析域）。

## 5. 数据表（新库表，前缀 `studio_` / `kb_`）

| 表 | 关键字段 | 说明 |
|---|---|---|
| `studio_brief` | `brief_id PK, sku_id, issues_json, target, constraints_json, source_card_id, status(queued/running/done/failed), created_at` | 工单 |
| `studio_asset` | `asset_id PK, brief_id, sku_id, role, path, width, height, provider, prompt, features_json, status, created_at` | 生成的素材（图片） |
| `studio_review` | `review_id PK, asset_id, score, findings_json, verdict(pass/warn/reject), created_at` | 质检 |
| `studio_listing` | `listing_id PK, sku_id, title, bullets_json, attributes_json, platform, csv_path, status(draft/approved/exported), created_at` | 上架草稿 |
| `kb_doc` | `doc_id PK, title, source, path, sha256, chunks, created_at` | 知识库文档 |
| `kb_chunk` | `chunk_id PK, doc_id, idx, text, tokens, embedding BLOB, created_at` | 切片与向量（bge-m3 1024d；无模型时置空并标 `degraded`） |

所有写入沿用现有约定：单事务、`audit_log` 留痕、可回滚（`studio_*` 表记录 `before` JSON，撤销时还原）。

## 6. 接口（新增 `/api/studio/*`，15 个）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| POST | `/api/studio/briefs` | staff | 建工单（也可由诊断卡触发） |
| GET | `/api/studio/briefs` | staff | 列表（状态筛选、分页） |
| GET | `/api/studio/briefs/{id}` | staff | 详情（含计划与产物） |
| POST | `/api/studio/briefs/{id}/run` | manager | 执行生成链（同步返回或 202 + 轮询） |
| POST | `/api/studio/assets/{id}/review` | manager | 重新质检 |
| POST | `/api/studio/assets/{id}/accept` | manager | 采纳（写 `studio.applied`，进审批流） |
| GET | `/api/studio/assets` | staff | 素材库（按 SKU/状态/来源） |
| POST | `/api/studio/listings` | staff | 由上架信息生成草稿 |
| GET | `/api/studio/listings` | staff | 草稿列表 |
| POST | `/api/studio/listings/{id}/export` | manager | 导出 CSV（返回下载 URL） |
| POST | `/api/studio/kb/docs` | owner | 入库：`multipart`（md/txt/html/pdf/docx/csv/xlsx，≤10MB）或 `{url}` |
| GET | `/api/studio/kb/docs` | staff | 文档列表（含格式、块数、状态、失败原因） |
| DELETE | `/api/studio/kb/docs/{id}` | owner | 删除文档及其切片 |
| POST | `/api/studio/kb/ask` | staff | 问答（带 `citations`：`doc_id/chunk_id/原文片段`） |
| GET | `/api/studio/providers` | staff | 可用生图/向量 provider 与降级状态 |

> 注：`kb/docs` 的入库是同步的（单文档 ≤10MB、≤200 页 PDF），不需要异步任务队列；超过阈值直接 413/400 并说明上限。

**旧接口保留**：`/api/creative/*`（5 个）继续可用，内部转调 `studio.ports`，标记 `deprecated`，下个大版本再删。

**不改现有 60 个接口的路径**——改名会连带 53 个测试文件、前端 15 个 tsx、以及 4 份文档，收益不抵成本。域的「可见边界」由前端导航分组、文档目录、`/api/studio/*` 前缀三处体现。

## 7. 前端信息架构

导航两组，中间一条分隔线：

```
经营分析：体检台 · 诊断与证据 · 问诊 · 查数 · 执行台 · 链路
内容生产：工作台 · 素材库 · 上架草稿 · 知识库
（右侧：数据导入 / 设置 / 用户+角色+退出）
```

- `Studio.tsx`：工单列表（左）+ 详情（右：需求 → 方案 → 图 → 质检 → 采纳）
- `Assets.tsx`：素材库卡片墙（缩略图、SKU、来源、质检分、状态）
- `Listings.tsx`：草稿表格 + 「导出 CSV」
- `Knowledge.tsx`：文档列表 + 问答框（答案下方列引用，点开看原文片段）
- 诊断卡「生成改进素材」直接跳 `Studio` 并带上 `sku_id` 与 `issues`
- 样式沿用现有 token，新增 `styles-studio.css`（`st-*` 前缀类）

## 8. 权限

| 能力 | staff | manager | owner |
|---|---|---|---|
| 看诊断/查数/工单/素材库/知识库问答 | ✅ | ✅ | ✅ |
| 建工单、生成素材、质检、生成草稿 | ✅ | ✅ | ✅ |
| 采纳素材、导出上架 CSV | ❌ | ✅ | ✅ |
| 上传知识库文档 | ❌ | ❌ | ✅ |
| 配置生图 provider / 改 key | ❌ | ❌ | ✅ |

沿用 `require_role()`；审计 `actor` 取登录用户（现有机制）。

## 9. Agent 链（本期不接视频）

**生成链**（`agents/`，5 步，全部可单测）：

1. `requirement`：工单 → `{goal, must_fix[], must_keep[], tone}`；
2. `planner`：→ `{layout, copy_points[], constraints, prompt}`（LLM 出 JSON，失败回规则模板）；
3. `image`：`ImageProvider.generate(prompt, size)` → `local`（PIL 合成/改图，0 成本）或 `dashscope`（万相，需 key）；
4. `review`：尺寸、文字占比（阈值 0.35）、是否含尺码表/水印、与 `must_fix` 的一致性 → `score 0~1 + findings[]`；
5. `accept`（人工）：写入 `studio.applied`，生成 `swap_creative` 待审动作（走现有审批台）。

**文案链**：`copy` → 标题（≤30 字）、卖点（3 条）、属性表（材质/尺码/场景）→ 与现有 `dim_sku` 字段对齐，冲突时以商品信息为准。

**知识库链**：`kb` → 抽取（按格式，见下）→ 切片（600 字 / 80 重叠）→ 向量（bge-m3，缺模型降级 FTS）→ 混合检索（RRF k=60）→ 回答（`core/llm`，关思考）→ 引用校验（答案里每个事实必须能对上 `chunk`）。

**入库格式（首版全适配，不装新依赖，全部用 venv 里已有的库）**：

| 格式 | 抽取方式 | 已装依赖 | 边界 |
|---|---|---|---|
| `.md` / `.txt` | 直读，md 去标记（自带小清洗） | 标准库 | ≤ 10MB |
| `.html` / `.htm` | 去脚本样式 → 正文块 → 纯文本 | `bs4` + `lxml` | 单页，不执行 JS |
| `.pdf` | 文本层抽取，按页拼 | `pypdf`（备选 `fitz`/PyMuPDF） | ≤ 200 页；扫描件无文本层 → 明确报错 |
| `.docx` | 段落 + 表格按序拼接 | `python-docx` | ≤ 10MB |
| `.csv` / `.xlsx` | 每行拼成「列名: 值」，作为结构化文档 | 标准库 / `openpyxl` | ≤ 5 万行 |
| `url` | `httpx` 抓取（超时 10s、最大 5MB、仅 http/https）→ 复用 html 抽取 | `httpx` + `bs4` | 单页；反爬/登录墙会失败并给出原因 |

抽取结果统一成 `{title, source, text, pages?, meta{format, bytes, sha256}}`，`kb_doc.chunks` 记为切出的块数；
同一 `sha256` 重复上传直接返回已有 `doc_id`（幂等）。失败原因写进 `meta.reason`，不静默吞掉。

## 10. 测试与门禁

- 新增 `project/tests/test_studio.py`（≥ 24 项）：工单 CRUD、生成链离线（FakeImageProvider）、质检拒绝（文字占比超限）、采纳生成动作、CSV 导出字段、知识库问答引用校验、无 key 降级。
- 新增 `project/tests/test_kb_extract.py`（≥ 12 项，**测试里现场造样本**）：md/txt 直读、html 去脚本、pdf 文本层（用 `fitz` 生成一页 PDF 再抽取）、docx 段落+表格、csv/xlsx 行拼装、url 用本地 `http.server` 起临时站点、扫描件 PDF 报「无可抽取文本」、超大文件拒绝、sha256 幂等、坏编码回退 `gb18030`。
- 新增 `project/tests/test_domain_boundaries.py`（1 项，但很关键）：`ast` 扫描三层 import 规则。
- `tests/test_api_studio.py`（≥ 8 项）：权限矩阵（staff 不能采纳）、错误码、`/api/studio/providers` 降级。
- `app/eval/suites/` 加 `studio_suite.py`：10 条工单（缺尺码表/文字过多/纯白底/无水印…），门禁 `review 判定与人工标注一致率 ≥ 0.8`。
- 前端：`tsc` 0、`ui_check` 0 缺失；新增页面纳入 `ui_check`。

## 11. 分四期落地

| 期 | 内容 | 验收 | 工期 |
|---|---|---|---|
| P0 | 目录与研究：`studio/schema.py` + `store.py` + 边界测试 + 空壳路由 | 边界测试绿、60+14 接口全 200/401 正确 | 1 天 |
| P1 | 生成链：工单 → 方案 → 生图（默认 local，M2 起切百炼默认）→ 质检 → 采纳动作 | 离线测试通过，`local` 出图 800×800，质检分可解释 | 2 天 |
| P2 | 上架：文案链 + 草稿 + CSV 导出 + 前端「上架草稿」 | 导出文件能直接给运营用 | 1.5 天 |
| P3 | 知识库：六类格式抽取 + 入库 + 混合检索 + 问答 + 引用 + 前端「知识库」 | 10 个问题答对 ≥ 8，引用可点开；六类格式各有测试 | 2.5 天 |

每期都可独立演示、可回滚（新增表 + 新增路由，不动老路径）。

## 12. 与仓库的关系

开发仍在本目录 `E:\llm\third\Ecommerce`，提交到 `upload\StoreDoctor-2026-11-21`（远端 `LDDD7/ai-Ecommerce`）：

1. 每期结束跑 `pytest`、`tsc`、`check_all`；
2. 用 `.tmp\manifest2.py` 重新生成清单 → `make_upload_folder.py` 同步到 upload 目录（`data/`、`node_modules`、`.env` 不进去）；
3. 在 upload 目录 `git add -A && git commit`，提交信息按 `feat(studio): P1 生成链` 这样的粒度；
4. `git push` 需要你在 Git Bash 里执行（沙箱里 GCM 起不来）。

## 13. 风险与边界

| 风险 | 处理 |
|---|---|
| 生图成本（万相约 ¥0.2/张） | **分期默认**：P1–M1 默认 `provider=local`（PIL，0 成本，确定性，可测试）；M2 起在有 key 的实例上把默认切成 `dashscope`，无 key 或失败自动回落 local。百炼单次 ≤2 张，且在设置页显式填 key 后才可用 |
| 无平台 API 权限 | 上架只出 CSV，字段按抖店/淘宝后台列名对齐，导入即可用；平台直连走 §15 的适配器，有授权再开 |
| 知识库质量取决于文档 | 六类格式都可入库，但明确「回答只基于已入库文档」，答不上就说不知道（`degraded=true`）；引用可点回原文 |
| 扫描件 PDF 无文本层 | 明确报「这份 PDF 没有可抽取文本（可能是扫描件）」，不做 OCR，也不假装成功 |
| URL 抓取受反爬/登录墙影响 | 单页抓取、超时 10s、最大 5MB；失败给状态码与原因，支持手工「另存为 HTML 再上传」兜底 |
| 双域耦合回潮 | `test_domain_boundaries.py` + `ports.py` 单一入口 |
| 表变多、库变重 | 新增 6 张表，仍是单文件 SQLite；备份沿用 `ingest.backup` 机制 |

## 14. 需要确认的四点

1. 旧 `/api/creative/*` **保留兼容**（我的建议），还是直接改名到 `/api/studio/*`？
   → **按建议保留**（2026-11-24）。
2. 新表前缀用 `studio_*` + `kb_*`，可以吗？
   → **按建议**（2026-11-24）。
3. `P1` 的默认生图先用 **local（PIL）**，百炼作为可选，你认可吗？
   → **已确认（2026-11-24）**：先 local；后续 M2 阶段再把默认切成百炼（有 key 时），无 key / 失败回落 local。
4. 知识库首版只支持 **md/txt 上传**，不接网页抓取，可以吗？
   → **改为全适配（2026-11-24）**：md / txt / html / pdf / docx / csv / xlsx + URL 抓取，六类抽取器都有测试；不做 OCR。

确认后我按 P0 → P1 → P2 → P3 的顺序做，每期结束向你汇报一次。

## 15. 电商平台接入（新增章节）

### 15.1 现在能做什么

| 通道 | 现状 | 能拿到什么 | 前提 |
|---|---|---|---|
| **导出文件导入** | ✅ 已可用（`app/ingest`） | 订单 / 流量 / 商品 / 退款四类；自动识别表头、质量闸、幂等入库 | 商家从后台导出 CSV/XLSX |
| **ERP 导出** | ✅ 同一通道 | 聚水潭 / 旺店通 / 店小秘 / 马帮的「订单明细」导出 | 商家有 ERP |
| **平台授权直连** | ⛔ 未做 | 订单、商品、流量（取决于平台开放能力） | 平台 OAuth + 应用资质（见 15.2） |
| **平台写入（上架）** | ⛔ 未做 | 发布商品、改价、改库存 | 平台写权限，通常需 ISV 审核 |

结论：**「读」可以马上解锁主流平台；「写」短期只能落到 CSV/人工上传。**

### 15.2 各平台的门槛

| 平台 | 读（订单/商品） | 写（上架/改价） | 资质门槛 |
|---|---|---|---|
| Shopify | Admin API（自定义 App Token，店铺自己就能建） | 同左 | **低**：商家在自己店铺后台生成 token 即可，无需平台审核 |
| 抖店（抖音电商） | 开放平台「店铺授权」 | 需要类目/应用审核 | 中：需企业资质 + 应用审核 |
| 淘宝/天猫 | 开放平台 TOP，需 ISV 或商家自研应用 | 同上，且有发布频率限制 | 高：ISV 入驻或商家自研报备 |
| 京东 | 宙斯开放平台 | 同上 | 中高 |
| 拼多多 | 开放平台 | 同上 | 中 |
| 亚马逊 | SP-API（需卖家中心开发者注册） | 同上 | 高：审核 + 区域 |

### 15.3 适配器设计（本期只搭骨架）

```
app/ingest/adapters/
  base.py        # SourceAdapter 协议：list_orders(since)/list_products()/list_traffic(since) → canonical rows
  csv_file.py    # 已有能力封装（默认）
  shopify.py     # Admin API（token）——本期可实现只读
  douyin.py      # 占位：OAuth 流程 + 订单拉取（待资质）
  taobao.py      # 占位：TOP 网关（待 ISV）
```

- 适配器**只负责取数**，输出仍走 `canonical.py` → `quality.py` → `store.commit()`，与文件导入共用质量闸与幂等；
- 每个适配器实现 `probe()`：连不上/无权限时返回明确原因，界面显示「未授权」而不是报错；
- 凭证存 `app_setting`（现有加密掩码机制），不进 `.env`；
- 本期验收：`csv_file` 全通 + `shopify.probe()` 能识别「有 token / 无 token」，其余两个只留接口与 `NotImplemented` 说明。

### 15.4 建议的推进顺序

1. **先修数据质量展示**：导入后 `capabilities()` 已经会告诉你「缺流量 → 曝光类根因不可用」，把它做成「数据体检」页（半天，收益最大）；
2. **Shopify 只读直连**（1–1.5 天）：门槛最低，能演示「授权即用」；
3. **抖店只读**（2–3 天，需你的企业资质与应用审核，周期不由我们控制）；
4. **写回（上架/改价）**：等前三条跑顺、且有商家明确要求再做。

> 所以「现在能否接入其他电商平台」的答案是：**读——文件导入已经能接所有平台；直连只有 Shopify 能立刻做，抖店/淘宝需要资质与审核周期。** 如果只是演示「多平台」，最快的路径是把各平台的导出文件各准备一份样例（我们已有淘宝/抖音/Shopify/ERP 四份），而不是去等 API 审核。
## 实施状态

- **P2 已完成**（2026-11-26）：文案（规则 + 可选模型润色）、合规检查（九条正则 + 长度/图片）、上架草稿与 CSV 导出、前端「内容生产 → 工作台」；新增 8 个接口；	ests/test_studio_p2.py 23 项；全量 731 passed。
- **P3 已完成**（2026-11-26）：知识库 8 类来源解析（md/txt/html/pdf/docx/csv/xlsx/URL）、400 字切块、关键词检索（中文二字边 + IDF 加权，不用 FTS5）、带引用问答；新增 4 个接口 + 前端「内容生产 → 知识库」页；`tests/test_studio_kb.py` 29 项；全量 760 passed。
- **P1 已完成**（2026-11-26）：`app/studio/media/`（契约 + 本地渲染）、`app/studio/agents/`（需求/规划/出图/质检）、`service.py`（run / review / accept）、新增 5 个接口；`tests/test_studio_p1.py` 18 项；全量 708 passed。
- **P0 已完成**（2026-11-25）：`app/studio/` 六张表、`store.py`、`ports.py`、7 个接口、`tests/test_studio_p0.py` 13 项与 `tests/test_domain_boundaries.py` 5 项；全量 690 passed。
- P1（生图链）/ P2（文案与上架）/ P3（知识库）未开始。
