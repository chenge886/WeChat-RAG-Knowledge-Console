# 系统运行说明

## 1. 安装依赖

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 2. 启动系统

Windows 可以直接双击 `start_system.bat`，也可以在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

启动后访问：

```text
http://127.0.0.1:8000
```

## 3. 默认账号

| 角色 | 用户名 | 密码 |
|---|---|---|
| 管理员 | `admin` | `admin123` |
| 普通用户 | `user` | `user123` |

生产部署前建议覆盖默认密码和 `APP_SECRET_KEY`。本地演示可以直接启动后在页面配置系统参数。

## 4. 已实现功能

| 模块 | 功能 |
|---|---|
| 登录认证 | JWT 登录、管理员/普通用户角色区分 |
| 用户管理 | 新建用户、修改角色、启停账号、设置每日 Token 额度 |
| Token 管理 | 总消耗、每日消耗、用户排行、请求级明细 |
| 问答 | 多轮会话、MiniRAG 图增强检索、答案溯源、Token 记账，本地检索兜底 |
| 知识库 | Markdown 上传、本地目录导入、文档删除 |
| 实时爬取 | 管理员触发任务、查看进度、抓取正文生成 Markdown 并入库 |
| RAG 评测 | 创建数据集、维护问题、运行 mini/light/naive 对比评测 |
| 系统设置 | RAG 模式、LLM Provider、模型名、API Key、默认额度 |
| 状态监控 | 文档数、运行任务数、用户数、总 Token |

## 5. 微信爬取凭证

实时爬取任务当前只支持真实微信凭证模式：

1. 登录 `https://mp.weixin.qq.com/`。
2. 打开浏览器开发者工具 `F12`，进入 `Network` / `网络` 面板。
3. 在素材、文章或群发相关页面刷新、搜索公众号或翻页。
4. 找到 `searchbiz` 或 `appmsg` 请求。
5. 复制请求 URL 中的 `token=...` 参数作为 `Token`。
6. 复制 Request Headers 中的 `Cookie` 作为 `Cookie`。
7. 可选：打开公众号文章并观察 `getappmsgext` 请求，复制其中的 `appmsg_token`，用于读取阅读量、点赞数、在看数。

未填写 `Token` / `Cookie` 时任务会失败并提示补充凭证，不会生成本地演示文章。

## 6. LLM 模式

默认使用 `local` Provider，不调用外部模型。服务启动后可在“系统设置”切换到 `siliconflow` 或 `zhipu`，并填写对应 API Key。调用失败时系统会自动回退到本地回答。

## 7. MiniRAG 说明

后端的 MiniRAG 适配层位于 `backend/app/rag_service.py`，负责：

| 能力 | 说明 |
|---|---|
| 文档入库 | Markdown 导入或爬取完成后调用 MiniRAG 写入索引 |
| 检索模式 | 管理员选择 `mini` / `light` / `naive` 后传入 `QueryParam(mode=...)` |
| 存储目录 | `knowledge_base/<知识库名>/minirag_workspace/` |
| 兜底机制 | MiniRAG 初始化或查询失败时回退到 SQLite 本地检索 |

## 8. 数据位置

| 数据 | 路径 |
|---|---|
| SQLite 数据库 | `data/app.db` |
| Markdown 知识库 | `knowledge_base/<知识库名>/markdown/` |
| 架构说明 | `docs/system-architecture.md` |
| RAG 评测说明 | `docs/rag-evaluation-guide.md` |
