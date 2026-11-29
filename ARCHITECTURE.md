---
status: current
owner: knowledge-service
last_verified: 2026-11-29
verified_against: "hermes-custom main / hermes-agent-main main"
---

# Hermes Knowledge Architecture

> 状态：current
>
> 最后核对：2026-11-29
>
> 对应代码：`hermes-custom` `main` + `hermes-agent-main` `main`

## 1. 职责边界

```text
用户
  -> Hermes Runtime：消息入口、主 Agent、工具注册、原生 Dashboard、投递
       -> Hermes Knowledge Service：Capture / Library & Topic / Reading / RAG /
            Theme / Knowledge Card / Review / Canvas / Research / Librarian /
            Answer / Knowledge Graph / Folder write jobs / Run ledger
            -> SQLite + Knowledge Files + Topic registry
       -> Hermes Life（可选）：生活记录、提醒
```

**Runtime 不拥有 Knowledge 业务逻辑。** Runtime 只做三件事：

1. 把用户消息路由给主 Agent；
2. 调用 Knowledge Service 的 HTTP 接口，或通过 `POST /api/tools/{module}/{function}` 调用白名单 bridge；
3. 展示预览、来源、草稿和确认动作。

**Knowledge Service 拥有：**

- Knowledge 数据的读写；
- Markdown / SQLite 的一致性；
- 确认令牌、写入任务、运行记录；
- 对 Runtime 的 HTTP 契约。

Research 是独立研究子系统，不是 RAG 的一个模式：入口是 `bridge/research_bridge.py`，实现放在 `agents/research/`（planner、synthesis、evidence、orchestration 等，约 8800 行）。`bridge/research/` 只保留兼容薄壳，让旧 import 返回同一个模块对象；新研究逻辑只写 `agents/research/`，不要再往兼容壳里加业务代码。

Life Assistant 是第三个、可选的能力项目；本仓库不读写 Life 数据。

## 2. 两种运行模式

| 模式 | 开关 | 用途 | 写路径 |
|---|---|---|---|
| HTTP（生产推荐） | `HERMES_KNOWLEDGE_URL` + `HERMES_KNOWLEDGE_TOKEN` | 正常运行 | Runtime → Knowledge Service → 存储 |
| Local（仅开发） | `HERMES_KNOWLEDGE_LOCAL_ROOT` | 离线调试、老脚本 | Runtime 直接 import 本仓库 |

规则：

- **不要同时配置 URL 和 LOCAL_ROOT。** URL 优先。
- HTTP 模式必须能在没有本地 checkout 的机器上启动。
- Local 模式不是生产部署方案；启动日志会打印 `local` 并给出警告。
- `HERMES_CUSTOM_ROOT` 是 `HERMES_KNOWLEDGE_LOCAL_ROOT` 的旧别名，只用于兼容。

## 3. 子系统地图

