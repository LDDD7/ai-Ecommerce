# 更新记录

## 2026-12-02 · 收尾：检索冷启动修复 + 交付说明

**修复**

- 向量模型（bge-m3，391 个权重、约 17 秒）改为启动时后台线程预热，不阻塞启动（启动 21ms）；
- 模型未就绪时检索只走 FTS（`meta.vec_pending=true`），首次 `/api/playbook/search` 从 **17.5s → 0.19s**，就绪后自动恢复混合检索（约 0.3s）。

**文档**

- 新增 `project/docs/delivery.md`：一页看完「能做什么 / 怎么跑 / 验证结果 / 不做什么 / 已知局限」；
- 接口数按 OpenAPI 实测改为 **93**；README 的 Studio 阶段改为 P3。

## 2026-12-02 · 可观测小件 + 模型日预算（1.10）

**新增**
- `X-Request-ID`：所有响应都回写（调用方传了沿用，否则生成 12 位），慢请求日志带同一个 ID。
- `/api/health` 增 `observability`：请求数 / 5xx 数 / 慢请求（≥1s）数 / p95 / 最近 20 条慢请求
  （进程内统计，重启归零）。
- `GET /api/llm/usage`：今天的模型调用额度（自己 / 全店 / 按人拆分）。
- LLM 日预算（`app/core/budget.py`，表 `llm_usage`）：默认 50 次/人/天、800 次/店/天，
  缓存命中不计次；超额抛 `LLMError`，规划器 / 报告 / 知识库问答自动回退规则版。

**修复**
- 预算表打不开（例如 DB 路径不存在）时不再中断调用，只记 debug 日志；
  额度记账失败也不影响已经拿到的结果。

**测试**：832 项全绿（+7 可观测、+11 预算）；`tsc` 0；`ui_check` 0 缺失。


## 2026-12-02 · 口碑观察（1.9）

**新增**
- `GET /api/diagnose/reputation`：近 14 天均分明显下滑的 SKU 清单（≥8 条评价、跌 ≥0.4 分），
  带免责声明，不产出根因、不写诊断卡。
- 诊断页「口碑观察」区块（可收起，无数据时说明门槛）。
- `docs/eval-report.md` §9.1：R6 为什么不可检出（类目聚合 0 命中、放宽窗口 2/10、每周 3.77 条评价）。

**修复**
- `reputation.observe` 现在同时接受 `str` 与 `date`（路由层传 date 曾抛 TypeError）。

**测试**：814 项全绿；`tsc` 0；`ui_check` 0 缺失。


**新增**
- 列表分页：`/api/actions`、`/api/effects`、`/api/studio/listings`、`/api/studio/kb/docs` 支持 `offset`，响应带 `total` / `has_more`；前端执行台与知识库有「加载更多」+「已显示 N / M 条」。
- 执行 / 回滚两步确认（第一次点变「确认执行？」，第二次才真调接口，可取消）。

**实测**
- 50 并发 mixed：200 请求 / 0 错误 / P95 859.7ms；50 并发 heavy（热缓存）：100 请求 / 0 错误 / P95 130.9ms。
- 全量 809 passed；`tsc` 0；`ui_check` 0 缺失。

**修复**
- 分页测试里 `payload_json` 必须写成 `{"params": {...}}` 形状，否则 `action_summary` 抛 `KeyError`。

## 2026-12-01 · 动作效果回看（1.7）

**新增**

- `app/actions/effect.py`：执行后 3 / 7 / 14 天对比动作自己的 `effect_metric`，基准执行前 7 天，执行日不计入；结论四档（有效 / 无明显变化 / 变差 / 待观察）；基准为 0 时只判方向不算百分比。
- 表 `action_effect` 缓存结论；`GET /api/actions/{id}/effect`、`GET /api/effects`、`POST /api/effects/refresh`（owner）。
- 前端动作抽屉「实际效果」：三窗口表格 + 一句结论说明。

**修复**

- 窗口超出数据范围时不再拿空区间去查库（否则 pydantic 直接报 `end 早于 start`）。
- 非「已执行」的动作明确提示状态，而不是笼统说「没有执行时间」。

