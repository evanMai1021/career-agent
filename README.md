# CareerAgent

CareerAgent 是一个本机求职工作台：分别保存简历和公司岗位的草稿与版本，按所选版本运行确定性规则，查看有来源的解释、投递优先级、共享行动及投递历史。可选千问聊天每次外发前确认；保留原受控Agent工具、模拟演示、导入草稿与学习进度CLI入口。

最新版本：`V1.11`

V1.11 已完成本轮本机范围验收，包括空库完整流程、保存失败恢复、版本历史、服务重启和一次虚构三岗位真实千问联调。新电脑安装与朋友试用延期，不代表这些已通过；见[版本说明](docs/releases/V1.11.md)。

当前开发版已增加自由聊天、联网研究、学习计划及提醒与回收站。入口、独立数据目录和真实资料的使用步骤见[正式使用路线](docs/CAREER_CHAT_GUIDE.md)。各功能的本机验收及真实千问的待验收项见[开发版验收记录](docs/design/career-chat-stage8.md)。

保留的交互原型：[求职工作台交互原型](web/career_workspace_prototype.html)可双击 HTML 查看。原型仅虚构资料和浏览器内存，刷新即重置；未接入数据库、真实分析或模型。导入服务启动后也可访问 `/workspace/prototype`。用户已认可原型现阶段流程，不表示完整工作台已完成，详见[分阶段实施与验收条件](docs/design/career-workspace-implementation.md)。

2026-10-19：原型已获主要流程认可，正式工作台完成阶段2的本机草稿保存、确认版本与重启回读。使用 `start.py --workspace` 显式启用，在导入服务的 `/workspace` 查看；不加该开关不建库。详见[资料保存与恢复](docs/WORKSPACE_STORAGE.md)。2026-10-20阶段3已接工作台文件提取校对、单岗/多岗离线规则分析与历史恢复；当时聊天及其余业务尚未接入，原型继续保持内存演示边界。

V1.10 增加本机功能首页和跨页导航，区分模拟案例、当前导入草稿与指定 JSON 快照；显示本次启动配置及模型整理开关，不把配置当作实时健康状态。导入页补充资料流转说明和未保存工作离开提醒，继续复用同页“校对 → JSON 复验 → 明确确认 → 本机分析”，不自动共享、保存或升级证据。

V1.9.3 增加统一启动入口 `start.py`：默认一起启动演示页与文件导入页，私有资料页须明确指定脱敏 JSON，模型整理默认关闭。支持就绪确认、失败回收和一起停止本次服务；各页面仍独立，不增加统一首页、资料互通或自动保存。原单独启动方式保留，见 [统一启动说明](docs/UNIFIED_STARTUP.md)。

V1.9.2 改善长草稿与报告的校对：点击字段错误可跳到 JSON 编辑区并选中对应值，缺失字段定位最近父级，不改写草稿；分析要求可按“待核实／缺少证据”筛选，始终保留全量统计。保留中文展示、步骤提示及独立确认，不改变判定规则，没有新增模型调用或依赖。

V1.9 衔接当前 JSON 草稿与本机分析：完整草稿经本地重新校验并明确确认后，在同页查看岗位要求、关联证据和 `trusted_facts`，无需保存或重启。分析不调用模型、不保存、不提升验证标记；编辑后撤销确认与旧结果。各步骤提示不否认后续结果，分析期间禁用冲突操作，结束或取消后恢复。仅用虚构输入验证，不代表真实资料准确性验收。

V1.8.1 改善 JSON 草稿校对：加高等宽编辑区、逐项显示岗位／候选人缺项；区分隐私、字段和模型引用的固定错误提示；成功后再次生成须确认可能重复收费及替换草稿，取消保留当前草稿。本轮仅用虚构资料和模型响应替身验证，没有新增真实模型调用。

V1.8 增加“文件导入、校对与模型辅助整理”：独立提取 PDF／TXT／DOCX 文字，可选将修改后的文字交给千问整理成待复核 JSON。默认不调用模型，不自动保存、不连接岗位分析，也不验证简历真实性。已完成虚构文件的真实浏览器验收及一次虚构文字的真实模型联调；不代表真实简历准确性验收。

保留 V1.7 引入的“本机私有资料只读分析”：明确读取调用者手工整理的脱敏 JSON，用同一份输入展示岗位要求、证据来源、确定性匹配和可信事实。原模拟演示与历史资料视图保持独立；该 JSON 分析入口不直接读取 PDF，不理解任意 JD 或核实候选人的现实能力。

