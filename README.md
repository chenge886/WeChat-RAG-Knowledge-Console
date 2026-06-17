# WeChat RAG Knowledge Console

面向微信公众号文章的采集、知识库管理和带溯源问答系统。系统把公众号文章转换为 Markdown 文档，写入多知识库，并结合 MiniRAG 图增强检索与可切换 LLM Provider，为普通用户提供问答入口，为管理员提供用户、额度、Token 消耗、RAG 评测、爬虫任务和系统状态管理。

<p align="center">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-backend-0f766e?style=for-the-badge">
  <img alt="MiniRAG" src="https://img.shields.io/badge/MiniRAG-retrieval-b7791f?style=for-the-badge">
  <img alt="SQLite" src="https://img.shields.io/badge/SQLite-local%20storage-1f2937?style=for-the-badge">
  <img alt="License" src="https://img.shields.io/badge/License-MIT-111827?style=for-the-badge">
</p>

<p align="center">
  <img src="docs/screenshots/chat.png" alt="知识库问答界面" width="88%">
</p>

> 增强检索能力基于 [HKUDS/MiniRAG](https://github.com/HKUDS/MiniRAG)。本项目仅做业务系统集成与适配，MiniRAG 的源码、论文和许可请以其官方仓库为准。

## 界面预览

以下截图使用公开版示例数据生成，不包含真实 Cookie、Token、API Key、SQLite 数据库或知识库正文。

| 登录入口 | 实时爬取 | 系统设置 |
|---|---|---|
| ![登录入口](docs/screenshots/login.png) | ![实时爬取](docs/screenshots/crawler.png) | ![系统设置](docs/screenshots/settings.png) |

## 核心功能

- 角色权限：JWT 登录，管理员/普通用户 RBAC 权限区分。
- 多知识库：管理员创建知识库、上传 Markdown、导入本地文档，并配置用户可访问的知识库。
- 知识库问答：普通用户在授权知识库内提问，系统返回答案、引用来源和会话历史。
- MiniRAG 检索：支持 `mini` / `light` / `naive` 检索模式切换，结合图增强检索和本地兜底检索。
- LLM 接入：支持 `local`、硅基流动、智谱 AI，API Key 通过系统设置页面保存。
- 实时爬取：管理员填写微信公众号后台凭证后，系统获取文章链接、抓取正文、生成 Markdown 并入库。
- RAG 评测：管理员可创建评测数据集、维护参考答案，并对不同 RAG 模式进行对比。

## 快速开始

### 1. 安装依赖

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. 启动服务

Windows 可直接运行：

```powershell
.\start_system.bat
```

也可以手动启动：

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

### 3. 打开页面

访问：

```text
http://127.0.0.1:8000
```

默认账号：

| 角色 | 用户名 | 密码 |
|---|---|---|
| 管理员 | `admin` | `admin123` |
| 普通用户 | `user` | `user123` |

服务启动后，管理员可在页面里的“系统设置”配置 RAG 模式、LLM Provider、模型名、API Key 和默认额度；不需要在启动前手动写环境变量。公开部署前建议通过环境变量覆盖 `APP_SECRET_KEY` 和默认账号密码。

## 微信公众号凭证获取

实时爬取需要微信公众号后台的 `Token` 和 `Cookie`：

1. 登录 [微信公众平台](https://mp.weixin.qq.com/)。
2. 打开浏览器开发者工具 `F12`，进入 `Network` / `网络` 面板。
3. 在公众号后台的素材、文章或群发相关页面刷新、搜索公众号或翻页。
4. 找到 `searchbiz` 或 `appmsg` 请求。
5. `token` 来自请求 URL 里的 `token=...` 参数。
6. `cookie` 来自该请求的 Request Headers 里的 `Cookie`。
7. `appmsg_token` 是可选项，只用于尝试读取阅读量、点赞数、在看数；打开一篇公众号文章并观察 `getappmsgext` 请求即可找到。

这些凭证有时效性，只建议在页面表单中临时填写，不要写入源码、文档或提交到仓库。

## 项目结构

```text
.
├── backend/              # FastAPI 后端，包含路由、服务层、数据库初始化和 MiniRAG 适配
├── frontend/             # 静态前端页面、样式和交互脚本
├── legacy_spider/        # 保留的原始爬虫脚本，凭证从环境变量读取
├── docs/                 # 架构说明、运行说明、RAG 评测说明和 UML 图
├── data/                 # 运行时数据库目录，公开仓库只保留占位文件
├── knowledge_base/       # 运行时知识库目录，公开仓库只保留占位文件
├── requirements.txt      # Python 依赖
└── start_system.bat      # Windows 一键启动脚本
```

## 使用说明

### 登录与权限

- 管理员可以管理知识库、用户、Token 额度、系统设置、RAG 评测、爬虫任务和状态监控。
- 普通用户只能访问问答页面和自己的会话历史。
- 初始账号默认为 `admin/admin123` 和 `user/user123`；生产部署前请修改默认密码和 `APP_SECRET_KEY`。

### 知识库管理

1. 管理员进入“知识库管理”。
2. 创建一个或多个知识库。
3. 上传 Markdown 文件，或点击导入本地 Markdown。
4. 在“用户管理”中给用户勾选可使用的知识库。

系统会把文档写入 `knowledge_base/<知识库名>/markdown/`，并尝试同步写入 `knowledge_base/<知识库名>/minirag_workspace/`。重复文章会按规范化后的 URL 或文档哈希识别，避免重复入库。

### 知识库问答

1. 用户选择自己有权限的知识库。
2. 输入问题并发送。
3. 后端先检索相关文章，再调用 MiniRAG 和 LLM 生成答案。
4. 前端展示回答、引用来源、Token 用量和会话历史。

当远程 LLM 未配置或调用失败时，系统会回退到本地摘要回答；当 MiniRAG 不可用时，会回退到 SQLite 本地检索，保证演示流程可用。

### RAG 评测

RAG 评价体系的测试集创建、问题标注、指标解释和评分流程见 [docs/rag-evaluation-guide.md](docs/rag-evaluation-guide.md)。

## 数据与安全

- `data/`、`knowledge_base/` 默认加入 `.gitignore`，公开仓库只保留 `.gitkeep`。
- 不要提交真实爬虫结果、SQLite 数据库、MiniRAG 索引、微信 Cookie、Token、appmsg_token、LLM API Key。
- API Key 存在本地 SQLite 的 `settings` 表中，前端再次打开时只显示“已保存”，不会回显明文。
- 本仓库是脱敏公开版，不包含真实知识库正文、历史会话或本地运行数据库。

## 依赖说明

项目直接依赖见 `requirements.txt`。其中 MiniRAG 通过官方 GitHub 安装：

```text
git+https://github.com/HKUDS/MiniRAG.git
```

如果安装 MiniRAG 相关依赖耗时较长，可以先确认 Python 版本和网络环境，再重新执行 `pip install -r requirements.txt`。

## 许可证

本项目使用 MIT License 开源，详见 [LICENSE](LICENSE)。