| 子系统 | 入口 | 存储 / 真相源 |
|---|---|---|
| Capture | `bridge/capture_bridge.py`、`agents/capture_agent.py`、`agents/extractors/`；`/api/capture-drafts`、`/api/captures` | `captures/*.md`（正文 + frontmatter）、`_archive/raw/*.md`、`capture_drafts`、`capture_metadata` |
| Library / Topic | `bridge/library_view.py`、`agents/library_agent.py`、`bridge/folder_store.py`、`agents/folder_service.py`；`/api/library/*` | frontmatter `folder_path`、`<vault>/.hermes/knowledge_folders.json`、`capture_metadata.folder_path`、`garden_cards.source_theme` |
| Reading | `bridge/reading_bridge.py`、`db/reading_repo.py`；`/api/reading/*` | `reading_sessions`、`reading_turns`、`reading_evidence`、`reading_drafts` |
| RAG | `bridge/rag_bridge.py`、`bridge/rag_continue_bridge.py`、`bridge/knowledge_search.py`、`agents/rag_agent.py`；`GET /api/knowledge/search` | `capture_embeddings`、`capture_search_fts`、`citation_events`；回答附 Source Map |
| Theme | `bridge/theme_bridge.py`、`agents/theme_agent.py`、`agents/theme_graph.py`；工具 `theme_scan`（含候选查看） | `captures.theme_scanned_at`、`pending_questions`、`knowledge_edges`；可选 `themes/*.md` 导出 |
| Knowledge Card | `bridge/garden_bridge.py`、`agents/garden_agent.py`、`agents/garden_card_payload.py`；`/api/garden/*`、`/api/knowledge/cards` | `garden_cards`、`garden_drafts`（内容在 `payload_json`） |
| Review | `agents/review_agent.py`、`bridge/review_bridge.py`；工具 `daily_review` / `review_followup` / `review_feedback` | `review_items` |
| Canvas | `bridge/canvas_bridge.py`、`agents/canvas_agent.py`；工具 `generate_canvas` | 可选 `.canvas` 导出文件；没有独立表 |
| Research | `bridge/research_bridge.py`、`bridge/research_bridge_facade.py`、`agents/research/`（`bridge/research/` 仅为兼容壳）；工具 `research_with_web` | `agent_runs` / `agent_run_events` 运行记录；答案经 Answer 落为 `reading_drafts` |
| Librarian | `bridge/librarian_bridge.py`、`agents/library_agent.py`；工具 `audit_library` | `data/repair_reports/librarian-*.json`；修复写回 Capture / 索引 |
| Answer | `bridge/answer_bridge.py`、`bridge/web_context_answer.py`；`/api/knowledge/answer-drafts` | `reading_sessions` / `reading_turns` / `reading_evidence` / `reading_drafts`；确认后写 Capture Note 或 Knowledge Card |
| Knowledge Graph | `agents/knowledge_graph.py`；`/api/knowledge/graph`、`/api/knowledge/graph/refresh` | `knowledge_edges` |
| Folder write jobs | `workers/knowledge_write_worker.py`、`db/write_job_repo.py`、`bridge/knowledge_job_submit.py`、`agents/folder_service.py` | `knowledge_write_jobs`。文件夹改名 API 默认同步，设置 `worker.enabled: true` 后提交队列并等待 worker |
| Run ledger | `bridge/run_ledger.py`、`bridge/agent_run_bridge.py`、`db/agent_run_repo.py`、`agents/run_evidence.py`；读 `GET /api/knowledge/object-events` | `agent_runs`、`agent_run_events`、`agent_run_objects` |

Runtime 的 envelope 工具统一通过 `bridge/result_envelope.py` 返回结果；HTTP 模式下由 `api/routes/tools.py` 的白名单执行，请求不能自选模块或函数。

## 4. 数据所有权

| 对象 | 唯一真相源 | 派生/缓存 | 不要做 |
|---|---|---|---|
| Capture Note | `captures/*.md` frontmatter + body | `capture_metadata` 的查询索引 | 在 DB 里再存一份 title/summary/tags |
| Raw Evidence | `_archive/raw/*.md` | 无 | 把 raw 当默认 RAG 证据 |
| Topic / Folder | frontmatter `folder_path` + `<vault>/.hermes/knowledge_folders.json` | `capture_metadata.folder_path` | 三处各写各的 |
| Knowledge Card | `garden_cards`（SQLite） | 可选 Markdown export | 把 `garden/*.md` 当主存储 |
| Theme View | `pending_questions`、`knowledge_edges`、`captures.theme_scanned_at`（SQLite） | 可选 `themes/*.md` export | 创建不存在的主题表；把 Theme View 当 Topic |
| Review | `review_items` | 无 | 再给 `captures` 留一套复习字段 |
| Research Run | `agent_runs` / `agent_run_events` | `reading_drafts`（可保存草稿） | 把网页结果直接写进 `captures` |
| Embedding | `capture_embeddings` / `garden_cards.embedding` | 无 | 再从 `captures` 读旧向量 |
| Run / audit | `agent_runs`、`agent_run_events`、`agent_run_objects` | 无 | 用日志替代台账 |