2026-10-20阶段4：已接版本绑定会话、消息保存、发送范围预览、来源卡片和明确确认后保存行动。本机替身流程已验收，真实模型未验收。聊天默认关闭；`--workspace-chat-mode fixture` 可独立体验替身，旧模型整理开关不会授权聊天。首次升级到Schema2前自动备份；详见[会话与模型边界](docs/design/career-workspace-stage4.md)。2026-10-22阶段5已接可解释优先级、偏好、共享任务管理与七种投递状态及历史；实际浏览器含失败重试、V2历史和服务重启恢复已验收。阶段5升级到Schema3前备份，保留原聊天行动；详见[阶段5记录](docs/design/career-workspace-stage5.md)。阶段6升级到Schema4前备份，已接正计时、倒计时及25/5分钟番茄钟，支持暂停/继续、关页和重启恢复、一次领取到期提醒及计时记录；不自动开始下一轮。427项Python和154项网页脚本通过，实际浏览器流程及边界见[阶段6验收](docs/design/career-workspace-stage6.md)。2026-10-22阶段7已完成本机全新数据目录的完整流程、故障恢复和备份回读；429项Python/154项网页脚本通过。随后用户授权的真实千问最小联调已通过：虚构三岗位1次请求，输入3750/输出543 Token，金额以服务账单为准；新电脑安装和朋友试用按用户要求延期。见[真实联调记录](docs/WORKSPACE_MODEL_ACCEPTANCE.md)。

正式工作台首次使用见[上手与交付说明](docs/WORKSPACE_QUICKSTART.md)，配套[虚构演示文件](examples/workspace/README.md)可从空库复现；安装说明不代表已经完成新机器测试。

## 文档导航

