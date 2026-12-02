# 交付说明（2026-12-02）

一句话：**一个能在本机跑起来、能演示完整闭环、并且知道自己哪里不行的店铺经营诊断 Agent。**

## 1. 现在能做什么

| 能力 | 入口 | 状态 |
|---|---|---|
| 体检台：健康分、成交额恒等式、异常预警 | 体检台页 / `GET /api/overview` | ✅ |
| 诊断卡：7d vs 28d 检测 → 恒等式分解 → 维度贡献 → 漏斗 → 证据链 → 根因 → Critic → 二轮复审 → 硬门槛 → 分流 | 诊断页 / `GET /api/diagnose` | ✅ 回测 7/10、精度 52%、误报 0.26/天 |
| 三档措辞 + 对/错/说不清 + 每日巡检摘要 | 诊断页 / `POST /api/diagnose/feedback` | ✅ |
| 口碑观察（R6 降级：只提示、不下结论） | 诊断页 / `GET /api/diagnose/reputation` | ✅ 合成数据上几乎不出货（诚实说明） |
| 问诊：意图 → 计划（规则/模型）→ 工具 → 报告（模板/模型改写）→ SSE | 问诊页 / `POST /api/chat` | ✅ 冷 5.8s / 热 1.8s |
| 查数：结构化 + 自然语言 + 过滤器，模型只能产 QuerySpec | 查数页 / `POST /api/query`、`/api/query/nl` | ✅ |
| 策略库 27 张卡 + 混合检索 + 三级重排 | `POST /api/playbook/search` | ✅ |
| 执行闭环：五类动作、风险分级、审批、mock 执行、回滚、审计、链路 | 执行台页 / `/api/actions*` | ✅ |
| 动作效果回看：3/7/14 天对比目标指标 | 动作抽屉 / `GET /api/actions/{id}/effect` | ✅（演示库执行日之后无数据，显示「待观察」） |
| 数据接入：CSV/XLSX 自动识别 → 映射模板 → 质量闸 → 幂等入库 → 撤销 | 数据导入页 / `/api/ingest/*` | ✅ |
| 平台直连：Shopify / WooCommerce 配置驱动拉取 | 数据导入页 / `/api/ingest/pull` | ✅ 离线 MockTransport 验证；无真实令牌 |
| 数据体检：覆盖范围、断档、过期、可用指标与根因 | 数据导入页 / `GET /api/ingest/health` | ✅ |
| 素材诊断：属性抽取、同行对比、问题折回 R2/R4 | 诊断卡素材块 / `/api/vision/*` | ✅ mock 100%、真机字段 88.3% |
| 内容生产：工单 → 出图（local/PIL）→ 质检 → 文案 → 合规 → 上架草稿 + CSV | 工作台页 / `/api/studio/*` | ✅ |
| 知识库：8 类解析（含 PDF/DOCX/URL）→ 切块 → 带引用问答 | 知识库页 / `/api/studio/kb/*` | ✅ |
| 促销日历：商家声明 → 回写 `dim_date.is_promo` | 设置页 / `/api/promo*` | ✅ |
| 登录鉴权：账号 / 三种角色 / HttpOnly 会话 / 首次改密 | 登录页 / `/api/auth/*` | ✅ |
| 可观测：`X-Request-ID`、慢请求日志、health 计数 | 响应头 / `GET /api/health` | ✅ |
| 模型日预算：50 次/人/天、800 次/店/天，超额自动降级 | `GET /api/llm/usage` | ✅ |

## 2. 怎么跑起来

```powershell
cd project
& 'E:\llm\third\test\k12\.venv\Scripts\python.exe' -m tools.dev --skip-checks   # 后端 8000
cd web; npm run dev                                                                  # 前端 5173（需本机）
```

- 演示库账号：`admin` / `StoreDoctor2026`（全新库见 `.tmp/first-run.txt`）；
- 演示日 2026-11-17：诊断 3 卡（R7 甜美、R3 SKU0292、R3 SKU0270）。

## 3. 验证结果（2026-12-02 最后一次）

| 项 | 结果 |
|---|---|
| `pytest` | **832 passed**（全部离线） |
| `tools.check_all --full` | **7/7 PASS**（55.9s） |
| `tsc --noEmit` | 0 |
| `ui_check.mjs` | 0 缺失 / 2 既有未使用 |
| `build_prod.mjs` | 成功 |
| 180 天回测 | 检出 7/10、精度 52%、误报 0.26 张/天 |
| 50 并发 | mixed P95 860ms、0 错误 |

## 4. 不做什么（写在明处）

- **Docker / 定时任务 / 备份恢复**：本机自用，暂不做（用户明确）；
- **平台写入**：不调淘宝/京东/抖音的写接口，上架只到 CSV；
- **真实数据校准**：目前全部数字来自合成数据，接真实数据前不要引用精度；
- **R6 差评爆发**：当前数据密度下不可检出，只保留「口碑观察」入口；
- **多店 / 多租户**：单商家单实例，`store_id` 只有一个；
- **安全**：Cookie 非 Secure、无 CSRF、失败计数在内存——内网自用可以，公网不行。

## 4.5 启动与检索的冷启动（已处理）

后端启动时会在**后台线程**加载向量模型（bge-m3，约 17 秒），不阻塞服务：

- 模型没就绪时，`/api/playbook/search` **只走 FTS**，约 100~200ms 返回，`meta.vec_pending=true` 标明「这次没有向量」；
- 就绪后自动恢复混合检索（FTS + 向量 + RRF），约 300ms；
- 日志里能看到 `[retrieval] 向量模型已就绪（17486ms）`；模型不可用时检索永久退回 FTS，不影响问诊。

（这是最后一次收尾时实测发现并修掉的：修之前第一次点「问诊/策略」要等 17.5 秒。）

## 5. 已知局限（按影响排序）

1. **诊断精度 52%**：上限由 R6 决定（差评检不出，窗口内其他波动被填进版面）；
2. **top-3 命中 0.52**，低于 spec 的 0.80 目标——规则版归因的天花板；
3. **素材真机 88.3%**：残余错误在文字占比边缘与场景混淆；
4. **单进程**：SQLite + 内存缓存，50 人同时用没问题，上百人需要换 PG + 多实例；
5. **无调度**：巡检摘要要人点，没有「每天 9 点自动发」。

## 6. 文档在哪

- 想知道「怎么拼的」：[architecture.md](architecture.md)
- 想知道「接口怎么调」：[api.md](api.md)
- 想知道「指标怎么算」：[data-model.md](data-model.md)
- 想改代码：[development.md](development.md)
- 想跑起来 / 演示：[runbook.md](runbook.md)
- 想知道「为什么这么设计、哪里不行」：[spec](superpowers/specs/2026-11-18-storedoctor-design.md) 36 节 + [评测报告](eval-report.md)