**Capture 文本的规则**：Markdown 是正文和 frontmatter 的真相；SQLite 只做路由、索引和状态。新增字段前先问：它能不能从 Markdown 重建？能，就不要在 DB 再存一份。

**Card / Theme 的规则**：它们是结构化对象，SQLite 是真相；Markdown 只是可选导出。删除或重建导出文件不能影响卡片本身。

**命名的规则**：`garden_cards.source_theme` 是历史列名，值就是专题（`folder_path`），不是一张独立主题表。真实主题数据只在 `pending_questions`、`knowledge_edges` 和 capture 的 `theme_scanned_at` 等既有列里。

## 5. 写路径规则（单写入口）

1. **所有 Knowledge 写操作必须经过 Knowledge Service。**
   - HTTP 模式下，Runtime 使用 `integrations.hermes_knowledge.client.KnowledgeClient`；
   - 不允许 Runtime 在 HTTP 模式下直接 `UPDATE captures`、写 vault 文件或调用 `_knowledge_custom_module`。

2. **每个对象只有一个写服务：**
   - Capture：`bridge/capture_bridge.py`
   - Library / Topic：`bridge/library_view.py`（条目写）、`bridge/folder_store.py`（注册表）、`agents/folder_service.py`（重命名唯一入口）
   - Reading / Answer：`bridge/reading_bridge.py`、`bridge/answer_bridge.py`
   - Knowledge Card：`bridge/garden_bridge.py`
   - Theme：`bridge/theme_bridge.py` + `agents/theme_agent.py`
   - Review：`agents/review_agent.py` + `bridge/review_bridge.py`
   - Research：`bridge/research_bridge.py` + `agents/research`
   - Canvas：`bridge/canvas_bridge.py`（只导出）
   - Librarian：`bridge/librarian_bridge.py`（审计；修复委托 `agents/library_agent.py`）

   `docs/INVENTORY.md` 的 “Table writers” 是代码级清单，不是“每张表只能有一个 SQL 文件”。同一个领域写服务可以由 repo、agent、迁移/修复脚本多个模块组成；判定标准是**同一对象不能有第二条 HTTP/业务写路径**。迁移和 repair 脚本不算业务写路径，但必须默认 dry-run 或可回滚。

3. **写操作必须可审计：**
   - 使用 `knowledge_write_jobs` 记录阶段；
   - 使用 `agent_runs` 记录运行；
   - 修改已有 Markdown 时使用备份（`_archive/write_backups/`）。

4. **用户确认优先：**
   - AI 可以生成草稿；
   - 不能在没有确认动作的情况下覆盖、修复或删除持久知识。
   - HTTP 知识卡片确认令牌绑定草稿版本；同一事务内消费令牌并保存卡片。草稿修改后必须重新确认。
   - 资料笔记详情的 `note_revision` 来自显示正文的同一份 Markdown（包括 frontmatter）。
     Dashboard 保存时通过 `expected_revision` 把编辑绑定到该版本；版本不匹配时返回
     `409 capture_revision_conflict`，不覆盖磁盘上的内容。两条 Capture PATCH 路由共用版本校验；
     未传版本的旧 API 客户端仍保持原行为。
   - 伴读增强草稿绑定生成时的资料笔记版本；源文件变更后必须重新生成草稿。替换正文前先保存并登记备份。
   - 专题改名先在 `knowledge_write_jobs` 持久化待处理资料 ID，再改写文件。数据库事务与阶段标记一起提交；重试确认文件已经改名后会补齐索引，不回写用户后来编辑的正文。进程锁释放后，队列 worker 会重新认领被中断的作业。

### 5.1 Capture 入库、自动分拣与标签同步实际做什么