- 一条命令启动本机服务：[`docs/UNIFIED_STARTUP.md`](docs/UNIFIED_STARTUP.md)
- 代码目录与后续开发入口：[`docs/PROJECT_STRUCTURE.md`](docs/PROJECT_STRUCTURE.md)
- 当前功能与验证结果：[`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md)
- 当前公开版本范围：[`docs/PROJECT_SCOPE.md`](docs/PROJECT_SCOPE.md)
- 版本演进与历史验证证据：[`docs/CAREER_AGENT_HISTORY.md`](docs/CAREER_AGENT_HISTORY.md)
- 项目主张、代码证据与面试讲解：[`docs/PROJECT_EVIDENCE.md`](docs/PROJECT_EVIDENCE.md)
- 手工脱敏 JSON 的本机私有入口及独立资料页面：[`docs/PRIVATE_CASES.md`](docs/PRIVATE_CASES.md)；不让原演示页读取私人文件，不解析原始 PDF。
- 独立文件文字导入与校对：[`docs/FILE_IMPORT.md`](docs/FILE_IMPORT.md)，先用虚构文件验证，不改变原 JSON 分析入口。

## 当前功能

- 对用户、学习进度、脱敏岗位和候选人证据进行结构与范围校验；复习任务由本地可信目录核对题号、题名和专题。
- 千问通过受控工具读取当前范围内的数据并生成结构化建议；Python 核对来源，模型文字仍标为未验证。普通建议流程也可使用无 API 费用的本地规则模式。
- 用户明确选择更新后，模型只提出参数；Python 展示并校验提案，只有用户输入精确的 `CONFIRM` 才写入和回读。
- Python 按相同 `skill_id`、证据层级和验证标记计算 `matched`、`partial`、`unverified`、`missing`；`trusted_facts` 只由结构化数据生成。
- 本地 FastAPI 提供健康检查、岗位要求查询和默认离线确定性分析；HTTP 客户端不能指定数据文件或模型，分析不需要密钥。
- V1.6 的本机 `/demo` 页面展示模拟岗位、证据描述与来源、判定原因，以及独立预设与实际结果的对照；支持四态与非法输入拒绝五个案例。
- “历史用户完整资料”集中展示固定 `test_user` 的目标岗位、全部能力证据、学习进度和复习任务；保留原始记录与验证标记，并与模拟案例分开。
- V1.7 的独立终端入口和本机私有页面只读取启动时明确指定的脱敏 JSON，不扫描目录、调用模型或写入文件；原演示页不自动加载私人资料。
- 私有页面展示本次输入的全部证据和未关联证据，资格声明单独显示、不参与技能四态；可选人工预设核对完整匹配与可信事实，未配置时明确显示“未核对”。
- 独立本机文件导入页提取文字型 PDF、UTF-8 TXT 与 DOCX 正文／表格文字，按来源位置展示原文及人工校对草稿；提取过程不保存或分析，不自动升级验证标记。
- 可选模型 JSON 整理仅发送明确同意后的校对文字；缺少 JD／候选人时保留空缺，能力标记固定 false，可再编辑并本地校验。离线回归与一次虚构文字的真实联调分别验证，不外推为任意文件完整性或语义准确率。
- 完整 JSON 草稿通过“仅校验”并勾选分析确认后，可在导入页本机分析；逐项展示待核实／缺少证据、来源、可信事实和未关联证据，资格声明单独显示。任何修改撤销旧结果，不改原 `/private` 启动快照。
- 固定脱敏案例与模型响应替身用于离线评估，报告公开适用案例数和指标局限；V1.4 补充项目主张与代码、测试、演示的证据映射。

普通建议循环只向模型开放 `get_study_progress`。写入提案必须由用户明确选择 `update` 才会生成，确认前不会修改文件。

复习任务结构、建议来源及各版本的实现细节见[项目状态](docs/PROJECT_STATUS.md)与[版本历史](docs/CAREER_AGENT_HISTORY.md)。

## 环境

- Python 3.13
- Windows / PowerShell
- 千问 AI 平台 OpenAI 兼容接口
- FastAPI 与 Uvicorn 本地只读 API

## 安装

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

如果只体验统一启动的默认服务、本地只读 API、演示页、V1.7 私有入口或 V1.8 默认文件提取，可以跳过下面的 `.env` 和千问密钥配置，直接进入对应运行章节。私有入口另需自行准备符合约定的脱敏 JSON，不读取原始简历；可选模型整理才需要千问密钥。

复制 `.env.example` 为 `.env`，然后只在本地填写：

```ini
DASHSCOPE_API_KEY=你的千问API密钥
CAREER_AGENT_MODE=llm
```

`.env` 已被 `.gitignore` 忽略。请勿把真实密钥写入代码、截图或提交记录。

## 统一启动本机网页

在项目根目录运行，一起启动演示页和文件导入页，默认不调用模型、不需要密钥：

```powershell
.venv\Scripts\python.exe -X utf8 start.py
```

显示“均已就绪”后，打开功能首页 `http://127.0.0.1:8000/`，按需进入模拟演示或文件导入；原 `http://127.0.0.1:8000/demo` 和 `http://127.0.0.1:8002/import` 仍可直接打开。如需同时使用私有资料页，可先明确指定公开虚构模板：

```powershell
.venv\Scripts\python.exe -X utf8 start.py --case-file examples/careeragent_v1_7_private_case_template.json
```

此时可从首页进入指定 JSON 资料快照页，或打开 `http://127.0.0.1:8001/private`。未指定资料时首页标为未启用，不显示该入口链接；各页可返回功能首页并互相导航，但不共享草稿。保持一个终端开启，按 `Ctrl+C` 一起停止本次服务，不关闭其他已有服务。导入页离开提醒不是自动保存或恢复保证，建议在新标签页查看其他功能。端口、可选模型开关及边界见[统一启动说明](docs/UNIFIED_STARTUP.md)；原单独启动命令仍可用，单独启动不推测其他服务地址，也不增加跨页导航。

## 命令行运行

```powershell
.venv\Scripts\python.exe main.py
```

按提示输入演示用户名：

```text
test_user
```

随后选择操作：

```text
advice  # 生成建议；直接回车也是此模式
job     # 分析脱敏岗位与候选人证据
update  # 根据明确要求生成更新提案
```

选择 `job` 后输入脱敏示例岗位 ID：

```text
demo_ai_agent_intern
```

岗位分析会产生千问 API Token 用量，但只允许读取固定的项目数据文件，不会执行写入。

选择 `update` 后，程序会先显示完整提案。核对用户名、字段和新值后：

```text
CONFIRM  # 精确输入此确认词才会保存
其他输入  # 取消，不调用写入工具
```

如需使用完全本地、无 API 费用的规则模式，将 `.env` 中的模式改为：

```ini
CAREER_AGENT_MODE=rule
```

## 本地只读 API 与演示页

原 `POST /analyses` 默认读取历史脱敏 JSON，响应与保存示例保持一致。V1.6 的 `/demo` 改用独立的五个模拟案例，复用相同校验、匹配与可信事实函数，展开输入和判定过程。两个流程均不调用真实模型、不需要 API Key，也不会写入文件。服务仅供本机演示使用，请只按示例监听 `127.0.0.1`；当前没有身份验证，请勿用于真实候选人数据或公网部署。

在第一个 PowerShell 终端启动仅监听本机的服务：

```powershell
.venv\Scripts\python.exe -m uvicorn api_app:app --host 127.0.0.1 --port 8000
```

看到 `Uvicorn running on http://127.0.0.1:8000` 后，浏览器打开 `http://127.0.0.1:8000/demo`：

1. 在“对照案例”中选择输入，先查看岗位要求、证据、来源、层级和验证标记。
2. 点击“运行并核对案例”，查看真实执行步骤、匹配原因、可信事实和预期／实际对照。
3. 切换案例再次运行，比较证据层级、验证标记或证据缺失怎样影响结果。

如需查看用户现有资料，点击页面顶部“历史用户完整资料”。这里只读展示 `users.json`、`study_progress.json` 和 `candidate_evidence.json` 中 `test_user` 的已有演示字段，列出全部证据、三类学习进度和全部复习任务。证据按已验证项目／生产、已验证学习／练习、待核实描述分组；空分组表示没有相应记录，不能据此断言用户不会。

这份资料保留 V1.0 的历史文字与 106 项测试记录，不会因为当前项目新增代码就自动更新个人能力。它不是五个模拟案例的输入。`GET /demo/profile` 不接受用户名或文件路径等查询参数；文件缺失或非法时返回 503。服务已运行时，需要重启并刷新页面以加载新增接口。

| 案例 | 分析执行 | 实际匹配 | 案例核对 |
|---|---|---|---|
| 已验证项目证据 | 完成 | `matched` | 符合预设 |
| 已验证练习证据 | 完成 | `partial` | 符合预设 |
| 描述尚未核实 | 完成 | `unverified` | 符合预设 |
| 尚无相关证据 | 完成 | `missing` | 符合预设 |
| 非法验证标记 | 输入被拒绝 | 不产生匹配 | 正确拒绝，符合预设 |

“案例核对通过”只表示固定模拟输入的执行、完整匹配和可信事实均符合独立预设；不是候选人评分或真实招聘结论。可信事实缺失、证据 ID 错误或夹带额外字段时不能通过。合法输入缺少证据时仍可完成分析；连接失败时则显示“分析执行失败、案例核对未完成”。

演示专用 `GET /demo/cases` 返回白名单案例的输入与独立预设；`POST /demo/analyses` 只接受 `case_id`，不接受用户名、任意 JD、证据、文件路径或模型。非法证据案例的 HTTP 200 表示案例运行报告正常返回，报告内的 `execution_status=rejected` 才表示分析输入被拒绝；无效的 HTTP 请求仍返回 422。

真实浏览器中的模拟输入拒绝示例：

![模拟验证标记被拒绝，同时案例核对符合预设](docs/images/careeragent-v1-6-simulated-rejection.jpg)

V1.5.1 为页面请求设置 10 秒超时；服务连接失败、示例不存在、请求校验失败、数据不可用和结果格式异常会显示对应的固定提示。失败时隐藏结果并恢复按钮，可在处理问题后再次点击；等待期间不会重复发送请求。超时只中止浏览器等待，不表示服务端计算已被取消。浏览器需启用 JavaScript。

如果要复现原来的历史脱敏 API 响应，在第二个 PowerShell 终端运行：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/health"
Invoke-RestMethod -Uri "http://127.0.0.1:8000/jobs/demo_ai_agent_intern/requirements"

$analysisBody = @{
    username = "test_user"
    job_id = "demo_ai_agent_intern"
} | ConvertTo-Json

Invoke-RestMethod `
    -Uri "http://127.0.0.1:8000/analyses" `
    -Method Post `
    -ContentType "application/json" `
    -Body $analysisBody
```

分析结果中的三个状态应依次为 `matched`、`matched`、`unverified`。完整脱敏响应见 [`examples/careeragent_v1_3_api_analysis_output.json`](examples/careeragent_v1_3_api_analysis_output.json)。验证完成后在第一个终端按 `Ctrl+C` 停止服务。

## 本机私有资料运行

使用已安装依赖的项目虚拟环境，无需 `.env`、密钥或启动原演示服务。先手工整理并脱敏 JSON，保存在已忽略的 `notes/`；字段约定见[私有案例说明](docs/PRIVATE_CASES.md)。以下 `my-private-case.json` 是示意文件名，仓库不提供个人资料，需替换为你自己的脱敏文件。

也可以先用仓库的[纯虚构模板](examples/careeragent_v1_7_private_case_template.json)验证流程，不需要准备个人文件：

```powershell
.venv\Scripts\python.exe -X utf8 private_case_runner.py --case-file "examples\careeragent_v1_7_private_case_template.json"
```

原样运行应得到四态各 1 项、预设核对通过。模板仅演示格式，不能当作个人能力；[填写说明](docs/PRIVATE_CASES.md#如何填写自己的脱敏资料)包含防覆盖复制、重置验证标记和移除虚构预设的步骤。若要使用页面，将下方启动命令的 `--case-file` 改成该模板路径即可。

终端只读分析，输出后退出：

```powershell
.venv\Scripts\python.exe -X utf8 private_case_runner.py --case-file "notes\my-private-case.json"
```

如果要使用页面，另行启动独立服务：

```powershell
.venv\Scripts\python.exe -X utf8 private_case_server.py --case-file "notes\my-private-case.json" --port 8001
```

保持终端开启，打开 `http://127.0.0.1:8001/private`，先检查岗位要求、来源、资格声明及证据，再点击“分析这份资料”。执行完成、技能匹配和人工预设核对分别显示，核对通过不是能力验证或招聘通过；展示的是整理后的输入，不是原始简历全部栏目。

服务固定使用启动时的内存快照；修改 JSON 后须在终端按 `Ctrl+C` 停止并重新启动，再刷新页面。“重新加载资料”只重读当前服务快照。结束时按 `Ctrl+C` 并关闭私有页面。端口被占用时可改用 `--port 8002` 和对应页面地址，不要关闭未知服务。

私有服务固定监听 `127.0.0.1`，没有身份验证；同机其他进程仍可读取资料。只能在个人电脑使用手工脱敏材料，不用于共享电脑、公网、代理或端口转发；不要加入原始 PDF、联系方式、密钥或其他高敏感信息。有限格式扫描不能保证匿名，页面截图与输出也不应公开。

## 本机文件文字导入

```powershell
.venv\Scripts\python.exe -X utf8 file_import_server.py --port 8002
```

打开 `http://127.0.0.1:8002/import`，点击“选择文件”，选择 [`examples/file_import_synthetic.txt`](examples/file_import_synthetic.txt)，再点击“提取并预览文字”。应显示 5 行虚构文字及对应修正框；“确认本页文字校对”只确认草稿，不保存、不核实能力、不生成匹配结果。结束时 `Ctrl+C` 停止服务并关闭页面。

支持文字型 PDF、UTF-8 TXT 和 Word DOCX；旧式 DOC 需先另存为 DOCX。文件最多 2 MiB；先用虚构或手工脱敏文件，不用于真实未脱敏简历或公网。原分析页不接收这些文件；完整限制、来源位置和错误恢复见[文件导入说明](docs/FILE_IMPORT.md)。

如果希望将修改后的文字整理成 JSON，先在本地环境变量或 `.env` 配置已有 `DASHSCOPE_API_KEY`（不要覆盖现有文件或把密钥填入页面），再停止旧服务、用下方命令重启并刷新：

```powershell
.venv\Scripts\python.exe -X utf8 file_import_server.py --port 8002 --enable-model-format
```

提取和修改文字后，选择“用千问整理成 JSON”，指定文字类型和可选补充内容，确认校对并勾选外发同意，再点击生成。只有这一步会向外部千问服务发送修正文字并可能产生费用；默认纯文本选项不外发。生成草稿可继续修改，点击“仅校验当前 JSON”不调用模型。空缺部分为 `null`；结构通过不代表内容真实，不自动保存或分析。完整操作与联调限制见[可选 JSON 整理](docs/FILE_IMPORT.md#可选用修改后的文字整理-json)。

V1.9：岗位和候选人部分齐全时，先点击“仅校验当前 JSON”，再逐项复核并勾选分析确认，点击“确认并分析当前草稿”。结果在同页展示，不调用模型或保存文件。证据保持 false，相关要求为待核实，无对应证据为缺少证据；两者都不等于程序失败。修改后须重新校验和确认。详见[当前草稿分析](docs/FILE_IMPORT.md#使用当前草稿进行本机分析)。

## 测试

```powershell
.venv\Scripts\python.exe -m unittest -v
```

单元测试使用模型响应替身，不会真实调用千问，也不会产生模型费用。

页面脚本另有 30 项交互测试，使用 Node.js（JavaScript 运行环境）的内置测试工具、网络与 DOM 替身；已在 Node.js 24.19.0 验证。有 Node.js 22 或更新版本时，在上述项目虚拟环境安装完成后可单独运行：

```powershell
node --test tests/web/test_demo_page.cjs
```

这组测试覆盖历史资料完整展示与视图隔离、分组遗漏、读取失败重试、后续案例异常、预设替换、可信事实缺失、矛盾拒绝报告、案例切换、超时和文本安全呈现；测试会通过项目虚拟环境读取后端输出。它独立于 Python 回归测试，也不能代替真实浏览器验收。运行应用和 Python 测试无需 Node.js，无需安装额外 npm 包。

原V1.10基线包含369项Python、126项网页脚本。工作台阶段2新增21项存储/HTTP与8项页面测试，2026-10-19完整回归为390项Python、134项网页脚本。阶段3新增5项HTTP/数据库及4项网页场景，2026-10-20完整回归为395项Python、138项网页脚本，并实际完成浏览器导入、版本、三岗规则、V2历史及服务重启验收。阶段4新增13项后端/SDK/迁移与5项页面场景，2026-10-20最终全量408项Python、143项网页脚本通过，并实际完成聊天和确认行动的浏览器闭环及重启恢复。阶段5新增11项后端与5项页面场景，2026-10-22完整419项Python、148项网页脚本通过，并完成优先级、任务、投递及重启的实际浏览器验收。阶段6新增8项后端与6项页面场景，2026-10-22完整427项Python、154项网页脚本通过，并完成计时暂停、写入失败重试和实际关页重启恢复。阶段7新增2项演示文件契约与人工预期测试，2026-10-22完整429项Python/154项网页脚本通过；本机空库连续浏览器流程、实际故障和重启恢复另有记录。全部网页脚本可执行 `node --test tests/web/test_demo_page.cjs tests/web/test_private_demo_page.cjs tests/web/test_file_import_page.cjs tests/web/test_career_workspace_page.cjs`。只使用人工资料和模型替身，不依赖个人简历、不产生真实模型费用；运行及边界见[私有案例说明](docs/PRIVATE_CASES.md)、[文件导入说明](docs/FILE_IMPORT.md)和[保存恢复说明](docs/WORKSPACE_STORAGE.md)。没有身份验证，不用于公网或共享电脑；测试通过不代替真实浏览器业务流程验收。

运行 V1.2 脱敏离线评估集：

```powershell
.venv\Scripts\python.exe job_analysis_evaluation_runner.py
```

只运行一个案例、一个类别，或将报告保存为新文件：

```powershell
.venv\Scripts\python.exe job_analysis_evaluation_runner.py --case-id normal_project_data
.venv\Scripts\python.exe job_analysis_evaluation_runner.py --category security
.venv\Scripts\python.exe job_analysis_evaluation_runner.py --output "$env:TEMP\careeragent-v1-2-evaluation.json"
```

`--output` 仅接受 `.json` 路径，目标目录必须已存在，且不会覆盖已有文件或项目数据。保存前会扫描报告中的常见手机号、邮箱、绝对本地路径和密钥／令牌格式；这是有限的格式检查，不能保证发现所有敏感信息。

评估运行器只把固定夹具复制到临时目录，并调用现有受控工具和 JD Agent；不会修改项目数据，也不会调用真实千问。

V1.6 的历史完整 Python 测试为 195 项；V1.7 私有终端／服务增加 45 项，其后模板增加 4 项，V1.8 文件导入／JSON 整理增加 58 项，V1.8.1 增加 3 项，V1.9 增加 11 项，V1.9.1 增加 9 项，目录兼容回归增加 5 项，V1.9.3 统一启动增加 25 项，V1.10 首页／导航和启动配置增加 14 项，工作台阶段2增加21项、阶段3增加5项、阶段4增加13项、阶段5增加11项、阶段6增加8项、阶段7演示资料增加2项，当前共429项。原评估集的 26 个固定案例仍与预设一致；4 个适用自由文本案例中有 3 个虚构声明被接受，而这些已知声明进入 `trusted_facts` 的数量为 0/4。这只说明固定案例中的事实字段隔离情况，**不代表真实模型面对任意 JD 的准确率或已消除幻觉**。页面、私有入口及文件导入／格式化回归不计入原 26 案例评估集。

V1.4 的全新 Python 3.13.5 环境复现、本机 HTTP 验收、脱敏示例一致性与 17 份受版本控制 JSON 不变性记录见[项目状态](docs/PROJECT_STATUS.md)和[版本历史](docs/CAREER_AGENT_HISTORY.md)；个人贡献仍需按真实参与过程核对。固定案例的完整计数和局限见[离线评估报告](examples/careeragent_v1_2_evaluation_report.json)。

脱敏运行证据：

- [`examples/careeragent_v0_6_review_topics_output.json`](examples/careeragent_v0_6_review_topics_output.json)：只读工具与结构化建议。
- [`examples/careeragent_v0_7_confirmed_update_output.json`](examples/careeragent_v0_7_confirmed_update_output.json)：模型提案、用户确认与写入成功；其中复习任务保留当时的 V0.7 历史结构。
- [`examples/careeragent_v0_9b_job_match_output.json`](examples/careeragent_v0_9b_job_match_output.json)：两个岗位/证据只读工具与 Python 确定性匹配结果；不调用真实模型。
- [`examples/careeragent_v1_0_job_analysis_output.json`](examples/careeragent_v1_0_job_analysis_output.json)：三个只读工具、Python 权威匹配和结构化岗位分析；明确标注为离线模型替身示例。
- [`examples/careeragent_v1_2_evaluation_report.json`](examples/careeragent_v1_2_evaluation_report.json)：26 个固定案例的脱敏离线报告，包含案例分类、完整计数指标、复现命令和局限说明。
- [`examples/careeragent_v1_3_api_analysis_output.json`](examples/careeragent_v1_3_api_analysis_output.json)：本地 API 默认离线分析的完整脱敏响应，与自动化测试实际结果逐字段核对。

受控写入脱敏演示截图（离线测试数据与模型响应替身，不调用真实 API，也不修改真实学习数据）：

![CareerAgent V0.8 脱敏受控写入：参数提案、Python 参数预览、用户确认、工具成功与执行完成](docs/images/careeragent-v0-8-sanitized-confirmed-update.png)

## 数据流

```text
启动 main.py
→ 加载并验证用户
→ 选择 advice、job 或 update
├─ advice：千问调用只读工具 → 生成建议和sources → Python核对来源
├─ job：千问调用三个只读工具 → Python计算匹配与可信事实 → 模型生成未验证解释 → Python核对状态和来源
├─ update：千问生成参数提案 → Python验证 → 用户确认 → 执行或取消
├─ evaluation：加载脱敏案例和夹具 → 临时数据 → 模型替身运行Agent → 汇总指标
└─ local API：固定服务端文件 → Python确定性匹配 → trusted_facts → 只读HTTP响应

独立私有入口：明确指定手工脱敏 JSON → 校验 → 同一输入快照 → Python匹配与可信事实
                                      → 可选人工预设核对 → 终端或本机私有页面展示
```

## 项目边界

- 建议流程中，千问可以选择只读工具；写入流程仍由程序和用户共同控制。
- `requested_tools` 表示模型提出调用，`used_tools` 表示 Python 已实际执行；取消时后者为空，确认执行后才包含写入工具。
- 常规 `/demo` 使用固定脱敏案例；V1.7 私有入口独立读取调用者明确指定的手工脱敏 JSON。没有 RAG、多 Agent、自动岗位搜索或自动投递。
- `used_tools` 记录实际执行过的工具；`trace` 同时记录模型决策和程序动作。
- V1.3 API 只提供本地脱敏数据的只读访问和确定性分析，不包含身份系统、云部署或真实候选人数据。
- V1.7 允许本机分析人工脱敏的真实来源声明，但不证明声明真实，不自动升级 `verified`，也不判断学历、届别或录用资格。私有服务不是候选人管理系统，不能用于公网。
- V1.2 安全与评估结果来自固定脱敏数据和模型替身，不冒充真实模型红队测试结论；`0/4` 可信事实泄漏也不等于完整幻觉治理。