**测试**

- `tests/test_effect.py` 8 项；全量 **806 passed**；`tsc` 0；`ui_check` 0 缺失。

# 更新日志

按交付里程碑记录（没有打 tag，日期是自然日）。数字都是实测，不是估算。

## 2026-12-01 · 诊断反馈、三档措辞与巡检摘要（1.6）

**新增**

- 诊断卡带 `wording`：按置信度折成三档措辞（确定 ≥0.75 / 倾向 0.55~0.75 / 只能给方向 <0.55），
  前端以标签形式显示，并带 `title` 提示。
- 每张卡「对 / 错 / 说不清」按钮：`POST /api/diagnose/feedback`，按 `(card_key, as_of)` 覆盖落库。
- `GET /api/diagnose/accuracy`：整体 + 分根因准确率（`unclear` 不进分母）。
- `GET /api/diagnose/digest` + 诊断页「今日巡检」：一段可贴群的摘要，标出 `[新]`/`[持续]` 与措辞档位。
- 新表 `diagnosis_feedback`。

**测试**：`tests/test_feedback.py` 10 项；全量 **798 passed**（当时口径）；`check_all --full` 7/7；`tsc` 0。

**实测**：演示日 3 张卡（确定 1 / 倾向 2）；提交一条反馈后 accuracy `{correct:1}`、digest `{total:3,new:3,firm:1}`。

---
## 2026-11-25 · 测试临时产物自动回收（1.2）

**问题**：需要真实数据的用例都把 78 MB 演示库复制到 .tmp/<模块>/<uuid>/ 再改，目录名随机、从不清理，
一轮全量测试涨 2~4 GB；.tmp 在 .gitignore 里，git status 看不见。

**改动**（只动 project/tests/conftest.py，不改任何用例）
- pytest_sessionstart：清掉三天前的残留随机目录（异常退出、Ctrl+C 留下的）；
- pytest_sessionfinish：会话正常结束（exit 0）时删除本次新建的随机目录；失败时保留，便于定位。

只处理名字是 6~32 位十六进制、位于 project/.tmp/ 下的目录；脚本、清单、样例不动。

**实测**：全量 690 passed（32s），单次运行创建约 243 MB、结束时全部回收，净增长 ≈ 0；
pytest tests/test_ingest.py 回收 10 个目录 / 20 MB。此前累积的 4.2 GB 旧副本未动（用户要求先不删）。

## 2026-11-26 · Studio P3 知识库（1.5）

### 新增

- `app/studio/kb/extract.py`：md / txt / html / pdf / docx / csv / xlsx / URL 八类来源统一读成文本；
  10MB、PDF 200 页、URL 10s/5MB 三道闸；扫描件、加密 PDF、二进制链接明确报错（不返回空文档）。
- `app/studio/kb/chunk.py`：按段落切块（400 字、80 字重叠），短块并回上一块。
- `app/studio/kb/service.py`：入库（sha256 去重）、网页抓取、关键词检索（中文二字边 + IDF 加权）、
  摘句成答案；有 key 时模型润色，**只接受落在检索块上的引用**，编造的编号整段丢弃并回退摘句。
- 6 个接口与前端「内容生产 → 知识库」页（上传文件 / 抓网页 / 问一问 / 资料清单）。
- `ports.answer_with_evidence` 接真实实现；`/api/studio/health` 变 `phase=P3`、`ready.kb=true`。

### 实测

全量 **760 passed**；`check_all --full` 7/7；`tsc` 0；`ui_check` 0 缺失；真机冒烟 10 项 PASS
（上传两份 → 重复上传命中复用 → 问答命中「按胸围选码」并带引用 → 「发票怎么开」返回 not_found → 删除）。

### 边界

不做 OCR；不做向量检索（关键词 + 摘句够用，且引用可核对）；不做增量更新（重新上传同一文件会整份重切）；
网页抓取不执行 JS（纯静态 HTML）。

## 2026-11-26 · Studio P2 文案 + 合规 + 上架草稿（1.4）

**新增**

