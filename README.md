# CareerAgent

本机优先（Local-First）的 AI 求职工作台与受控 Agent 应用（Python 3.13 + FastAPI + SQLite Schema v11 + 灰黑中性 Dark UI）。

默认完全离线可用：资料存储、确定性规则匹配、学习计划、投递追踪与内置计时全部在本机运行，不自动外发或计费；所有大模型外发、联网检索、附件读图与状态写入均采用**“先预览范围、后明确确认”**机制。

> 已发布基线：`V1.11`（当前 `main` 已合入自由聊天、多模态模型路由、Schema v11、灰黑 Dark UI 重构与 2026-11-28 千问分项最小联调修复）。

---

## 界面预览

以下为基于纯合成数据的本机灰黑深色界面（`/workspace/chat` 自由聊天与联网/指令预览，以及 `/workspace` 共享行动工作台）：

![自由聊天界面预览：深色布局、联网检索卡片、本机指令确认与工具条](docs/images/careeragent-dark-chat.png)

![求职工作台界面预览：共享行动管理与投递记录深色布局](docs/images/careeragent-dark-workspace.png)

---

## 核心功能模块

### 1. 自由聊天与多模态助手（`/workspace/chat`）
- **统一模型路由**：通过 [`career_agent/workbench/model_provider.py`](career_agent/workbench/model_provider.py) 统一管理模型配置与路由——默认文本对话 `qwen3.8-flash`（可选开启 `enable_thinking` 思考过程流）、图片识图 `qwen3-vl-plus`、联网搜索 `qwen-plus`，并预留 `deepseek` 扩展接口。
- **附件解析与预览外发**：支持 PDF（文字页与扫描页图像渲染）、图片、UTF-8 TXT 与 DOCX，在“先选页预览、再随本轮发送”的约束下外发，上下文或页面变化时自动失效。
- **联网研究与网页读取**：支持千问联网搜索及指定公开 URL 正文抓取（带严格 SSRF 校验），检索结果可按需勾选带入下一轮对话上下文。
- **长期记忆与本机指令**：记忆写入和本机快捷指令（新建任务、更新投递状态、启停计时器）均采用先解析预览、人工确认后再落库的执行流。

### 2. 求职工作台（`/workspace`）
- **版本化资料库与校对**：按档案（Profile）隔离保存简历与多公司多岗位草稿，确认生成不可变版本（V1/V2/...），并保留修订来源。
- **确定性四态匹配**：Python 按技能 ID、证据层级与验证标记严格计算 `matched`、`partial`、`unverified`、`missing` 与可信事实（`trusted_facts`），不依赖模型打分或编造资格。
- **规则绑定会话与投递追踪**：支持按指定规则快照发起问答与解释引用、可解释投递优先级排序、共享行动合并、七态投递历史以及内置正计时 / 倒计时 / 25-5 分钟番茄钟。

### 3. 学习计划（`/workspace/study`）
- 支持 **1–10 项**任务自由增删与时间冲突校验，可一键**从工作台待办带入**待完成任务。
- 支持计划 V1/V2 版本演进、任务级计时与手工补记，并与工作台共享档案与行动关联。

### 4. 提醒与回收站（`/workspace/retention`）
- 通过本地存储共享当前活跃档案（`careeragent-active-profile`），跨 4 个工作台页面无缝切换。
- 支持保留策略配置、到期提醒多标签页单次原子领取、软删除恢复与关联记录删除保护。

