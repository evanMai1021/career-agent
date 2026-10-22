"""同源资料接口；继承导入服务本机边界，不代理旧服务。"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from career_agent.imports.text_json_formatter import FormatError, read_json
from career_agent.paths import WEB_ROOT
from career_agent.services.private_case_server import PRIVATE_HEADERS
from career_agent.workbench.models import (
    AnalysisScope, AnalyseVersions, ConfirmVersion, CreateDocument, CreateProfile, DocumentScope, ExtractScope, SaveDraft, Scope,
    AcceptProposal, CancelChat, ConversationScope, NewConversation, PreviewChat, SendChat,
    SavePreferences, CompareJobs, ComparisonScope, SetJobState, NewTaskPreview, ConfirmTasks, ActionScope, EditTask, MergeTasks,
    StartTimer, ControlTimer, TimerScope,
)
from career_agent.workbench.storage import StoreError


HEADER = "local-workbench"
MAX_BODY = 256 * 1024


def install_workbench(app, store, import_lock=None, chat_mode="disabled", chat_provider=None, chat_timeout=25):
    from career_agent.workbench.chat_storage import ChatStore
    from career_agent.workbench.chat_model import ChatRunner
    from career_agent.workbench.tracking import TrackingStore
    store.interrupt_runs()
    chat = ChatStore(store, chat_mode)
    tracking = TrackingStore(store)
    from career_agent.workbench.timing import TimerStore
    timing = TimerStore(store)
    runner = ChatRunner(chat, chat_provider, chat_timeout)
    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous_lifespan(application) as state:
            try:
                yield state
            finally:
                await runner.shutdown()
    app.router.lifespan_context = lifespan
    import_lock = import_lock or asyncio.Lock()
    app.state.workbench_enabled = True

    @app.get("/workspace", response_class=HTMLResponse, include_in_schema=False)
    def page():
        try:
            return HTMLResponse((WEB_ROOT / "career_workspace.html").read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            raise HTTPException(503, "工作台页面暂不可用。") from None

    @app.middleware("http")
    async def workbench_header(request, call_next):
        if request.url.path.startswith("/workspace/api/") and request.headers.get("x-careeragent-workspace") != HEADER:
            return JSONResponse({"detail": "工作台请求不符合约定。"}, status_code=403, headers=PRIVATE_HEADERS)
        return await call_next(request)

    @app.get("/workspace/api/profiles", include_in_schema=False)
    async def profiles():
        try:
            return {"profiles": await run_in_threadpool(store.profiles)}
        except StoreError as error:
            return JSONResponse({"detail": str(error)}, status_code=error.status)

    async def command(request, model, operation):
        if request.headers.get("content-type") != "application/json":
            return JSONResponse({"detail": "工作台只接受JSON请求。"}, status_code=415)
        async def read():
            data = bytearray()
            async for part in request.stream():
                data.extend(part)
                if len(data) > MAX_BODY:
                    raise HTTPException(413, "资料请求过大，请拆分后操作。")
            return read_json(data.decode("utf-8"), code="input")
        try:
            payload = await asyncio.wait_for(read(), timeout=15)
            if not isinstance(payload, dict):
                raise ValueError()
            for key in ("confirmed", "storage_consent", "analysis_confirmed"):
                if key in model.model_fields and payload.get(key) is not True:
                    raise ValueError()
            value = model.model_validate(payload)
            return await run_in_threadpool(operation, value)
        except StoreError as error:
            return JSONResponse({"detail": str(error)}, status_code=error.status)
        except (ValidationError, FormatError, ValueError, UnicodeError, RecursionError):
            return JSONResponse({"detail": "资料未通过校验；请检查必填项、日期、长度及脱敏内容。当前编辑未被覆盖。"}, status_code=422)
        except (TimeoutError, ClientDisconnect):
            return JSONResponse({"detail": "请求传输未完成；请保留编辑后重试。"}, status_code=408)

    @app.post("/workspace/api/profiles", include_in_schema=False)
    async def create_profile(request: Request):
        return await command(request, CreateProfile, store.create_profile)

    @app.post("/workspace/api/overview", include_in_schema=False)
    async def overview(request: Request):
        return await command(request, Scope, lambda r: {"documents": store.overview(r.profile_id)})

    @app.post("/workspace/api/documents", include_in_schema=False)
    async def create_document(request: Request):
        return await command(request, CreateDocument, store.create_document)

    @app.post("/workspace/api/document", include_in_schema=False)
    async def document(request: Request):
        return await command(request, DocumentScope, lambda r: store.document(r.profile_id, r.document_id))

    @app.post("/workspace/api/drafts", include_in_schema=False)
    async def save_draft(request: Request):
        return await command(request, SaveDraft, store.save_draft)

    @app.post("/workspace/api/versions", include_in_schema=False)
    async def confirm_version(request: Request):
        return await command(request, ConfirmVersion, store.confirm_version)

    @app.post("/workspace/api/analysis-catalog", include_in_schema=False)
    async def catalog(request: Request):
        return await command(request, Scope, lambda r: {"versions": store.analysis_catalog(r.profile_id)})

    @app.post("/workspace/api/analyses", include_in_schema=False)
    async def analyse(request: Request):
        return await command(request, AnalyseVersions, store.analyse_versions)

    @app.post("/workspace/api/analysis-history", include_in_schema=False)
    async def history(request: Request):
        return await command(request, Scope, lambda r: {"analyses": store.analysis_history(r.profile_id)})

    @app.post("/workspace/api/analysis", include_in_schema=False)
    async def analysis(request: Request):
        return await command(request, AnalysisScope, lambda r: store.analysis(r.profile_id, r.analysis_id))

    @app.get("/workspace/api/chat-config", include_in_schema=False)
    async def chat_config():
        return {"mode": chat_mode, "real_model_enabled": chat_mode == "qwen"}

    @app.post("/workspace/api/conversations", include_in_schema=False)
    async def create_conversation(request: Request):
        return await command(request, NewConversation, chat.create)

    @app.post("/workspace/api/conversation-list", include_in_schema=False)
    async def conversation_list(request: Request):
        return await command(request, Scope, lambda r: {"conversations": chat.listing(r.profile_id)})

    @app.post("/workspace/api/conversation", include_in_schema=False)
    async def conversation(request: Request):
        return await command(request, ConversationScope, chat.detail)

    @app.post("/workspace/api/chat-preview", include_in_schema=False)
    async def chat_preview(request: Request):
        return await command(request, PreviewChat, chat.preview)

    @app.post("/workspace/api/chat-send", include_in_schema=False)
    async def chat_send(request: Request):
        result = await command(request, SendChat, chat.start)
        if isinstance(result, dict):
            runner.schedule(result["run_id"])
        return result

    @app.post("/workspace/api/chat-cancel", include_in_schema=False)
    async def chat_cancel(request: Request):
        return await command(request, CancelChat, chat.cancel)

    @app.post("/workspace/api/proposal-confirm", include_in_schema=False)
    async def proposal_confirm(request: Request):
        return await command(request, AcceptProposal, chat.accept)

    @app.post("/workspace/api/actions", include_in_schema=False)
    async def actions(request: Request):
        return await command(request, Scope, lambda r: {"actions": chat.actions(r.profile_id)})

    @app.post("/workspace/api/preferences", include_in_schema=False)
    async def preferences(request: Request):
        return await command(request, Scope, lambda r: tracking.preferences(r.profile_id))

    @app.post("/workspace/api/preferences-save", include_in_schema=False)
    async def preferences_save(request: Request):
        return await command(request, SavePreferences, tracking.save_preferences)

    @app.post("/workspace/api/comparisons", include_in_schema=False)
    async def compare(request: Request):
        return await command(request, CompareJobs, tracking.compare)

    @app.post("/workspace/api/comparison-list", include_in_schema=False)
    async def comparison_list(request: Request):
        return await command(request, Scope, lambda r: {"comparisons": tracking.comparisons(r.profile_id)})

    @app.post("/workspace/api/comparison", include_in_schema=False)
    async def comparison(request: Request):
        return await command(request, ComparisonScope, tracking.comparison)

    @app.post("/workspace/api/jobs", include_in_schema=False)
    async def jobs(request: Request):
        return await command(request, Scope, lambda r: {"jobs": tracking.jobs(r.profile_id)})

    @app.post("/workspace/api/job-state", include_in_schema=False)
    async def job_state(request: Request):
        return await command(request, SetJobState, tracking.set_job_state)

    @app.post("/workspace/api/job-history", include_in_schema=False)
    async def job_history(request: Request):
        return await command(request, DocumentScope, lambda r: {"events": tracking.job_history(r)})

    @app.post("/workspace/api/task-preview", include_in_schema=False)
    async def task_preview(request: Request):
        return await command(request, NewTaskPreview, tracking.preview_tasks)

    @app.post("/workspace/api/task-confirm", include_in_schema=False)
    async def task_confirm(request: Request):
        return await command(request, ConfirmTasks, tracking.confirm_tasks)

    @app.post("/workspace/api/task-edit", include_in_schema=False)
    async def task_edit(request: Request):
        return await command(request, EditTask, tracking.edit_task)

    @app.post("/workspace/api/task-merge", include_in_schema=False)
    async def task_merge(request: Request):
        return await command(request, MergeTasks, tracking.merge_tasks)

    @app.post("/workspace/api/task-history", include_in_schema=False)
    async def task_history(request: Request):
        return await command(request, ActionScope, lambda r: {"events": tracking.task_history(r)})

    @app.post("/workspace/api/timers", include_in_schema=False)
    async def timers(request: Request):
        return await command(request, Scope, lambda r: timing.listing(r.profile_id))

    @app.post("/workspace/api/timer-start", include_in_schema=False)
    async def timer_start(request: Request):
        return await command(request, StartTimer, timing.start)

    @app.post("/workspace/api/timer-control", include_in_schema=False)
    async def timer_control(request: Request):
        return await command(request, ControlTimer, timing.control)

    @app.post("/workspace/api/timer-notify", include_in_schema=False)
    async def timer_notify(request: Request):
        return await command(request, TimerScope, lambda r: timing.notify(r.profile_id, r.timer_id))

    @app.post("/workspace/api/extract", include_in_schema=False)
    async def extract(request: Request):
        from career_agent.services.file_import_server import _read_upload
        from career_agent.imports.file_importer import FORMATS, FileImportError, extract_document
        kind = request.headers.get("x-file-format", "")
        if kind not in FORMATS or request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(415, "请选择PDF、TXT或DOCX文件。")
        try:
            revision = request.headers.get("x-draft-revision", "")
            if not revision.isascii() or not revision.isdecimal() or len(revision) > 10:
                raise ValueError()
            scope = ExtractScope(profile_id=request.headers.get("x-profile-id", ""),
                                 document_id=request.headers.get("x-document-id", ""), revision=int(revision))
            await run_in_threadpool(store.check_extract_scope, scope)
            if import_lock.locked():
                raise HTTPException(503, "已有文件正在提取，请稍后重试。")
            async with import_lock:
                content = await asyncio.wait_for(_read_upload(request), 15)
                result = await run_in_threadpool(extract_document, content, kind)
                await run_in_threadpool(store.check_extract_scope, scope)
                return {**result, "target": scope.model_dump()}
        except StoreError as error:
            raise HTTPException(error.status, str(error)) from None
        except FileImportError as error:
            status = 413 if error.code in {"size", "limit"} else 503 if error.code == "resource" else 408 if error.code == "timeout" else 422
            raise HTTPException(status, str(error)) from None
        except (TimeoutError, ClientDisconnect):
            raise HTTPException(408, "提取未完成，原草稿未改变。") from None
        except (ValueError, ValidationError):
            raise HTTPException(422, "提取目标无效，请重新选择当前资料。") from None
