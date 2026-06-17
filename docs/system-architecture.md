# 微信公众号知识问答系统架构说明

本文档描述当前代码实现，不再保留早期规划中的 React/Vue、Redis、Celery、WebSocket/SSE、PostgreSQL 等未落地组件。

## 1. 当前技术栈

| 层次 | 当前实现 |
|---|---|
| 前端 | `frontend/index.html`、`frontend/app.js`、`frontend/styles.css` 静态页面 |
| 后端 | FastAPI，入口为 `backend.app.main:app` |
| 数据库 | SQLite，默认路径 `data/app.db` |
| 认证 | JWT + `admin` / `user` 角色权限 |
| 知识库文件 | `knowledge_base/<知识库名>/markdown/` |
| MiniRAG 工作区 | `knowledge_base/<知识库名>/minirag_workspace/` |
| 爬虫任务 | 后台线程执行，状态写入 SQLite `tasks` 表，事件保存在进程内存 |
| LLM Provider | `local`、`siliconflow`、`zhipu` |

## 2. 系统结构

```mermaid
flowchart LR
    U["用户 / 管理员"] --> FE["静态前端"]
    FE --> API["FastAPI 路由层"]

    API --> AUTH["Auth / RBAC"]
    API --> CHAT["ChatService"]
    API --> KB["KnowledgeService"]
    API --> CRAWL["CrawlService"]
    API --> EVAL["EvalService"]
    API --> SETTINGS["SettingsService"]
    API --> TOKEN["TokenService"]

    AUTH --> DB["SQLite"]
    CHAT --> KB
    CHAT --> TOKEN
    CHAT --> LLM["LLMService"]
    CHAT --> DB
    KB --> RAG["MiniRAGService"]
    KB --> FILES["knowledge_base/<kb>/markdown"]
    KB --> DB
    CRAWL --> WX["微信公众平台接口"]
    CRAWL --> KB
    CRAWL --> DB
    EVAL --> KB
    EVAL --> CHAT
    EVAL --> DB
    SETTINGS --> DB
    TOKEN --> DB
    RAG --> RAGFILES["knowledge_base/<kb>/minirag_workspace"]
    LLM --> REMOTE["硅基流动 / 智谱 AI"]
```

## 3. FastAPI 路由

当前 `backend/app/main.py` 注册了以下路由模块：

| 模块 | 主要接口 |
|---|---|
| `auth.py` | `/api/auth/login`、`/api/me` |
| `knowledge.py` | `/api/knowledge-bases`、`/api/admin/knowledge-bases` |
| `documents.py` | `/api/documents`、上传、导入本地 Markdown、删除文档 |
| `chat.py` | `/api/chat` |
| `conversations.py` | 会话列表、消息列表、删除会话、管理员会话查看 |
| `tasks.py` | 创建爬虫任务、任务列表、任务事件、取消任务 |
| `eval.py` | 评测数据集、问题、运行记录和评测结果 |
| `settings.py` | 读取设置、管理员更新设置 |
| `users.py` | 用户管理、知识库授权 |
| `token_usage.py` | Token 用量统计 |
| `status.py` | 系统状态、MiniRAG 状态、LLM 状态 |
| `frontend.py` | 返回静态前端页面 |

## 4. 数据模型

当前 SQLite 初始化逻辑位于 `backend/app/db/bootstrap.py`，核心表包括：

| 表 | 用途 |
|---|---|
| `users` | 用户、角色、状态、每日 Token 额度 |
| `settings` | RAG 模式、LLM Provider、模型名、API Key、默认额度 |
| `knowledge_bases` | 多知识库配置 |
| `user_knowledge_bases` | 普通用户可访问的知识库 |
| `documents` | 文档元数据、正文内容、文件路径 |
| `conversations` / `messages` | 会话和消息历史 |
| `token_usage_logs` | 请求级 Token 用量和额度拦截记录 |
| `tasks` | 爬虫任务状态、参数、进度、结果 |
| `eval_datasets` / `eval_questions` / `eval_runs` / `eval_run_items` | RAG 评测数据与结果 |

当前没有独立的 `user_quotas` 或 `token_usage_daily` 表；每日额度统计由 `token_usage_logs` 按日期聚合得到。

## 5. 问答流程

1. 前端调用 `/api/chat`，携带问题、会话 ID 和知识库 ID。
2. `current_user` 校验 JWT，并确认用户只能访问授权知识库。
3. `ChatService` 检查远程 LLM 是否需要计费；如果配置了远程 Provider 且今日额度不足，直接返回 429。
4. 系统创建或继续会话，并写入用户消息。
5. `KnowledgeService.search_documents()` 先从 SQLite 文档中做本地召回和重排，生成可展示溯源。
6. `MiniRAGService.query()` 按 `mini` / `light` / `naive` 模式尝试图增强检索。
7. 如果远程 LLM 可用，调用硅基流动或智谱；否则使用本地摘要函数兜底。
8. 系统保存助手消息、来源列表和 Token 用量，返回答案、溯源、额度快照和知识库信息。

## 6. 知识库与 MiniRAG

管理员可以创建多个知识库。每个知识库拥有独立目录：

```text
knowledge_base/
└── <知识库名>/
    ├── markdown/
    └── minirag_workspace/
```

文档来源包括 Markdown 上传、本地 Markdown 导入和公众号爬取。系统会从 Markdown 中解析标题、发布时间和原文链接，并用规范化 URL 或文档哈希识别重复文章。

MiniRAG 初始化或查询失败时，系统会回退到 SQLite 本地检索，保证问答流程仍可用。

## 7. 爬虫任务

当前爬虫任务由 `CrawlService` 创建后台线程执行，不依赖 Redis 或 Celery。

任务流程：

1. 管理员填写公众号名称、页码范围、最大文章数、微信 `Token`、`Cookie` 和可选 `appmsg_token`。
2. 后端调用微信公众平台接口搜索公众号并分页获取文章 URL。
3. 后端逐篇抓取文章 HTML，提取正文并转换为 Markdown。
4. Markdown 写入目标知识库目录，并登记到 `documents` 表。
5. 任务结束前批量写入 MiniRAG 索引。
6. 任务进度和最终结果写入 `tasks` 表；最近事件保存在进程内存中，通过 `/api/admin/tasks/{task_id}/events` 查询。

未填写 `Token` 和 `Cookie` 时，当前实现会直接失败并提示补充凭证，不会自动使用本地演示数据。

## 8. RAG 评测

评测功能位于 `backend/app/services/eval_service.py` 和 `backend/app/routers/eval.py`。管理员可以：

1. 创建评测数据集并绑定知识库。
2. 从知识库文档生成候选问题。
3. 维护问题、参考答案和期望来源文档。
4. 创建评测运行，对 `mini`、`light`、`naive` 模式进行对比。
5. 查看每题检索结果、答案、指标、延迟和汇总结果。

详细评分说明见 `docs/rag-evaluation-guide.md` 和 `docs/rag-evaluation-criteria.md`。

## 9. 运行时数据与安全

- `data/` 保存 SQLite 数据库，属于运行时数据。
- `knowledge_base/` 保存真实 Markdown、MiniRAG 索引和图/向量文件，属于运行时数据。
- 微信 Cookie、Token、appmsg_token 和 LLM API Key 不应提交到仓库。
- 公开部署前应设置 `APP_SECRET_KEY`、`DEFAULT_ADMIN_PASSWORD` 和 `DEFAULT_USER_PASSWORD`。