1. **微信纯裸链接（无任何附言）→ 先速览后按需收进 `Inbox` 保真草稿**：
   - 路由到 `reading_bridge.start_reading_session` 只读提取正文并返回 3 条核心速览（不落盘、零污染）；用户随后回复「存一下 / 存库」时调用 `create_draft` 做保真可读性润色并落入网页端 `待整理 (Inbox)` 草稿箱。
2. **微信收集边界（草稿箱与正式知识库分离）**：
   - 微信端发链接+收集指令、PDF/Word/图片 OCR/语音/文字摘录均先经 `CaptureAgent` 执行**保真可读性润色 + 建目录大纲**（带 `_preserve_fidelity_polished_body` 防删减回退护栏，原件归档留底），暂存 `capture_drafts`（归属 `Inbox`，暂不建检索索引）。
3. **网页端审阅入库与 AI 自动分拣目录**：
   - 在网页端 `待整理 (Inbox)` 点击 **「存入知识库」**（或新建页点击 **「直接入库」**），`CaptureAgent._commit_claimed_draft` 在单次 `Summarizer.summarize(..., existing_folders=...)` 调用中同步产出标题、摘要、标签及**非 `Inbox` 目标专题目录**（优先匹配已有专题，无匹配则自动新建并注册到 `.hermes/knowledge_folders.json`，离线时走确定性兜底），落盘 `captures/<slug>.md` 并同步建立 `capture_metadata`、identity/section embedding 与 FTS5 索引。
   - 伴读助手与「专题输出」回答点击 **「存为笔记」** 时，`reading_bridge._commit_independent_note` 同样执行非 `Inbox` 专题自动归类，一步直存落库。
   - 网页端仅在存在独立 AI 提纯稿时展示 `[知识库整理稿 | 保真草稿]` 切换，不暴露未润色原始底稿。
4. **标签全链路同步与卡片标签联动**：
   - 在网页端原地修改文稿 `#标签` 时，`api/routes/captures.py` 在写回 Markdown frontmatter 的同一事务内同步刷新 `capture_metadata`、`capture_embeddings`（`identity` `index_text`）与 `capture_search_fts`，并由 `bridge/knowledge_search.py` 与 `bridge/library_view.py` 纳入标签检索。
   - 知识卡片（`garden_cards`）默认动态继承来源文稿标签（支持在卡片抽屉独立编辑覆盖并同步卡片向量文本），卡片页提供可搜索 `#标签` 浮层筛选。
5. **安全删除与引用解绑**：
   - `_garden_card_references` 与 `_garden_card_count` 均排除 `status = 'archived'` 的已归档卡片；`DELETE /api/knowledge/library/items/{kind}/{item_id}/permanent` 支持 `detach_references=true`（网页端用户确认后自动解绑活跃卡片的来源指针、完整保留卡片本体并清理文档与索引；未传参的裸 API 默认仍维持 `409` 防误删契约）。

### 5.2 Agent Result Envelope 的适用范围

- **Agent/工具入口**：`capture_bridge`、`garden_bridge`、`reading_bridge`、`research_bridge`、`answer_bridge`、`theme_bridge`、`review_bridge`、`canvas_bridge`、`librarian_bridge`、`rag_bridge` 的公开入口返回 `bridge/result_envelope.py` 定义的 envelope。
- **View / retrieval 入口**：`bridge/library_view.py` 返回列表/详情 view model，`rag_bridge.retrieve_knowledge_sources()` 返回检索 bundle；它们不是 agent 结果，不套 envelope。
- Runtime 的 envelope 适配器要求 10 个字段完全匹配；旧格式的 `json.dumps(payload)` 和顶层 `draft_id` 回退仍在，用于兼容历史工具，不得作为新工具的返回形状。

## 6. Topic / Folder 模型

当前产品里的“专题”就是文件夹，不是 `Theme View`，也不是 deferred 的 `Knowledge Area`。