- `app/studio/agents/copy.py`：规则稿（标题 = 款式 + 卖点 + 面料 + 颜色；卖点含尺码/价格行）
  + 可选模型润色；模型输出过三道闸（字段齐全 / 长度上限 / 不合规就整段回退），失败不阻断。
- `app/studio/agents/compliance.py`：九条正则规则（绝对化用语 / 医疗功效 / 站外联系与链接 /
  价格承诺 / 品牌风险）+ 长度与图片检查；`blockers` 按码去重，score = 1 − 0.35×fail − 0.10×warn。
- `app/studio/service.py`：`copy_for_brief`、`create_listing`（合规 fail 抛 `ComplianceError`，不落库）、
  `recheck_listing`、`export_listing_csv`（带 BOM 的一行 CSV）。
- `app/studio/store.py`：`studio_listing` 扩列（`sku_id / asset_id / keywords_json / category / stock / meta_json`），
  `_migrate_listing()` 用 `PRAGMA table_info` + `ALTER TABLE` 升级老库；新增 `add_listing / get_listing /
  list_listings / set_listing_status / update_listing`。
- 8 个接口：`POST /briefs/{id}/copy`、`POST|GET /briefs/{id}/listings`（201 / 422 `compliance_failed`）、
  `GET|PATCH /listings/{id}`、`POST /listings/{id}/recheck`、`GET /listings/{id}/export.csv`、
  `GET /assets/{id}/file`。
- 前端：`web/src/api-studio.ts` + `views/Studio.tsx` + `styles-studio.css`（导航新增「内容生产 → 工作台」），
  一页走完建单 → 出图 → 文案 → 合规 → 草稿 → CSV。

**测试**：`tests/test_studio_p2.py` 23 项（文案规则与模型回退、九类合规、草稿与迁移、CSV、HTTP 422/404）；
全量 **731 passed**（35.1s）；`tools.check_all --full` 7/7；`tsc` 0；`ui_check` 0 缺失。

**实测**：SKU0292 建单 → 出图 100ms 级 → 文案 6 条关键词 → 「全网最低价」被 422 拦下（`EXTREME_WORD`）→
改好后 201、合规 pass → CSV 带 BOM、导出后状态 `exported`。真机 smoke `RESULT PASS`。

## 2026-11-26 · Studio P1 生成链（1.3）

**新增**
- `app/studio/media/`：生图契约（`ImageSpec` / `ImageResult` / `MediaError`）+ 本地 PIL 渲染器
  （800×800、渐变背景 + 场景地标 + 人物 + 文字块 + 尺码表，`meta` 是**渲染时量出来的**属性）。
- `app/studio/agents/`：需求归一化（`parse_brief`）、规则规划（`FIX_RULES`：六个问题码 → 怎么改）、
  出图（`generate_image`）、质检（`review_asset`：尺寸 0.10 / 文字占比 0.25 / 必改项 0.45 / 水印 0.20）。
- `app/studio/service.py`：`run_brief`（五步编排，失败置 `failed`）、`review_existing`、`accept_asset`；
  动作工厂由 `app/main.py` 注入，Studio 不 import 分析域。
- 接口 5 个：`POST /briefs/{id}/run`、`GET /assets?brief_id=`、`POST /assets/{id}/review`、
  `POST /assets/{id}/accept`、`GET /providers`；health `phase=P1`，`ready.image=true`。

**修复**
- 质检里 `ISSUE_SPECS` 的值是 dict 而不是对象，`spec.label` 会抛 `AttributeError` → 统一走 `_label()`。
- 生成图默认带水印（继承了素材诊断的默认值），导致「自己生成的图被自己判 WATERMARK」→ 默认改为无水印。
- 量出来的 `meta` 缺 `width/height/size`，质检的尺寸项恒判失败 → 出图时补齐。

**测试**
- `tests/test_studio_p1.py` 18 项（确定性出图、四个问题码的规划、质检 pass/fail、端到端、采纳、HTTP）；
  全量 **708 passed**（31.4s）；`tools.check_all --full` 7/7；`tsc` 0；`ui_check` 0 缺失。
