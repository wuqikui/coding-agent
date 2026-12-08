# AI Coding Agent

简体中文 · [English](README.en.md)

面向个人和团队的代码生成与构建工作台。可以用内置演示模式体验项目生成，也可以连接云端 API 或自托管的内网模型。三种模式共用同一套生成、写盘、构建和修复流程。

- **演示**使用内置模板，无需模型权重、API Key 或 GPU。
- **个人联网**由管理员开启云端连接，支持 DeepSeek、阿里云百炼、火山方舟预设及允许列表内的 OpenAI 兼容服务。
- **企业内网**默认关闭云端连接，可接入本机或内网推理服务。网络出口由部署环境限制。

---

## 目录

- [一、它能做什么](#一它能做什么)
- [二、系统架构](#二系统架构)
- [三、技术栈](#三技术栈)
- [四、目录结构](#四目录结构)
- [五、快速开始（三种部署路径）](#五快速开始三种部署路径)
- [六、首次运行向导](#六首次运行向导)
- [七、操作指南](#七操作指南)
- [八、API 一览](#八api-一览)
- [九、角色与权限（RBAC）](#九角色与权限rbac)
- [十、配置说明（.env）](#十配置说明env)
- [十一、工程循环、沙箱与危险命令](#十一工程循环沙箱与危险命令)
- [十二、测试](#十二测试)
- [十三、管理员文档](#十三管理员文档)
- [十四、当前能力边界](#十四当前能力边界)
- [十五、常见问题（FAQ）](#十五常见问题faq)
- [十六、安全须知](#十六安全须知)

---

## 一、它能做什么

### 核心能力

1. **多用户协作**：JWT 登录 + 三角色 RBAC（`admin` / `dev` / `readonly`），预留 LDAP/AD 域控对接；模型调用及主要管理、工具操作写入 **SHA-256 哈希链审计日志**，可校验记录完整性。
2. **全栈项目生成**：输入自然语言需求，Agent 经 8 节点管线（规划→检索→探索→架构→生成→写盘→构建→收尾）产出 **CMake + C++ / FastAPI(Python) / React(TypeScript)** 全栈项目。
3. **强制工程循环（N≥5 轮）**：真实调用编译器构建 → 解析 gcc/clang/cmake/linker/MSVC 错误 → 规则自动修复（补 include、补 `std::`、补分号等）→ 重新编译，直到通过或耗尽轮次；规则修复之外再附 1 轮 LLM 兜底修复（构建失败后最多触发一次模型修复，再运行工程循环）。
4. **四通道隔离知识库**：业务（business）/ 代码（code）/ 构建运维（buildops）/ 数据接口（dataapi）四个独立向量集合，禁止跨库混检。
5. **代码风格保真**：从知识库 code 通道提取团队既有风格（缩进、命名、注释语言、行宽、花括号、分号、docstring），生成代码写盘前做一致性检查与最小化安全重写；无样本时回退语言社区默认（PEP8 / Google C++ Style 等）。
6. **模型网关**：支持内网和云端 OpenAI 兼容连接、已有的 vLLM / llama.cpp 推理代理及演示后端，提供 SSE 流式输出、显存配置推荐和并发限流。
7. **沙箱工具集**：文件读写、目录列举、全局搜索（文件名 + 内容 grep）、shell、git diff、跑测试、lint 共 8 个工具，全部带 RBAC；危险命令三级分类（block 恒拒 / warn 二次确认 / safe 放行）。
8. **模型连接与离线导入**：可选云端、内网和演示连接。维护开关控制资源下载接口，导入使用 SHA-256 校验。内网部署的网络隔离由部署环境负责。
9. **首启向导**：8 步引导（GPU 检测 → 模型推荐 → 权重导入 → 知识库导入 → 建索引 → 创建管理员 → 员工开户 → 完成），状态持久化、失败可从任意步骤重试。
10. **无 GPU 也能体验**：内置 `mock` 推理后端，零网络、零模型依赖即可启动全系统，用于功能演示与测试。

### 编程语言支持（分层说明）

| 层次 | 支持范围 | 说明 |
|---|---|---|
| 代码生成 | 通用语言（模型会写即可） | Python、C/C++、Go、Rust、Java、JavaScript/TypeScript 等 |
| 风格保真 | Python、C++、JavaScript、TypeScript、Go、Rust、Java 共 7 种有显式画像 | 未知语言回退默认；有知识库样本时以样本为准 |
| 强制编译修复闭环 | **C/C++（CMake / Make）+ Python（py_compile → 导入冒烟 → pytest 三段编译）+ npm 前端** | Python 支持补冒号/TabError/缺依赖写 requirements.txt 三条自动修复规则；Cargo(Rust) 可识别工程类型但错误修复规则未实现 |

> 沙箱镜像本身预装了 gcc/g++/cmake/clang/clang-tidy/cppcheck、Python3、Node.js、Go 工具链。

---

## 二、系统架构

```
┌──────────────────────────────────────────────────────────────────┐
│                         用户浏览器                         │
│            React 18 + TypeScript + Vite + AntD 5                 │
│   Login │ Chat(SSE 流式) │ Admin(用户/知识库/模型/维护/审计)      │
└──────────────────────────────┬───────────────────────────────────┘
                               │ HTTP / SSE（nginx 反向代理 /api/）
┌──────────────────────────────▼───────────────────────────────────┐
│                        backend（FastAPI）                         │
│  鉴权 RBAC │ 模型网关 │ 知识库 API │ 工具 API │ 向导 │ 审计        │
│                                                                  │
│  ┌─────────────────── Coding Agent 生成管线 ──────────────────┐  │
│  │ planner → retriever → explorer → architect → generator    │  │
│  │                                → writer → runner  ⇄ gen   │  │
│  │ explorer: agentic symbols/grep/glob/read 迭代探索          │  │
│  │   （符号图谱导航搜 + KB/工作区语料，最多 4 轮，降级安全） │  │
│  │                                   ↓ 完成或停止修复           │  │
│  │                                   finalizer               │  │
│  │ （langgraph 不可用时自动降级为内置 FallbackGraph）          │  │
│  └───────────────┬───────────────────────────┬───────────────┘  │
│                  │                            │                  │
│        ┌─────────▼─────────┐        ┌─────────▼─────────┐        │
│        │ 四通道知识库       │        │ 沙箱 + 工程循环    │        │
│        │ Chroma 向量       │        │ process/docker/   │        │
│        │ + SQLite 符号图谱 │        │ rootless 三模式    │        │
│        │ (符号优先/向量兜底)│       │ 危险命令拦截       │        │
│        └───────────────────┘        └─────────┬─────────┘        │
│  SQLite(用户/会话) + 哈希链审计 JSONL        │ 真实编译执行       │
└──────────────────────────────────┬───────────┘                  │
                                   │ OpenAI 兼容协议               │
                   演示模板 / 云端模型 / 内网推理服务
                 内网可经独立 inference 代理接入 vLLM 或 llama.cpp
```

**四项 Compose 服务**（见 [部署配置](docker-compose.yml)）：

| 服务 | 端口（默认） | 作用 |
|---|---|---|
| frontend | 3000 | nginx 托管 React 构建产物，反向代理 `/api/` 到后端 |
| backend | 8000 | FastAPI 主服务（REST + SSE） |
| inference | 8001 | 推理网关（vLLM / llama.cpp / mock） |
| sandbox | — | 用户代码编译/运行环境（Ubuntu 22.04 多工具链，降权运行） |

---

## 三、技术栈

**后端**

- Python 3.11+ · FastAPI · uvicorn · SSE（sse-starlette）
- SQLAlchemy 2 + aiosqlite（用户/会话）· SQLite（代码符号图谱）
- ChromaDB（向量库，chromadb 未安装时自动降级为内存兜底）· sentence-transformers（本地 embedding，禁用 Chroma 默认联网 embedding）
- langgraph（可选，不可用时自动降级为内置 FallbackGraph）· langchain-core
- python-jose（JWT）· passlib/bcrypt · ldap3（LDAP/AD 预留）
- httpx（推理网关 / 模型导入）

**前端**

- React 18 · TypeScript 5 · Vite 5 · Ant Design 5 · Zustand
- Monaco Editor · xterm 终端 · react-diff-viewer · eventsource-parser（SSE）
- 构建产物由 nginx 1.27 托管

**基础设施**

- Docker Compose v2 · NVIDIA Container Toolkit（GPU 直通）
- 离线镜像 tar 导入导出 · Makefile 统一入口

---

## 四、目录结构

```
local_agent/
├── backend/                  # FastAPI 后端
│   ├── app/
│   │   ├── main.py           # 应用入口（8 个 router 聚合）
│   │   ├── config.py         # 全部配置（.env 驱动）
│   │   ├── init_wizard.py    # 首次运行向导（CLI）
│   │   ├── agent/            # Coding Agent
│   │   │   ├── graph.py      # 7 节点图 + FallbackGraph 降级
│   │   │   ├── build_loop.py # 工程循环：编译→解析→修复（N≥5）
│   │   │   ├── style.py      # 代码风格画像/检测/重写
│   │   │   ├── workspace.py  # 项目工作区
│   │   │   ├── api.py        # /api/agent/* 路由
│   │   │   └── nodes/        # planner/retriever/architect/generator/writer/runner/finalizer
│   │   ├── api/              # auth/gateway/knowledge/admin/tools/wizard/health 路由
│   │   ├── auth/             # JWT、本地账户、LDAP、RBAC
│   │   ├── gateway/          # 模型网关 + vllm/llama_cpp/mock 适配器 + 显存/限流
│   │   ├── knowledge/        # 四通道管理器/向量库/符号图谱/分类器/本地 embedder
│   │   ├── maintenance/      # 出口守卫 + sha256 离线导入器
│   │   ├── sandbox/          # 沙箱运行器 + 危险命令检测器
│   │   ├── audit/            # 哈希链审计日志 + 校验器
│   │   └── models/           # SQLAlchemy 异步引擎
│   ├── scripts/
│   │   └── verify_audit_chain.py   # 审计哈希链完整性校验工具
│   ├── tests/                # pytest 测试集（含验收测试）
│   ├── Dockerfile
│   └── requirements.txt
├── frontend/                 # React 前端
│   ├── src/
│   │   ├── pages/            # Login / Chat / Admin
│   │   ├── components/       # CodeEditor / FileTree / TaskBoard / Terminal
│   │   ├── layouts/ store/ api/
│   └── Dockerfile · nginx.conf · vite.config.ts
├── inference/                # 推理网关容器（vLLM/llama.cpp 反代 + mock）
├── tools/sandbox/            # 沙箱镜像（多语言工具链）
├── deploy/                   # 离线部署脚本
│   ├── offline-build.sh      # 有网维护机：build + save 镜像 tar
│   ├── offline-load.sh       # 内网机：load 镜像
│   └── airgap-verify.sh      # 断网验证
├── docs/admin/               # 管理员文档（5 篇）
├── docker-compose.yml
├── Makefile
└── .env.example
```

---

## 五、快速开始（三种部署路径）

### 路径 A：Docker Compose 一键部署（内网机能访问内部镜像源 / 已 load 镜像时）

**前置条件**

- Docker Engine 24+ 与 Docker Compose v2
- Compose 的 inference 服务声明了 NVIDIA GPU。演示或接入已有推理服务时，只启动 frontend 与 backend
- 已通过离线方式获得镜像（见路径 B），或内网有镜像仓库

```bash
# 1. 准备配置
cp .env.example .env
#    编辑 .env：至少修改 JWT_SECRET、INFERENCE_BACKEND、MODEL_NAME/MODEL_PATH、SANDBOX_MODE

# 2. 启动全部服务
docker compose up -d --build frontend backend

# 3. 查看状态与日志
docker compose ps
make logs          # 实时全部日志

# 4. 首次运行向导（GPU 检测/导模/建库/建管理员）
docker compose exec backend python -m app.init_wizard --step create_admin
docker compose exec backend cat /app/data/admin.initial-creds.txt

# 5. 打开浏览器
#    前端：http://<部署机IP>:3000
#    后端 API 文档（Swagger）：http://<部署机IP>:8000/docs
```

停止 / 清理：

```bash
make down          # 停止（保留数据卷）
make clean         # 停止并删除数据卷（谨慎！知识库/用户/审计全部清除）
```

### 路径 B：纯离线（airgap）部署 —— 推荐的生产路径

在**有网的维护机**与**内网部署机**之间用移动介质搬运：

```bash
# ① 有网维护机：构建并导出 4 个镜像 tar
COMPOSE_PROJECT_NAME=intranet-coding-agent bash deploy/offline-build.sh
#    产物：deploy/images/*.tar（frontend/backend/inference/sandbox）

# ② 将整个项目目录（含 deploy/、docker-compose.yml、.env.example）拷入内网机

# ③ 内网部署机：加载镜像
bash deploy/offline-load.sh

# ④ 配置并启动
cp .env.example .env      # 填写 GPU/模型/知识库路径
COMPOSE_PROJECT_NAME=intranet-coding-agent docker compose up -d --no-build frontend backend
docker compose exec backend python -m app.init_wizard

# ⑤ 断网自检（确认无任何公网请求）
bash deploy/airgap-verify.sh
```

离线启动前请准备镜像、权重与依赖。需要仓库自带的 GPU 推理服务时，再启动 inference 并核对模型配置。管理员在维护窗口期临时开启出网模式后导入（也可直接将权重复制到 `MODEL_REPO_PATH`），详见 [管理员文档 01](docs/admin/01-temporary-egress-model-import.md)。

### 路径 C：本机开发模式（调试用，无需 Docker）

**后端**（推荐 Python 3.11）：

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux: source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example .env            # PowerShell 使用 Copy-Item ../.env.example .env
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
# 也可直接：make dev-backend
```

**前端**（Node.js 20+）：

```bash
cd frontend
npm install
npm run dev          # http://localhost:3000，热重载；也可 make dev-frontend
```

> 开发模式下保持 `INFERENCE_BACKEND=mock` 即可在没有 GPU、没有模型权重的情况下跑通完整业务流程。

---

### 个人联网体验

复制 `.env.example` 后，设 `ALLOW_CLOUD_INFERENCE=true`、`HOST_BIND_ADDRESS=127.0.0.1` 和一个随机的 `JWT_SECRET`。个人模式只需启动网页和后端。

```bash
docker compose up -d --build frontend backend
docker compose exec backend python -m app.init_wizard --step create_admin
docker compose exec backend cat /app/data/admin.initial-creds.txt
```

访问 `http://localhost:3000`，使用初始化账号登录，通过「配置模型」选择 DeepSeek、阿里云百炼或火山方舟。填写供应商给出的模型名或接入点 ID 和 API Key，测试成功后保存。自定义云服务需由部署者在 `CLOUD_MODEL_ALLOWED_HOSTS` 中允许其 HTTPS 域名。也可以先选演示模式，直接体验项目生成和构建。

### 内网使用

保持 `ALLOW_CLOUD_INFERENCE=false`。在同一个模型连接页面选择内网模型，填写已有的 OpenAI 兼容推理地址，如 `http://192.168.1.20:8000/v1`。内网域名由部署者通过 `INFERENCE_BASE_URL` 指定。既有 vLLM、llama.cpp 和 mock 环境配置仍会作为初始连接。部署级断网由客户网络或防火墙控制。页面和编辑器资源跟随前端产物部署。

模型连接保存到后端数据目录的 `model-connection.json`，优先于启动时的环境默认值。该文件可能包含服务端凭据，应控制目录和备份的访问权限。网页只显示密钥是否配置。切换连接后，已开始的任务继续使用原连接，新任务使用新连接。

开启模型连接的部署仍沿用原执行器。`process` 模式用于可信本机调试，共享部署需给生成代码提供独立执行权限。配置页「测试连接」会实际调用所选模型。服务自动就绪检查在新连接模式中只验证配置，账号和模型可用性通过手动测试确认。

## 六、首次运行向导

向导 8 个步骤，每步独立保存状态到 `data/wizard.json`，**失败可从任意步骤重试**：

| 序号 | 步骤 | 内容 |
|---|---|---|
| 1 | gpu_detect | 检测 GPU 数量与显存（无 nvidia-smi 时按 0 卡处理，可继续用 mock） |
| 2 | recommend_model | 依据显存推荐模型尺寸与量化档位（复用网关显存策略） |
| 3 | import_weights | 扫描 `MODEL_REPO_PATH` 下已有权重并注册 |
| 4 | import_kb | 导入已有文档并自动分类到四通道 |
| 5 | build_index | 建立向量索引 + 代码符号索引 |
| 6 | create_admin | 创建管理员账户（已存在则跳过） |
| 7 | open_users | 员工开户（提示管理员后续在管理页逐个办理） |
| 8 | done | 完成 |

三种使用方式：

```bash
make init                                  # 容器内交互式跑全部步骤
cd backend && python -m app.init_wizard            # 本机直接运行
cd backend && python -m app.init_wizard --step build_index   # 从指定步骤重试
cd backend && python -m app.init_wizard --reset             # 重置向导状态
```

也可通过 API 操作（首启允许匿名；重置必须 admin）：

- `GET  /api/wizard/state` 查询进度
- `POST /api/wizard/run` 执行步骤
- `POST /api/wizard/reset` 重置（仅 admin）

---

## 七、操作指南

### 7.1 登录与日常使用

1. 浏览器访问前端 `http://<部署机IP>:3000`，使用管理员或 dev 账户登录。
2. 进入 **Chat 页**，用自然语言描述需求，例如：
   > "生成一个计算器全栈示例：C++ 计算内核用 CMake 构建，FastAPI 提供 HTTP 接口，React 做前端页面。"
3. Agent 以 SSE 流式推送每个节点的进展（规划 / 检索 / 架构 / 生成 / 编译修复 / 收尾）。
4. 生成结束后可在右侧 **FileTree** 浏览文件树、**CodeEditor** 查看文件内容、**Terminal** 查看构建日志。
5. 项目文件持久化在后端工作区（`data/workspace/<project_id>/`，Docker 部署时为 `workspace-data` 卷）。

### 7.2 知识库入库（管理员 / dev）

- 界面：**Admin 页 → 知识库**，选择通道后上传文档。
- API：`POST /api/knowledge/ingest`，body 中指定 `channel`（`business` / `code` / `buildops` / `dataapi`），开启 `auto_classify` 时系统自动判别文档归属通道。
- **建议**：把团队既有代码放入 **code 通道**——系统会建立符号图谱并提取风格画像，后续生成代码自动贴合团队风格。
- 四个独立向量集合，任何跨通道检索请求都会被拒绝（返回"禁止跨库混检"错误）。

### 7.3 用户管理（管理员）

- `POST /api/auth/users` 开户、`GET /api/auth/users` 列表、`DELETE /api/auth/users/{id}` 停用/删除。
- 角色：`admin`（全权）、`dev`（可生成/可写）、`readonly`（只读，禁用 shell 等写操作）。
- 对接域控：在 `.env` 设 `AUTH_MODE=ldap` 或 `ad` 并填写 LDAP 连接信息（接口已预留，实际域控联调需在部署环境验证）。

### 7.4 临时出网与模型导入（管理员）

1. `POST /api/admin/maintenance` 临时开启维护模式（出网守卫放行）。
2. `POST /api/admin/import-model` 提交资源 URL + **期望 sha256**，系统流式下载、边下边算哈希，校验失败自动删除并写审计，成功则入内网模型库/包仓库。
3. 导入完成后立即关闭维护模式，关闭下载入口。
4. 全程操作可在 `GET /api/admin/audit` 审计页追溯。

### 7.5 审计与合规

- 审计日志：JSONL 追加写（`data/audit/audit.jsonl`），每条含前一条哈希，形成 SHA-256 哈希链。
- 完整性校验：

```bash
python backend/scripts/verify_audit_chain.py
# 或在容器内：docker compose exec backend python scripts/verify_audit_chain.py
```

- 系统就绪探针 `GET /api/ready` 会同步检查审计链完整性。

---

## 八、API 一览

后端 Swagger 交互式文档：`http://<部署机IP>:8000/docs`。主要端点（共 35+）：

| 模块 | 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|---|
| 健康 | GET | `/api/health` `/api/ready` | 匿名 | 存活探针 / 就绪探针（含审计链检查） |
| 鉴权 | POST | `/api/auth/login` | 匿名 | 登录获取 JWT |
| 鉴权 | GET | `/api/auth/me` | 登录用户 | 当前用户信息 |
| 鉴权 | POST/GET/DELETE | `/api/auth/users[...]` | admin | 用户增删查 |
| 网关 | GET | `/api/gateway/models` `/health` `/recommend` | 登录用户 | 模型列表 / 网关健康 / 显存推荐 |
| 网关 | POST | `/api/gateway/chat` | 登录用户 | OpenAI 兼容对话（支持 SSE） |
| 知识库 | GET | `/api/knowledge/channels` `/stats` | 登录用户 | 通道列表 / 统计 |
| 知识库 | POST | `/api/knowledge/ingest` | admin/dev | 入库 |
| 知识库 | POST | `/api/knowledge/search` `/route-search` `/symbol-search` | 登录用户 | 单通道检索 / 路由检索 / 符号检索 |
| Agent | POST | `/api/agent/generate` | admin/dev | 生成全栈项目（`stream:true` 走 SSE） |
| Agent | GET | `/api/agent/projects/{id}/files` `/file` | admin/dev | 管理员浏览所有项目，开发者浏览自己的项目 |
| 工具 | POST | `/api/tools/file/read` `/file/write` `/file/list` `/search` `/shell` `/git-diff` `/test` `/lint` | dev+（readonly 403） | 沙箱 8 工具 |
| 管理 | GET/PUT | `/api/admin/model-connection` | admin | 查看或保存模型连接 |
| 管理 | POST | `/api/admin/model-connection/test` | admin | 实际调用模型验证连接 |
| 管理 | GET/POST | `/api/admin/maintenance` | admin | 出网维护模式开关 |
| 管理 | POST | `/api/admin/import-model` | admin | sha256 校验导入模型/包 |
| 管理 | GET | `/api/admin/stats` `/audit` `/users` | admin | 统计 / 审计查询 / 用户列表 |
| 向导 | GET | `/api/wizard/state` | 匿名 | 公开进度，管理员可查看详情 |
| 向导 | POST | `/api/wizard/run` | 首启匿名，初始化后仅管理员 | 执行初始化步骤 |
| 向导 | POST | `/api/wizard/reset` | admin | 重置向导 |

---

## 九、角色与权限（RBAC）

| 能力 | admin | dev | readonly | 匿名（仅首启） |
|---|---|---|---|---|
| 登录 | ✅ | ✅ | ✅ | ❌ |
| 对话生成项目（`/api/agent/generate`） | ✅ | ✅ | ❌ | ❌ |
| 文件读写、shell、测试、lint 等工具 | ✅ | ✅ | ❌（403） | ❌ |
| 知识库入库 | ✅ | ✅ | ❌ | ❌ |
| 知识库检索 | ✅ | ✅ | ✅ | ❌ |
| 浏览项目文件 | ✅ | ✅（自己的项目） | ❌ | ❌ |
| 用户管理 / 维护模式 / 导入模型 / 查审计 | ✅ | ❌ | ❌ | ❌ |
| 向导查询/执行（系统未初始化时） | ✅ | ✅ | ✅ | ✅ |
| 向导重置 | ✅ | ❌ | ❌ | ❌ |

越权访问统一返回 HTTP 403，并有验收测试守护（非 admin 访问管理端点必须被拒绝）。

---

## 十、配置说明（.env）

所有配置由根目录 `.env` 驱动（复制自 `.env.example`），关键项分组：

| 分组 | 关键变量 | 说明 |
|---|---|---|
| 端口 | `FRONTEND_PORT` / `BACKEND_PORT` / `INFERENCE_PORT` | 默认 3000 / 8000 / 8001 |
| 推理 | `INFERENCE_BACKEND` / `INFERENCE_BASE_URL` | 选 vLLM、llama.cpp 或 mock。可选地址覆盖默认推理代理地址，Compose 默认使用 `http://inference:8001` |
| 云端 | `ALLOW_CLOUD_INFERENCE` / `CLOUD_MODEL_ALLOWED_HOSTS` | 默认关闭；自定义供应商需允许其 HTTPS 域名 |
| 推理 | `MODEL_NAME` `MODEL_PATH` `QUANTIZATION` | 模型标识、权重路径、量化档位（awq/gptq/fp8/q4/q5/q8） |
| 推理 | `TENSOR_PARALLEL_SIZE` `MAX_MODEL_LEN` `GPU_MEMORY_UTILIZATION` | 多卡并行 / 上下文长度 / 显存利用率上限 |
| 显存策略 | `SINGLE_CARD_STRATEGY` `MULTI_CARD_STRATEGY` `MAX_CONCURRENT_REQUESTS` | 单卡推荐 32B_Q4，多卡推荐 70B_Q4；并发数 0 表示不限流 |
| 知识库 | `KB_*_PATH` `CHROMA_PERSIST_PATH` `SYMBOL_GRAPH_PATH` | 四库独立路径 / 向量持久化 / 符号图谱 |
| Embedding | `EMBEDDING_MODEL_PATH` `EMBEDDING_DIM` | 本地 embedding 模型（如 bge-large-zh，1024 维） |
| 沙箱 | `SANDBOX_MODE` | `process`（轻量）/ `docker`（强隔离，推荐生产）/ `rootless` |
| 工程循环 | `MAX_FIX_ROUNDS` | 规则修复轮数，默认 5（硬性要求 N≥5） |
| 鉴权 | `JWT_SECRET` `JWT_EXPIRE_MINUTES` `AUTH_MODE` | **生产必须改密钥**；认证模式 local/ldap/ad |
| 出网 | `MAINTENANCE_MODE` `MODEL_REPO_PATH` `PACKAGE_REPO_PATH` | 默认 false，禁用维护下载入口 |
| 审计 | `AUDIT_LOG_PATH` `AUDIT_HASH_SEED` | 审计目录与哈希链种子 |

> `.env` 已在 `.gitignore` 中，**严禁提交真实密钥与内网地址到仓库**。

---

## 十一、工程循环、沙箱与危险命令

### 工程循环（BuildLoop）

```
C/C++:  cmake -B build → cmake --build build → 解析错误（gcc/clang/cmake/linker/MSVC 正则）
Python: 三段编译 → py_compile 语法检查 → 顶层模块导入冒烟（抓缺依赖/导入期错误）
        → pytest（存在测试且 pytest 可用时）→ 解析 traceback（File/line 配对）
     → AutoFixer 规则修复：
        C/C++: 缺 #include / 缺 std:: / 缺分号 / 缺 <cstring> / CMake 可见性
        Python: 漏冒号(SyntaxError) / TabError 转 4 空格 / ModuleNotFoundError 写 requirements.txt
     → 重新编译，最多 N=5 轮
     → 仍失败则回 generator 做 1 轮 LLM 兜底修复，再运行一次工程循环
```

附带 `CCPlusRuleScanner` 静态规则扫描（无 clang-tidy 时启用）：CMake 目标缺 `PUBLIC/PRIVATE` 可见性、裸 `new`（建议 `std::make_unique/shared` 的 RAII 写法）、常见未定义行为模式。

### 运行时验证（编译通过 ≠ 行为正确）

生成阶段要求 LLM 同时产出测试文件（Python 项目为 `tests/test_*.py`，从项目根导入被测模块），工程循环的 pytest 段会**真实执行**这些测试：断言失败被解析为结构化错误进入修复循环（LLM 修复轮优先修被测代码而非测试本身）。mock 骨架同样自带测试，无 GPU 也能演示完整闭环。

### 修复经验记忆（越用越准）

每轮修复的「错误签名 → 修复方式 → 是否成功」持久化到 SQLite（`data/fix_memory.db`）。同一错误模式跨项目共享经验：某类修复历史失败 ≥3 次且从未成功后，后续自动跳过规则修复、直接交 LLM 轮，不再浪费修复轮次。签名不含文件路径，且成功过一次即解除"黑名单"。

### 沙箱三种模式

- `process`：本机子进程执行（开发/轻量场景）。
- `docker`：每次在独立沙箱容器中执行，`no-new-privileges` 降权（**生产推荐**）。
- `rootless`：使用受限环境变量的宿主机子进程。

Compose 中的 sandbox 服务与后端按命令调用 Docker 的执行方式各自配置。启用 `docker` 模式前要确认后端可以运行 Docker CLI，且守护进程可以访问项目挂载路径和配置的沙箱镜像。

### 危险命令三级分类

| 级别 | 示例 | 处置 |
|---|---|---|
| **block**（不可逆） | `rm -rf /`、`mkfs`、`git push --force`、`DROP DATABASE` | 恒拒绝，即使带二次确认参数 |
| **warn**（高风险） | `rm -rf /tmp/xxx`、`git push`、`git commit --amend`、`DELETE FROM` | 阻断并要求显式 `confirm=true` 才放行 |
| **safe** | `ls`、`cmake --build`、`make`、`grep`、`cat` 等 | 直接放行 |

路径穿越（如 `../../etc/passwd`）同样会被拦截。

---

## 十二、测试

```bash
cd backend
python -m pytest tests/ -v
# Docker 方式：make test
```

| 测试文件 | 覆盖内容 |
|---|---|
| `test_smoke_integration.py` | 35+ 端点冒烟（健康/鉴权/网关/知识库等） |
| `test_acceptance.py` | 验收用例 AC-1/2/3/4/6/10：3 人并发无超时、全栈项目生成、RBAC 越权拒绝、离线可用、通道隔离、审计可查 |
| `test_build_loop.py` | 工程循环、错误解析、AutoFixer、C++ 规则扫描、Python 三段编译与修复闭环 |
| `test_explorer.py` | agentic 探索器：grep/glob/read 工具、迭代循环、降级安全、管线注册 |
| `test_tier1.py` | 符号图谱联动、修复经验记忆（known_bad 跳过）、运行时验证（pytest 断言进循环）、增量修复（最小化提示 + 幻觉新文件过滤） |
| `test_style.py` | 风格检测/一致性检查/自动重写（18 个用例，含风格一致性评分阈值） |
| `test_tools_rbac.py` | 危险命令 block/warn/safe、readonly 调 shell 返回 403、工具冒烟 |
| `test_audit.py` | 哈希链生成与校验 |
| `test_init_wizard.py` | 向导步骤状态与重试 |
| `test_admin_maintenance.py` | 维护模式查询 |
| `test_model_config.py` | 模型配置、内网与云端连接、Gateway HTTP / SSE 兼容性 |

> 最近一次本机回归通过 109 项后端测试、前端类型检查与生产构建，以及 Compose 配置检查。用模拟 HTTP 响应验证了云端和内网模型接入同一生成管线。真实供应商账号、GPU 部署、物理断网和生产容器沙箱仍需现场联调。

---

## 十三、管理员文档

面向部署运维的 5 篇中文手册（`docs/admin/`）：

1. [临时出网与模型导入](docs/admin/01-temporary-egress-model-import.md)
2. [量化档位选择](docs/admin/02-quantization-selection.md)
3. [并发扩容](docs/admin/03-scale-concurrency.md)
4. [知识库备份](docs/admin/04-knowledge-base-backup.md)
5. [审计日志查看](docs/admin/05-audit-viewing.md)

---

## 十四、当前能力边界

### v0.1 已实现并验证

- 35+ 端点后端、React 管理/对话前端、4 容器 Compose 编排、离线镜像导入导出脚本
- 8 节点生成管线（planner→retriever→**explorer**→architect→generator→writer→runner→finalizer；langgraph 缺失时自动降级）
  - **explorer**：agentic symbols/grep/glob/read 迭代探索（符号图谱导航搜 + KB/工作区语料，最多 4 轮，mock/异常自动降级不阻断）
- C/C++ + Python + npm 工程强制编译修复循环
  - Python 三段编译：py_compile → 顶层模块导入冒烟 → pytest；自动修复：补冒号 / TabError / 缺依赖写 requirements.txt
  - **运行时验证**：生成阶段同步产出测试文件，pytest 断言失败进修复循环
  - **修复经验记忆**：错误签名→修复成败 持久化，已知无效的规则修复自动跳过
  - **增量修复**：修复轮最小化提示、将模型返回的文件内容合并到工作区状态，过滤计划外路径，解析失败保留上一轮内容
- 四通道隔离知识库（符号图谱优先 + 向量兜底）、7 语言风格画像与自动重写
- RBAC + JWT、哈希链审计、出网守卫 + sha256 导入、8 步首启向导
- mock 推理后端下 3 人并发验收通过

### 待验证与尚未实现

- **部署机验证**：Docker 镜像 build、GPU 直通、vLLM 实际加载大模型权重需在带先进显卡的台式机上现场验证。
- **更多语言的工程循环**：为 Rust(cargo)、Go(go test/build)、Java(maven/gradle) 补齐错误解析与自动修复规则；C++ 运行时验证（ctest）。
- **探索器增强**：当前模型修复按文件返回内容。`git diff` 工具供查看差异，修复流程尚未接收或应用 unified diff 补丁。
- **LDAP/AD 真实域控联调**、>10 人规模压力测试。
- 沙箱 docker 模式与生成管线在生产配置（SANDBOX_MODE=docker）下的端到端联调。

---

## 十五、常见问题（FAQ）

**Q：没有 GPU / 暂时没有大模型，能先跑起来看看吗？**
A：可以。`.env` 保持 `INFERENCE_BACKEND=mock`，可只启动 frontend 与 backend（生成内容为模板化占位，不具备真实智能），适合验收流程与培训。

**Q：启动后前端打不开 / 登录报网络错误？**
A：① `docker compose ps` 确认 backend 健康；② 确认访问的是前端 3000 端口（nginx 代理 `/api/`），不是直连 8000；③ 浏览器跨域直连场景用 `VITE_API_BASE` 指到后端。

**Q：知识库检索报"禁止跨库混检"？**
A：这是设计行为。每次检索必须且只能指定一个通道（business/code/buildops/dataapi），请检查请求中的 channel 参数。

**Q：导入模型时报"维护模式未开启"？**
A：维护下载入口默认关闭。先由 admin 调 `POST /api/admin/maintenance` 开启维护模式，导入完成后记得关闭。

**Q：工程循环一直修复不过怎么办？**
A：查看 SSE 推送的编译日志与 AutoFixer 动作；超过 `MAX_FIX_ROUNDS`(默认 5) 后系统会做 1 轮 LLM 修复再试；仍失败时 finalizer 会给出完整错误报告，可据此手动调整需求或在 Chat 中追加约束重新生成。

**Q：审计链校验失败意味着什么？**
A：`/api/ready` 会显示 `audit_chain: broken`，说明审计日志可能被外部篡改或损坏（每条记录都含前一条的 SHA-256）。请用 `scripts/verify_audit_chain.py` 定位断裂位置并按安全事件流程处置。

**Q：开发机上后端起不来，提示 langgraph/chromadb 相关警告？**
A：两者均设计为可选依赖：langgraph 缺失自动降级为内置 FallbackGraph；chromadb 缺失降级为内存向量集合（重启后向量不持久，仅限调试）。生产 Docker 镜像内含完整依赖。

---

## 十六、安全须知

1. **生产部署务必修改** `.env` 中的 `JWT_SECRET` 与 `AUDIT_HASH_SEED`。
2. `.env`、`data/`（含 app.db、审计日志、工作区代码、模型库）均已被 `.gitignore` 忽略，请勿强行提交。
3. 系统默认关闭云端模型和维护下载。断网部署请通过宿主机、防火墙或容器网络策略限制出口。启用云端模式后，模型请求会向配置的供应商发送提示及任务上下文。
4. 生产环境沙箱建议使用 `SANDBOX_MODE=docker`，不要把用户生成代码直接以宿主机进程模式运行。
5. 初始管理员凭据文件 `data/admin.initial-creds.txt` 含明文密码。请限制访问，并在凭据妥善保存后移除该文件。

---

## 许可证 / 免责声明

仓库当前未附单独的 LICENSE 文件。模型权重、嵌入模型以及 npm / pip 依赖各自适用上游许可证。