### 5. 兼容入口与离线评估
- 保留受控命令行入口 [`main.py`](main.py)（`advice` / `job` / `update` / 本地 `rule` 模式）、只读模拟演示 [`/demo`](docs/PROJECT_EVIDENCE.md)、脱敏 JSON 只读分析 [`/private`](docs/PRIVATE_CASES.md)、独立文件校对页 [`/import`](docs/FILE_IMPORT.md) 与 26 案例离线评估器 [`job_analysis_evaluation_runner.py`](README.md#测试验证与当前边界)。

---

## 系统架构与受控安全设计

```text
统一启动 start.py --workspace
  ├─ http://127.0.0.1:8000/               功能首页（直达入口与运行模式说明）
  └─ http://127.0.0.1:8002/workspace      求职工作台 ── 自由聊天(/chat) / 学习计划(/study) / 回收站(/retention)
       │
       ├─ 本机读写（SQLite Schema v11，升级前自动备份）
       │    ├─ 确定性规则引擎：技能四态计算 + trusted_facts（模型文字不越权改写）
       │    └─ 跨页共享状态：Profile 隔离、版本历史、计时状态、一次领取提醒
       │
       └─ 外部交互门控（默认 disabled，显式开启 --workspace-chat-mode qwen）
            ├─ 外发前门控：每次模型请求、附件选页、联网检索、记忆与本机写操作均先预览后确认
            └─ 网页安全校验：public_web.py 严格拦截内网 / 环回 / 保留网段（防 SSRF）
```

核心工程边界：
1. **默认离线不外发**：服务仅监听 `127.0.0.1`，工作台聊天默认 `--workspace-chat-mode disabled`，防止查看历史时误触外发或产生费用。
2. **模型与事实解耦**：所有匹配结论、可信事实和数据库写入均由 Python 确定性代码把关；模型生成内容与思考流均带“仅供参考 / 未经程序核实”边界标记。
3. **SSRF 严格拦截**：公开网页读取自动拒绝私有网段、环回地址、重定向跳转非公网目标与无静态正文响应。
4. **Schema 迁移前备份**：SQLite 从旧版本升级至 Schema v11 前自动生成备份库，不影响历史数据一致性。

---

## 快速开始（Windows PowerShell）

### 1. 安装依赖

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

如需在自由聊天中体验**图片缩放校验**或**扫描版 PDF 单页图像渲染**，请额外安装可选视觉依赖（[`requirements-vision.txt`](requirements-vision.txt)）：

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-vision.txt
```

### 2. 配置环境变量（可选，仅启用真实千问模型时需要）

如果只在本机离线体验工作台、匹配规则、学习计划或替身聊天，**无需配置任何 API Key**。  
如需连接真实千问服务，复制 [`.env.example`](.env.example) 为 `.env` 后仅在本地填写（`.env` 已被 [`.gitignore`](.gitignore) 忽略，切勿提交到代码库）：

```ini
DASHSCOPE_API_KEY=你的千问API密钥
CAREER_AGENT_MODE=llm
```

还可通过可选环境变量覆盖默认模型路由（不填则使用内置默认值）：
- `CAREER_AGENT_PROVIDER`：模型提供方（当前支持 `qwen`；已预留 `deepseek` 接口占位）
- `CAREER_AGENT_TEXT_MODEL`：文本模型（默认 `qwen3.8-flash`）
- `CAREER_AGENT_VISION_MODEL`：视觉模型（默认 `qwen3-vl-plus`）
- `CAREER_AGENT_SEARCH_MODEL`：联网搜索模型（默认 `qwen-plus`）

### 3. 启动本机工作台

```powershell
# 1. 默认安全模式（不调用模型、无需密钥，推荐日常查阅与规则分析）
.venv\Scripts\python.exe -X utf8 start.py --workspace

# 2. 离线替身模式（免 API 费用体验自由聊天流与工作台指令）
.venv\Scripts\python.exe -X utf8 start.py --workspace --workspace-chat-mode fixture

# 3. 真实千问模式（需已配置 DASHSCOPE_API_KEY，每次外发仍在页面二次确认）
.venv\Scripts\python.exe -X utf8 start.py --workspace --workspace-chat-mode qwen
```

看到终端提示就绪后，可在浏览器打开：
- 功能首页：`http://127.0.0.1:8000/`
- 求职工作台：`http://127.0.0.1:8002/workspace`
- 自由聊天：`http://127.0.0.1:8002/workspace/chat`
- 学习计划：`http://127.0.0.1:8002/workspace/study`
- 提醒与回收站：`http://127.0.0.1:8002/workspace/retention`

> 旧兼容入口保留不变：`http://127.0.0.1:8000/demo`（模拟案例）、`http://127.0.0.1:8002/import`（单页导入校对）、`start.py --case-file examples/careeragent_v1_7_private_case_template.json`（`/private` 指定 JSON 视图）以及 `.venv\Scripts\python.exe main.py`（命令行模式）。

---

## 测试验证与当前边界

### 自动化回归（全量离线，无 API 费用）

```powershell
# Python 全部单元测试与后端集成测试（461 项通过）
.venv\Scripts\python.exe -X utf8 -m unittest discover

# 网页端交互脚本测试（165 项通过；需 Node.js 22+，无需安装额外 npm 包）
node --test tests/web/test_demo_page.cjs tests/web/test_private_demo_page.cjs tests/web/test_file_import_page.cjs tests/web/test_career_workspace_page.cjs tests/web/test_career_chat_page.cjs tests/web/test_career_study_page.cjs tests/web/test_career_retention_page.cjs

# 26 案例脱敏离线评估集
.venv\Scripts\python.exe -X utf8 job_analysis_evaluation_runner.py
```

### 真实模型最小联调证据（2026-11-28，独立隔离合成库）
- **`qwen3.8-flash` 文本 + 思考流**：在启用 `enable_thinking=True` 下流式返回推理内容与正文（实测用量输入 `134` / 输出 `159` tokens）。
- **`qwen3-vl-plus` 多模态识图**：准确识别合成测试图片英文与数字（实测用量输入 `272` / 输出 `19` tokens）。
- **`qwen-plus` 联网搜索**：返回 4 条公开检索来源并生成引用卡片。
- **`disabled` 模式重启全页走查**：已在真实浏览器顺序完成 `/workspace/chat` → `/workspace/study` → `/workspace` → `/workspace/retention` 跨页档案联动、本机指令确认与学习计划 V1 保存，控制台零报错。

### 当前明确边界
- **仅限个人本机**：无用户鉴权或隔离登录系统，严禁直接暴露到公网、端口转发或共享电脑。
- **跨机冷启动待独立实测**：当前测试与运行均在本机 `.venv`（Windows / Python 3.13 / Node.js 24）下完成，尚未在另一台全新电脑上独立验收从零安装流程。
- **Fake-IP 代理环境限制**：当本机系统代理将外网域名解析为 `198.18.0.x` 等非公网地址时，`public_web.py` 会按 SSRF 安全策略拦截网页读取并提示 `blocked`（属于预期防护行为）。

---

## 文档导航

| 主题 | 文档 |
|---|---|
| 自由聊天与工作台正式使用路线 | [`docs/CAREER_CHAT_GUIDE.md`](docs/CAREER_CHAT_GUIDE.md) |
| 工作台首次上手与虚构演示材料 | [`docs/WORKSPACE_QUICKSTART.md`](docs/WORKSPACE_QUICKSTART.md)、[`examples/workspace/README.md`](examples/workspace/README.md) |
| 代码目录与模块导航 | [`docs/PROJECT_STRUCTURE.md`](docs/PROJECT_STRUCTURE.md) |
| 当前项目状态与阶段基线 | [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md) |
| 真实千问模型最小联调台账 | [`docs/WORKSPACE_MODEL_ACCEPTANCE.md`](docs/WORKSPACE_MODEL_ACCEPTANCE.md) |
| 自由聊天实施规格与交付验收 | [`docs/design/career-chat.md`](docs/design/career-chat.md)、[`docs/design/career-chat-stage8.md`](docs/design/career-chat-stage8.md) |
| 统一启动入口与兼容端口 | [`docs/UNIFIED_STARTUP.md`](docs/UNIFIED_STARTUP.md) |
| 文件导入与脱敏 JSON 私有入口 | [`docs/FILE_IMPORT.md`](docs/FILE_IMPORT.md)、[`docs/PRIVATE_CASES.md`](docs/PRIVATE_CASES.md) |
| 项目主张证据与版本演进历史 | [`docs/PROJECT_EVIDENCE.md`](docs/PROJECT_EVIDENCE.md)、[`docs/CAREER_AGENT_HISTORY.md`](docs/CAREER_AGENT_HISTORY.md) |