- 真机冒烟：建单 → `/run` **126ms** 出图 → 质检 `pass / 1.0` → 采纳生成 `swap_creative`（risk 1，待审）→ 工单 `ready`。

## 2026-11-25 · Studio P0（1.1）

分析域管「哪里有问题」，这一版开始搭另一半：**把问题变成能上的素材与文案**。P0 只做结构，
一行生成代码都没写——但这层结构决定了后面三阶段能不能不互相缠。

**新增**
- `app/studio/`：`schema.py`（六张表 `studio_brief` / `studio_asset` / `studio_review` / `studio_listing` / `kb_doc` / `kb_chunk`）、`store.py`（工单、素材与质检、知识库文档的最小读写，含 sha256 去重与外键级联）、`ports.py`（跨域唯一入口）、`api.py`（7 个接口）。
- 跨域口三个函数：`request_creative(brief)` 建工单、`creative_result(asset_id)` 取结果、`answer_with_evidence(question, evidence_ids)` 带证据问答（P3 前返回 `unavailable`，不抛异常）。
- 7 个接口：`GET /api/studio/health`、`POST|GET /api/studio/briefs`、`GET /api/studio/briefs/{id}`、`GET /api/studio/assets/{id}`、`POST /api/studio/briefs/{id}/generate`（501）、`GET /api/studio/kb/docs`、`POST /api/studio/kb/ask`（501）。
- `tests/test_domain_boundaries.py`：用 AST 扫全仓 import，分析域碰 `app.studio.*` 只能走 `ports`，Studio 只能依赖 kernel；另有一条「规则引擎自检」，防止规则写反导致假绿。
- `tests/test_studio_p0.py` 13 项：建表幂等、工单往返、素材外键、质检、知识库去重、三个跨域口、7 个接口（含 501 与 400）。

**实测**
- 全量 **690 passed**（31.9s）；`tools.check_all --full` **7/7 PASS（49.7s）**。
- 真机 smoke：`/api/studio/health` → `phase=P0`、`ready={brief:true, image:false, copy:false, listing:false, kb:false}`、六张表计数全 0 → 建工单 `brf_559122a68123` → 列表 1 → 详情 → `generate` 501 `not_ready`、`kb/ask` 501 `P3`、`sku_id=0292` 400。

**为什么先做结构**
- 先把「谁能 import 谁」用测试钉住，P1 再加生图链就不会顺手把 `diagnose` 拖进 Studio；六张表也提前隔离了将来拆库的迁移面。

## 2026-11-25 · 平台直连 L2（1.0）

文件导入解决了「任何平台都能进」，但商家每个月还要手工导一次。这一版做的是**配置驱动**的直连：新增平台 = 一份 YAML。

**新增**
- `app/ingest/remote/`：`profiles.py`（YAML 校验与加载）、`client.py`（四种翻页 + 重试 + `FetchMeta`）、`transform.py`（点路径 / `format` 组合键 / `from` 取首个非空 / 类型转换）、`secrets.py`（`ingest_secret` 与 `ingest_profile_var` 两张表，密钥只回掩码）、`service.py`（拉取 → 拆行 → canonical 校验 → 去重 → 入库）。
- 两份平台配置：`profiles/shopify.yaml`（header `X-Shopify-Access-Token`、Link 翻页、`line_items` 拆行、`{parent.id}-{item.sku}` 组合主键）与 `profiles/woocommerce.yaml`（query 双密钥、page 翻页）。
- 4 个接口：`GET /api/ingest/profiles`、`GET /api/ingest/profiles/{id}`、`PUT /api/ingest/profiles/{id}/config`、`POST /api/ingest/pull`（默认 `dry_run=true`）。
- 前端「数据导入」页新增「平台直连」区块：配置、试拉（不写库）、确认写入、结果与丢弃原因。
- 平台写入走的是同一套 `store.commit`：质量闸、幂等、批次记录、可撤销都照旧，下游语义层零改动。

