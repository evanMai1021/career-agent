"""同源资料接口；继承导入服务本机边界，不代理旧服务。"""

import asyncio

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from career_agent.imports.text_json_formatter import FormatError, read_json
from career_agent.paths import WEB_ROOT
from career_agent.services.private_case_server import PRIVATE_HEADERS
from career_agent.workbench.models import (
    ConfirmVersion, CreateDocument, CreateProfile, DocumentScope, SaveDraft, Scope,
)
from career_agent.workbench.storage import StoreError


HEADER = "local-workbench"
MAX_BODY = 256 * 1024


def install_workbench(app, store):
    store.interrupt_runs()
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
            for key in ("confirmed", "storage_consent"):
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