- 用户词：**专题 / Topic**
- 代码字段：`folder_path`
- 卡片上的派生字段：`garden_cards.source_theme`（列名是历史名，值是专题）
- 注册表：`<vault>/.hermes/knowledge_folders.json`
- SQL 镜像：`capture_metadata.folder_path`

Theme View 是按主题聚合的高级视图/扫描结果，不是专题本身；它使用 `pending_questions`、`knowledge_edges` 和 capture 的 `theme_scanned_at`，不会创建独立主题表。

重命名必须走 `agents/folder_service.py:rename_folder()`（HTTP 端点的
`bridge/library_view.py:rename_topic()` 和 worker 都委托到它），一次更新：

1. `captures/*.md` frontmatter；
2. `capture_metadata.folder_path`；
3. `garden_cards.source_theme`；
4. `capture_drafts.capture_intent.folder_path`；
5. folder registry。

修复历史漂移：`scripts/repair_topics.py`（默认 dry-run）。

## 7. Dashboard 边界

- 用户侧 Dashboard 只有 Hermes Runtime 原生 Dashboard（默认 `127.0.0.1:9119`）。
- 本仓库旧的 Next.js 自定义 Dashboard（`dashboard/`，端口 3000）已于 2026-06-16 废弃、2026-11-18 删除；`npm run dev/build/start` 不再是本仓库入口。
- `api/routes/dashboard_read.py` 保留，它服务的是原生 Dashboard 的草稿、卡片详情、依赖和时间线读形状，不是已删除的 Next.js 项目。
- `api/routes/captures.py` 的 `GET /api/captures` 保留，它是服务 API；Runtime client 的部分 capture 详情/修改仍会用到。

## 8. 当前拆分状态（诚实版）

> 路由数、表数与测试数由脚本生成，以 `docs/INVENTORY.md` 和 `docs/CURRENT-STATE.md` 为唯一准绳，本节不再手写静态数字。

已完成：

- Knowledge Service 已提供完整 FastAPI 读写与流式接口（精确路由清单见 `docs/INVENTORY.md`）。
- HTTP 模式下，Runtime 把知识业务请求委托给 Service（`get_client()` / `call_custom_bridge`）。`open-local` 在 Runtime 主机上打开本地文件，`automation-boundaries` 报告 Runtime 自动化配置。`runtime-check` 在 HTTP 模式下只报告已配置的传输方式。探测 Service 连通性和依赖状态时，直接请求 Service 的 `GET /api/health` 并检查响应中的 `status`。
- Dashboard 的草稿列表/详情、卡片列表/详情与内联编辑（`GET/PATCH /api/garden/cards/{card_id}`、`PATCH /api/garden/drafts/{draft_id}`、`POST /api/garden/drafts/{draft_id}/revise`）、时间线（`object-events`）、依赖查询均已在 Service 实现并通过 HTTP 委托；Runtime 侧已接入进程级 `httpx.Client` 连接池与 `asyncio.to_thread` 卸载以消除主循环阻塞；纯 HTTP 模式只需 `HERMES_KNOWLEDGE_URL` + `HERMES_KNOWLEDGE_TOKEN`。
- 联网检索已按入口分流：微信端按三档分流（日常 8s 快答 + DeepSeek 托管极速联网），Web 专题工作台走瘦身研究管线并保留 `[K]`/`[W]` 证据面板。
- 知识卡片提炼提示词与接口已收敛为三要素易扫读格式（短标题 + 一句话结论 + 分点加粗 Markdown 正文）；Web Dashboard 三个核心页面（`资料伴读` / `知识卡片` / `专题输出`）已统一升级为去 AI 化的编辑部纸白视觉体系，支持宽幅画廊挑选、滑出阅读编辑抽屉与底部选题篮送入专题输出。
- HTTP 模式的 `selection-chat/stream` 已支持通过 SSE 实时转发服务端的 `answer_delta` 与研究 `progress` 事件（仅在对接尚未升级流式端点的旧服务时自动回退为单次阻塞调用）。
- `synthesize_garden` 已改走统一 `call_custom_bridge`；HTTP-only 模式下 `_knowledge_custom_root()` 不再直接 503。
- Topic 重命名统一到 `agents.folder_service.rename_folder()`，Markdown、SQL 镜像、卡片专题和 registry 一次提交；提供 `repair_topics.py`。
- 前端 `web/src/` 已将旧词“知识库 / 花园 / 主题页 / MOC”清零并统一收敛为“资料库 / 知识卡片 / 专题”。
- 2026-11-17 起 schema v4 已删除 `captures.embedding`、`captures.review_*` 和 garden v1 镜像列；复习调度只读 `review_items`，归档只读 `captures.archived_at`；卡片正文以 `garden_cards.payload_json.content_markdown` 为唯一真相（`content_markdown` 列仅为派生缓存），历史漂移用 `scripts/repair_garden_content.py --apply` 修复。