**修复**
- httpx 的 `params={}` 会把 URL 上已有的查询串整个替掉，Link 翻页的 `page_info` 因此丢失、请求原地打转 → 改为 `params=request_params or None`，并加注释。
- 拉取失败曾被包成 500（`RemoteError` 没在 service 层导出）→ 现在 4xx/超时都映射成 502 `remote_error`，重试降到 2 次、连接超时 5s，最坏约 20s 返回。
- 远端请求的默认超时从 20s 降到 10s（连接 5s），避免界面等 60s。

**测试 / 实测**
- 新增 `tests/test_ingest_remote.py` 16 项（全部离线，`httpx.MockTransport` 扮演两个平台）：配置校验、鉴权注入、两种翻页、拆行与组合主键、dry-run 不写库、连续两次入库幂等、缺密钥、4xx 可读、HTTP 掩码与清空。
- 全量 **676 passed**；`tools.check_all --full` 7/7；`tsc --noEmit` 0；UI 类名互查 0 缺失。
- 真机 smoke：`/api/ingest/profiles` 返回两份配置 → 保存假令牌后 `ready=true`、掩码 `shpa…_123` → 指向不存在的域名试拉得到 502 `remote_error` → 清空后 `ready=false`（脚本 `project/.tmp/remote_smoke.py`）。

## 2026-11-25 · 数据体检（0.9）

新商家把第一批数据导进来之后，最常问的是「这样够用吗」。以前只能看行数，现在能给出结论。

**新增**
- `GET /api/ingest/health`：7 个数据集逐个给出行数、日期范围、断档天数、最后导入、新鲜度、状态与问题；再汇总成「可用指标 x/24」「可用根因 y/10」「健康分 0~100」。
- 健康分口径写死在代码里（`app/ingest/health.py`）：覆盖 70 分（每个数据集按 `MIN_ROWS` 判及格）、断档 15 分（`GAP_TOLERANCE=2`）、新鲜度 15 分（`STALE_DAYS=30`）。
- 前端「数据导入」页顶部新增「数据体检」区块：三行汇总 + 7 行明细表 + 问题清单，不新增导航项。
- 根因可用性直接读 `diagnose/hypothesis.py` 的指标依赖：缺流量 → 曝光类根因（R7/R8）直接标成不可用，不用等诊断跑完才发现。

**修复**
- 退货/评价的日期可能晚于「今天」（售后单、追评），新鲜度一度出现负数 → 统一按 0 处理，并补了回归断言。

**实测**
- 演示库：100 分 / A 级 / 指标 24 of 24 / 根因 10 of 10 / 促销日 50 天。
- 测试：660 项全绿（新增 10 项 `tests/test_ingest_health.py`）；`tools.check_all --full` 7/7；`tsc` 0；UI 类名互查 0 缺失。

## 2026-11-25 · 列映射模板（0.8）

**新增**

- **列映射模板**：`ingest_template` 表 + `/api/ingest/templates` 三个接口；`preview` 支持 `template_id`，映射优先级「界面手改 > 选中模板 > 自动识别」；返回里带按表头 Jaccard 相似度推荐的模板（≥0.5）。典型流程：先自动识别 → 把识别结果存成模板 → 下个月同平台导出直接选模板。前端「数据导入」页加了「已保存映射」chips 与「保存这份映射」。spec §26.4。
- 真机联调：同一份淘宝订单样例，`suggest` 能命中「淘宝订单导出」，用模板复跑的映射与首次识别**完全一致**，用错数据集时返回 400「这个模板是给「订单」用的…」。

**修复**

- **测试间状态污染（7 个用例失败的真因）**：`test_creative_service.py` 用 `monkeypatch.setenv("DB_PATH", …)` 切临时库，环境变量会被还原，但已缓存的 `Settings` 不会失效，导致后续 `test_settings` / `test_vision` 读写的是别人的库（`KeyError: 'llm_base_url'`、`source=cache`、`vision_cache` 多出 41 行）。修法：`tests/conftest.py` 增加 `pytest_runtest_teardown` 钩子，在 monkeypatch 还原之后 `get_settings.cache_clear()` + `runtime.refresh()`（fixture 收尾太早，所以用钩子）。

