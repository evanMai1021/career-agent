"""同源资料接口；继承导入服务本机边界，不代理旧服务。"""

import asyncio
from contextlib import asynccontextmanager
from urllib.parse import unquote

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


def install_workbench(app, store, import_lock=None, chat_mode="disabled", chat_provider=None, chat_timeout=25,
                      free_chat_provider=None, research_searcher=None, research_reader=None, lifecycle_clock=None):
    from career_agent.workbench.chat_storage import ChatStore
    from career_agent.workbench.chat_model import ChatRunner
    from career_agent.workbench.tracking import TrackingStore
    from career_agent.workbench.free_chat import (
        FreeChatStore, FreeChatRunner, NewFreeChat, FreeConversation, FreeSend, FreeRun, FreeEvents,
    )
    from career_agent.workbench.free_operations import ConfirmLocalPreview, FreeOperations, LocalCommand, LocalPreview
    from career_agent.workbench.free_memory import FreeMemory, MemoryPreview
    from career_agent.workbench.free_research import FreeResearch, ResearchPreview
    from career_agent.workbench.study import (
        PlanRevision, PlanScope, StudyAdjust, StudyConfirm, StudyGenerate, StudyLog, StudyPreview, StudyStore, StudyTimer,
    )
    from career_agent.workbench.lifecycle import Lifecycle, PinItem, ReminderControl, ReminderPoll, RetentionConfirm, RetentionPreview, RetentionSettings
    from career_agent.workbench.free_attachments import (
        AttachmentPage, AttachmentSendPreview, EditAttachmentPage, FreeAttachments, MAX_FILE_BYTES,
        SelectedAttachmentPage, UploadAttachment, attachment_capabilities,
    )
    store.interrupt_runs()
    chat = ChatStore(store, chat_mode)
    tracking = TrackingStore(store)
    from career_agent.workbench.timing import TimerStore
    timing = TimerStore(store)
    study = StudyStore(store,tracking,timing)
    lifecycle = Lifecycle(store,lifecycle_clock)
    free_operations = FreeOperations(store, tracking, timing, study)
    runner = ChatRunner(chat, chat_provider, chat_timeout)
    free_chat = FreeChatStore(store, chat_mode)
    free_memory = FreeMemory(store)
    free_attachments = FreeAttachments(store, free_chat)
    attachment_lock = asyncio.Lock()
    free_runner = FreeChatRunner(free_chat, chat_timeout, free_chat_provider)
    free_chat.interrupt()
    free_research = FreeResearch(store,chat_mode,research_searcher,research_reader)
    free_research.interrupt()
    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous_lifespan(application) as state:
            try:
                yield state
            finally:
                try:
                    await free_research.shutdown()
                finally:
                    try:
                        await free_runner.shutdown()
                    finally:
                        await runner.shutdown()
    app.router.lifespan_context = lifespan
    import_lock = import_lock or asyncio.Lock()
    app.state.workbench_enabled = True

    def workbench_page(filename, error, current):
        try:
            html = (WEB_ROOT / filename).read_text(encoding="utf-8")
            style = (WEB_ROOT / "workbench_theme.css").read_text(encoding="utf-8")
            script = (WEB_ROOT / "lifecycle_notice.js").read_text(encoding="utf-8")
            links = []
            for path, label in (
                ("/workspace", "求职工作台"),
                ("/workspace/chat", "自由聊天"),
                ("/workspace/study", "学习计划"),
                ("/workspace/retention", "提醒与回收站"),
            ):
                selected = ' aria-current="page"' if path == current else ""
                links.append(f'<a href="{path}"{selected}>{label}</a>')
            navigation = '<nav class="ca-nav" aria-label="主要导航">' + "".join(links) + "</nav>"
            html = html.replace("<!-- workbench navigation -->", navigation, 1)
            html = html.replace("</head>", f"<style>{style}</style></head>", 1)
            html = html.replace("</body>", f"<script>{script}</script></body>", 1)
            return HTMLResponse(html)
        except (OSError,UnicodeError):
            raise HTTPException(503,error) from None

    @app.get("/workspace", response_class=HTMLResponse, include_in_schema=False)
    def page():
        return workbench_page("career_workspace.html", "工作台页面暂不可用。", "/workspace")

    @app.get("/workspace/chat", response_class=HTMLResponse, include_in_schema=False)
    def free_chat_page():
        return workbench_page("career_chat.html", "自由聊天页面暂不可用。", "/workspace/chat")

    @app.get("/workspace/study", response_class=HTMLResponse, include_in_schema=False)
    def study_page():
        return workbench_page("career_study.html", "学习计划页面暂不可用。", "/workspace/study")

    @app.get("/workspace/retention",response_class=HTMLResponse,include_in_schema=False)
    def lifecycle_page():
        return workbench_page("career_retention.html", "提醒与回收站页面暂不可用。", "/workspace/retention")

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

    @app.post("/workspace/api/free-chat/new", include_in_schema=False)
    async def free_new(request: Request):
        return await command(request, NewFreeChat, free_chat.create)

    @app.post("/workspace/api/study/list", include_in_schema=False)
    async def study_list(request: Request):
        return await command(request, Scope, study.list)

    @app.post("/workspace/api/retention/view",include_in_schema=False)
    async def retention_view(request: Request):
        return await command(request,Scope,lifecycle.view)

    @app.post("/workspace/api/retention/settings",include_in_schema=False)
    async def retention_settings(request: Request):
        return await command(request,RetentionSettings,lifecycle.save)

    @app.post("/workspace/api/retention/pin",include_in_schema=False)
    async def retention_pin(request: Request):
        return await command(request,PinItem,lifecycle.pin)

    @app.post("/workspace/api/retention/preview",include_in_schema=False)
    async def retention_preview(request: Request):
        return await command(request,RetentionPreview,lifecycle.preview)

    @app.post("/workspace/api/retention/confirm",include_in_schema=False)
    async def retention_confirm(request: Request):
        return await command(request,RetentionConfirm,lifecycle.confirm)

    @app.post("/workspace/api/retention/poll",include_in_schema=False)
    async def retention_poll(request: Request):
        return await command(request,ReminderPoll,lifecycle.poll)

    @app.post("/workspace/api/retention/reminder",include_in_schema=False)
    async def retention_reminder(request: Request):
        return await command(request,ReminderControl,lifecycle.reminder_control)

    @app.post("/workspace/api/study/generate", include_in_schema=False)
    async def study_generate(request: Request):
        return await command(request, StudyGenerate, study.generate)

    @app.post("/workspace/api/study/preview", include_in_schema=False)
    async def study_preview(request: Request):
        return await command(request, StudyPreview, study.preview)

    @app.post("/workspace/api/study/confirm", include_in_schema=False)
    async def study_confirm(request: Request):
        return await command(request, StudyConfirm, study.confirm)

    @app.post("/workspace/api/study/view", include_in_schema=False)
    async def study_view(request: Request):
        return await command(request, PlanScope, study.view)

    @app.post("/workspace/api/study/history", include_in_schema=False)
    async def study_history(request: Request):
        return await command(request, PlanRevision, study.history)

    @app.post("/workspace/api/study/adjust", include_in_schema=False)
    async def study_adjust(request: Request):
        return await command(request, StudyAdjust, study.adjust)

    @app.post("/workspace/api/study/log", include_in_schema=False)
    async def study_log(request: Request):
        return await command(request, StudyLog, study.log)

    @app.post("/workspace/api/study/timer", include_in_schema=False)
    async def study_timer(request: Request):
        return await command(request, StudyTimer, study.timer)

    @app.post("/workspace/api/free-chat/list", include_in_schema=False)
    async def free_list(request: Request):
        return await command(request, Scope, free_chat.list)

    @app.post("/workspace/api/free-chat/view", include_in_schema=False)
    async def free_view(request: Request):
        return await command(request, FreeConversation, free_chat.view)

    @app.post("/workspace/api/free-chat/send", include_in_schema=False)
    async def free_send(request: Request):
        result = await command(request, FreeSend, free_chat.start)
        if isinstance(result, dict):
            free_runner.schedule(result["run_id"])
        return result

    @app.post("/workspace/api/free-chat/events", include_in_schema=False)
    async def free_events(request: Request):
        return await command(request, FreeEvents, free_chat.events)

    @app.post("/workspace/api/free-chat/local", include_in_schema=False)
    async def free_local(request: Request):
        return await command(request, LocalCommand, free_operations.start)

    @app.post("/workspace/api/free-chat/local-confirm", include_in_schema=False)
    async def free_local_confirm(request: Request):
        return await command(request, ConfirmLocalPreview, free_operations.confirm)

    @app.post("/workspace/api/free-chat/local-cancel", include_in_schema=False)
    async def free_local_cancel(request: Request):
        return await command(request, LocalPreview, free_operations.cancel)

    @app.post("/workspace/api/free-chat/research-preview", include_in_schema=False)
    async def free_research_preview(request: Request):
        return await command(request, ResearchPreview, free_research.preview)

    @app.post("/workspace/api/free-chat/research-confirm", include_in_schema=False)
    async def free_research_confirm(request: Request):
        result = await command(request, ConfirmLocalPreview, free_research.confirm)
        if isinstance(result,dict) and result["scheduled"]:
            free_research.schedule(result["id"])
        return result

    @app.post("/workspace/api/free-chat/research-status", include_in_schema=False)
    async def free_research_status(request: Request):
        return await command(request, LocalPreview, free_research.status)

    @app.post("/workspace/api/free-chat/memory-preview", include_in_schema=False)
    async def free_memory_preview(request: Request):
        return await command(request, MemoryPreview, free_memory.preview)

    @app.post("/workspace/api/free-chat/memory-confirm", include_in_schema=False)
    async def free_memory_confirm(request: Request):
        return await command(request, ConfirmLocalPreview, free_memory.confirm)

    @app.get("/workspace/api/free-chat/attachment-config", include_in_schema=False)
    async def free_attachment_config():
        return attachment_capabilities()

    @app.post("/workspace/api/free-chat/attachment", include_in_schema=False)
    async def free_attachment_upload(request: Request):
        from career_agent.services.file_import_server import _read_upload
        if (request.headers.get("content-type") != "application/octet-stream"
                or request.headers.get("x-attachment-consent") != "true"):
            raise HTTPException(415, "请确认在本机保存原件，并按附件格式上传。")
        try:
            scope = UploadAttachment(
                profile_id=request.headers.get("x-profile-id",""),
                conversation_id=request.headers.get("x-conversation-id",""),
                operation_id=request.headers.get("x-operation-id",""),
                filename=unquote(request.headers.get("x-attachment-name",""),errors="strict"))
            await run_in_threadpool(free_attachments.allowed,scope)
            if attachment_lock.locked():
                raise HTTPException(503,"另一个附件正在处理，请稍后重试。")
            async with attachment_lock:
                data = await asyncio.wait_for(_read_upload(request,MAX_FILE_BYTES,too_large="附件不能超过 10 MiB。"),20)
                return await run_in_threadpool(free_attachments.upload,scope,data)
        except StoreError as error:
            raise HTTPException(error.status,str(error)) from None
        except (TimeoutError,ClientDisconnect):
            raise HTTPException(408,"附件传输未完成，未确认保存。") from None
        except (ValueError,UnicodeError):
            raise HTTPException(422,"附件名称或聊天归属无效。") from None

    @app.post("/workspace/api/free-chat/attachment-page", include_in_schema=False)
    async def free_attachment_page(request: Request):
        return await command(request, AttachmentPage, free_attachments.page)

    @app.post("/workspace/api/free-chat/attachment-edit", include_in_schema=False)
    async def free_attachment_edit(request: Request):
        return await command(request, EditAttachmentPage, free_attachments.edit)

    @app.post("/workspace/api/free-chat/attachment-preview", include_in_schema=False)
    async def free_attachment_preview(request: Request):
        return await command(request, AttachmentSendPreview, free_attachments.preview)

    @app.post("/workspace/api/free-chat/attachment-document", include_in_schema=False)
    async def free_attachment_document(request: Request):
        return await command(request, SelectedAttachmentPage, free_attachments.document_preview)

    @app.post("/workspace/api/free-chat/stop", include_in_schema=False)
    async def free_stop(request: Request):
        def stop(scope):
            return {**free_chat.cancel(scope), "run_id": scope.run_id}
        result = await command(request, FreeRun, stop)
        if isinstance(result, dict) and result["status"] == "cancelled":
            free_runner.cancel(result["run_id"])
        return result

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
        from career_agent.workbench.model_provider import public_model_info
        try:
            model_info = public_model_info()
        except (NotImplementedError, ValueError):
            model_info = None
        return {"mode": chat_mode, "real_model_enabled": chat_mode == "qwen", "model_config": model_info}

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