仍未完成（已知技术债，不是“设计如此”）：

- `open-local` 仍然只能是 local-only：它的语义是调用本机系统打开本地 Markdown 文件，因此仅该按钮依赖 `HERMES_KNOWLEDGE_DB` / `HERMES_KNOWLEDGE_VAULT`。
- Knowledge Dashboard 路由已从 `hermes_cli/web_server.py` 抽离到 `plugins/web_knowledge/routes.py`（`web_server.py` 只保留注册调用与兼容导出），但其内部仍保留 dev-only 本地回退分支（`_knowledge_custom_module` 与本地 SQL 写路径，仅在未配置 `HERMES_KNOWLEDGE_URL` 时触发；明细见 `docs/INVENTORY.md` 与 `hermes-agent-main/docs/fork-upstream.md`）。
- **local fallback 仅 dev-only，不是生产部署方案。** 不要把 `HERMES_KNOWLEDGE_LOCAL_ROOT` 当成部署开关。

新代码不要继续扩大这些例外。

## 9. 失败模式

| 现象 | 先检查 |
|---|---|
| Dashboard 知识页 503 | `HERMES_KNOWLEDGE_URL` 是否设置；`HERMES_KNOWLEDGE_TOKEN` 是否与服务 `HERMES_API_TOKEN` 一致 |
| Runtime 工具报 “not configured” | 是否只配了 URL 但工具仍走 local import；检查该工具是否使用 `call_custom_bridge` |
| 专题筛选不对 | `capture_metadata.folder_path` 是否过期；跑 `repair_topics.py --apply` |
| 卡片所属专题不对 | `garden_cards.source_theme` 是否过期；跑 `repair_topics.py --apply --fix-mismatched` |
| 主题候选为空 | `captures.theme_scanned_at`、`pending_questions` 是否有数据；先跑一次 `theme_scan` |
| 检索结果旧 | `capture_embeddings` 是否为空；重建索引后再试，旧 `captures.embedding` 已不存在 |
| 联网研究没有结果 | 看 `agent_runs` 的 research run 与 warnings；再查搜索/抓取后端和网络 |
| Git 视图报 “不是仓库” | 当前会话目录不是 Git 仓库；切到具体项目目录 |

## 10. 不要做

- 不要为了统一文案而全库重命名表 / 目录 / 函数。先写映射，再做兼容迁移。
- 不要新增第四套存储（例如再写一份 `topic.json`，或再造主题表）。
- 不要在 Runtime 里新增直接 SQL 写 Knowledge 的代码。
- 不要把 `Knowledge Map / Knowledge Area / Map Proposal` 当已实现功能；ADR 0005 仍是 deferred。
- 不要让 `HERMES_KNOWLEDGE_LOCAL_ROOT` 进入生产部署。
- **不要把新研究逻辑写回 `bridge/research` 兼容壳；只写 `agents/research`。**
- 不要把已删除的 Next.js `dashboard/` 恢复成产品入口；用户侧只维护原生 Dashboard。