**测试**：650 项全绿；`tools.check_all --full` 7/7（50.3s）；`tsc` 0；`ui_check` 0 缺失。

## 2026-11-21 · 交付面收口（0.7）

**新增**

- **登录鉴权**：账号 / 三角色（`staff < manager < owner`）/ scrypt 密码 / HttpOnly Cookie 会话 / 5 次失败锁定 5 分钟；39 个接口全部纳入守卫；审计里的「操作人」改取登录用户（不再出现 `t9` 这种联调代号）。spec §27。
- **促销日历**：`promo_calendar` 为唯一真源，`rebuild_flags()` 回写 `dim_date.is_promo`；导入后按本批日期范围自动重算；设置页可增删改。spec §28。敏感性实测：把「双 11 返场」标进日历后，两张 R7 卡消失（`promo_skew` -0.57 → +0.13）。
- **链路页**（原 Trace）：概览 / 时间线 / 动作表，按 `created_at` 排序，全中文；从审批抽屉一键进入。
- **数据导入的差异确认与撤销**：提交前 diff（新增/变更/无变化），有覆盖风险返回 409 要确认；按批次撤销（删新增行、把改动行写回原值）；退款单号改为内容哈希，行序变化不再产生重复。

**修复**

- `/api/query` 对未知字段**静默忽略**（`dims` 写错会退化成全量汇总还返回 200）→ 四个 QuerySpec 模型全部 `extra="forbid"`，返回 400 并提示「未知字段「dims」；只接受 …」。
- 短查询检索失效：FTS5(trigram) 的 SQL `LIKE` 兜底对 <3 字的词恒为 0 行 → 改为取出后 Python 子串匹配（`尺码` 现在命中 `PB-R4-01`）。
- `import tools.*` 被 site-packages 的同名正规包遮蔽 → 新增 `project/tools/__init__.py`。
- 前端文案清理：去掉内部代号、`operator`/`mock`/`real` 这类开发口径，统一收进 `web/src/audit-labels.ts`；`trace` → 「链路」。
- **README 被 PowerShell 写坏后整份重写**（UTF-8 → GBK → U+FFFD 不可逆）。教训：中文文件永远不用 `Get-Content`/`Set-Content`。

**测试**：633 项全绿（当时口径）；`tools.check_all --full` 7/7；`tsc` 0。

## 2026-11-21 · 数据接入 + 自然语言查数（0.6）

- **数据接入**（`app/ingest/`）：CSV/XLSX → 四类 canonical 数据（订单/流量/商品/退款）→ 表头三级识别（别名 0.95 / 包含 0.80 / 内容形态 0.60）→ 质量闸（可解析率 / 金额恒等式 / 重复率 / 断档）→ 幂等 upsert + 整库备份 + `ingest_run`。前端「数据导入」页含映射确认与质量报告。spec §26。
- **自然语言查数**：`POST /api/query/nl`，模型只出 QuerySpec（拿不到写 SQL 的机会），失败回规则；解析结果 120s 缓存（同句第二次 26ms）。
- **过滤器编辑器**：字段/操作符/值三段式，`dt` 用日期比较、其它用等值/包含；未填完禁止运行；上限 8 条。spec §6.6。
- 素材挂载放宽到**所有 SKU 级卡**（原来只挂 R2/R4，导致演示日 `targets=0`、界面上的「生成改进素材」根本不出现）。

## 2026-11-21 · 评测、压测、创意工单（0.5）

- **评测集 70 条**（问数 20 / 诊断 25 / 动作 15 / 素材 10）：query 20/20、action 15/15、vision 10/10、diagnose 11/25（top-1 0.44 / top-3 0.52 / precision 0.387）。**top-3 未达 spec 的 0.80**，如实写进 [eval-report.md](project/docs/eval-report.md)。
- **压测**：三套件（light / mixed / heavy）；`/api/diagnose` 冷缓存 P95 **17.4s → 2.84s**（TTL 120s + single-flight），热缓存 56ms；20/30 并发 6 组全过、错误率 0。
- **创意工单**：问题码 → 本地 PIL 改图（文字占比 38.6% → 15.3%，322ms）/ 百炼生图（无 key 自动降级）→ 文案 + 合规 → 起草 `swap_creative` 待审动作。
- **执行台**：状态胶囊 + 计数、审批抽屉（参数 / 差异 / 审计时间线 / 审批-驳回-执行-回滚）、审计文案全部中文化（不出现 JSON）。

## 2026-11-20 · 动作闭环 + 设置 + 检测层修复（0.4）

- **动作闭环**（`app/actions/`）：五类动作（调价 / 调出价 / 换素材 / 发券 / 补货预警）、risk 0/1/2、幂等键 `sha256(type|store|sku|day|params)`、mock 执行写 `store_state`、回滚、`audit_log`、12 个接口。
- **设置页（BYO-key）**：`app_setting` + 运行时覆盖层；key 只进不出（掩码）；保存免重启生效；`/api/settings/test` 用 1 个 token 验 key。
- **检测层修复**：促销偏斜阈值 0.15 → 0.35（0.15 时把正常波动也压掉，误杀真实下滑）；新增促销口径匹配（默认关）；用 `refund_rate` vs `return_rate` 区分 R10 / R4。6 日 14 卡命中 11（79%）。
- **二轮复审**：`replan.py`（升级/降级/丢弃/跳过）+ `recheck.py`（同 scope 扩 14 天找辅证），卡数 19 → 13、精度 53% → 77%，召回不丢。

## 2026-11-19 · 诊断、检索、LLM、素材（0.3）

- **诊断引擎**：7d vs 28d 双窗口 + 泊松下限 + 两比例 z 检验；GMV = uv × cvr × aov 对数链式分解（残差 0）；维度贡献（比率用两期加权）；漏斗；证据链；R1–R10 假设打分；诊断卡。
- **Critic 反方审查**：七项检查（方向 / 上游 / 大盘 / 样本 / 促销 / 影响量级 / 重复），三档（<0.30 驳回、0.30–0.55 存疑、≥0.55 成立）；模型版可开关，单卡最多压 20%。归因精度 33% → 53%。
- **检索**：FTS5(trigram) + bge-m3(1024d) + RRF(k=60) + 三级重排（规则 / cross-encoder 过滤 / LLM listwise）；27 张策略卡。
- **LLM 网关**：重试、缓存、结构化 JSON、`/api/llm/probe`；**思考链必须关**——开思考 8718ms/644 tokens，关掉 2162ms/279 tokens。
- **编排 + SSE**：意图 → 计划（rule-v1 / llm-v1，工具白名单 ≤4 步）→ 工具 → 报告（模板 / 模型改写 + 数字白名单校验，7s 预算）。
- **素材诊断**：六码（缺尺码表 / 文字占比偏高 / 纯白底无场景 / 水印 / 拼接图 / 无模特）；mock 回放真值、vlm 现算；同行对比（同款式 Top10 中位）。

## 2026-11-18 · 立项、数据、语义层（0.1）

- 设计文档 28 节定稿（D1–D13 决策），技术栈 FastAPI + SQLite + React/Vite/TS。
- 合成数据：300 SKU / 180 天 / 196,213 单 / 10 类注入根因（`anomaly_gt`）/ 300 张主图 + 属性真值。
- 语义层：24 指标目录 + 5 个只读视图 + QuerySpec 校验 + 参数化编译（`mode=ro`、8s 看门狗、行数上限）。
- 演示基准日定为 **2026-11-17**（避开双 11 透支窗口），健康分 49（D 级）。

---

## 还没做（写在明处）

| 项 | 现状 |
|---|---|
| 诊断 top-3 0.52 → 0.80 | 未达 spec 目标，是当前最大差距 |
| 50 并发压测 | 只压到 30 |
| Docker 镜像构建 | 文件齐备（`project/docker/`、`docker-compose.yml`），本机 daemon 未起，未验证 |
| `web/dist` 生产构建 | 需要本机 `npm run build`（沙箱不允许 esbuild 子进程） |
| 平台 OAuth 直连 / 定时同步 | spec §21 有设计，只交付了文件导入 |
| 排练脚本 / 复盘页 | 未做 |
