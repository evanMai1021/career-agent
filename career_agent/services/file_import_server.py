"""本机文件文字预览与确认后的草稿分析；没有保存接口。"""

import asyncio
import ipaddress
from career_agent.paths import WEB_ROOT
import sys

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
import uvicorn

from career_agent.imports.file_importer import ERRORS, FORMATS, MAX_FILE_BYTES, FileImportError, extract_document
from career_agent.services.private_case_runner import PrivateCaseError, SafeArgumentParser, analyse_private_case
from career_agent.services.private_case_server import PRIVATE_HEADERS
from career_agent.services.workspace import page_navigation, render_navigation
from career_agent.imports.text_json_formatter import (
    FormatError, MAX_FORMAT_BODY, format_corrected_text, read_json, validate_draft,
)

PAGE_FILE = WEB_ROOT / "file_import.html"
IMPORT_HEADER = "local-preview"
UPLOAD_SECONDS = 15


async def _read_upload(request, limit=MAX_FILE_BYTES, *, too_large=None):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(status_code=413, detail=too_large or (ERRORS["size"] if limit==MAX_FILE_BYTES else "JSON 请求超过格式化大小限制。"))
        body.extend(chunk)
    return bytes(body)


def create_import_app(*, port=8002, enable_model_format=False, workspace_enabled=False, workspace_data_dir=None,
                      workspace_chat_mode="disabled", chat_provider=None, chat_timeout=25, free_chat_provider=None,
                      research_searcher=None, research_reader=None, lifecycle_clock=None):
    if type(port) is not int or not 1 <= port <= 65535:
        raise PrivateCaseError("端口无效。")
    if type(enable_model_format) is not bool:
        raise PrivateCaseError("模型格式化开关无效。")
    if type(workspace_enabled) is not bool or (workspace_data_dir is not None and not workspace_enabled):
        raise PrivateCaseError("须显式启用工作台后才可指定资料目录。")
    if workspace_chat_mode not in {"disabled", "fixture", "qwen"} or (workspace_chat_mode != "disabled" and not workspace_enabled):
        raise PrivateCaseError("聊天模式须配合工作台显式启用。")
    if workspace_data_dir is not None and not str(workspace_data_dir).strip():
        raise PrivateCaseError("资料目录不能为空。")
    app = FastAPI(title="CareerAgent Local Text Import", docs_url=None, redoc_url=None, openapi_url=None)
    busy = asyncio.Lock()

    @app.middleware("http")
    async def local_boundary(request, call_next):
        try:
            local = request.client is not None and ipaddress.ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        origin = f"http://127.0.0.1:{port}"
        if (not local or request.headers.get("host") != f"127.0.0.1:{port}"
                or request.headers.get("origin", origin) != origin
                or (request.headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}
                    and not (getattr(app.state, "workspace", None) is not None
                             and page_navigation(request, {"/", "/import"} | ({"/workspace", "/workspace/chat", "/workspace/study", "/workspace/retention"} if workspace_enabled else set()))))
                or any(name in request.headers for name in ("forwarded", "x-forwarded-for", "x-forwarded-host"))):
            response = JSONResponse({"detail": "仅接受本机同源访问。"}, status_code=403)
        elif request.query_params:
            response = JSONResponse({"detail": "不接受查询参数。"}, status_code=422)
        elif request.url.path in {"/imports/text", "/imports/format-json", "/imports/validate-json", "/imports/analyses"} and request.headers.get("x-careeragent-import") != IMPORT_HEADER:
            response = JSONResponse({"detail": "导入请求不符合约定。"}, status_code=403)
        else:
            response = await call_next(request)
        response.headers.update(PRIVATE_HEADERS)
        return response

    @app.get("/import", response_class=HTMLResponse)
    def page():
        try:
            page_text = PAGE_FILE.read_text(encoding="utf-8")
            if enable_model_format:
                page_text = page_text.replace("const MODEL_ENABLED=false;", "const MODEL_ENABLED=true;")
            if workspace_enabled:
                page_text = page_text.replace("<body>", '<body><p style="padding:12px 24px"><a href="/workspace">返回求职工作台（本机资料保存与版本）</a></p>', 1)
            return HTMLResponse(render_navigation(page_text, getattr(app.state, "workspace", None), "import"))
        except (OSError, UnicodeError):
            raise HTTPException(status_code=503, detail="导入页面暂不可用。") from None

    @app.get("/workspace/prototype", response_class=HTMLResponse, include_in_schema=False)
    def workspace_prototype():
        """仅展示可丢弃内存原型；没有工作台资料接口或存储。"""
        try:
            return HTMLResponse((WEB_ROOT / "career_workspace_prototype.html").read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            raise HTTPException(status_code=503, detail="工作台原型暂不可用。") from None

    @app.post("/imports/text")
    async def import_text(request: Request):
        kind = request.headers.get("x-file-format", "")
        if kind not in FORMATS or request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(status_code=415, detail=ERRORS["type"])
        length = request.headers.get("content-length")
        if length is not None:
            if not length.isascii() or not length.isdecimal():
                raise HTTPException(status_code=422, detail="请求参数无效。")
            if len(length) > 10 or int(length) > MAX_FILE_BYTES:
                raise HTTPException(status_code=413, detail=ERRORS["size"])
        if busy.locked():
            raise HTTPException(status_code=503, detail="已有导入正在处理，请稍后重试。")
        async with busy:
            try:
                content = await asyncio.wait_for(_read_upload(request), timeout=UPLOAD_SECONDS)
                return await run_in_threadpool(extract_document, content, kind)
            except (TimeoutError, ClientDisconnect):
                raise HTTPException(status_code=408, detail="文件传输未完成，请重新选择后重试。") from None
            except FileImportError as error:
                status = 413 if error.code in {"size", "limit"} else 503 if error.code == "resource" else 422
                if error.code == "timeout":
                    status = 408
                raise HTTPException(status_code=status, detail=str(error)) from None

    async def read_payload(request):
        if request.headers.get("content-type") != "application/json":
            raise HTTPException(status_code=415, detail="仅接受约定的 JSON 请求。")
        try:
            raw = await asyncio.wait_for(_read_upload(request,MAX_FORMAT_BODY),timeout=UPLOAD_SECONDS)
            return read_json(raw.decode("utf-8"),code="input")
        except (TimeoutError,ClientDisconnect):
            raise HTTPException(status_code=408,detail="请求传输未完成，请重试。") from None
        except (UnicodeError,FormatError):
            raise FormatError("input") from None

    def format_error_response(error):
        status = 503 if error.code == "model" else 408 if error.code == "timeout" else 422
        body = {"detail": str(error), "error_code": error.code}
        if error.field_errors:
            body["field_errors"] = error.field_errors
        return JSONResponse(body, status_code=status)

    @app.post("/imports/format-json")
    async def format_json(request: Request):
        if not enable_model_format:
            raise HTTPException(status_code=403,detail="模型格式化未启用；纯文本提取仍可使用。")
        if busy.locked():
            raise HTTPException(status_code=503,detail="已有操作正在处理，请稍后重试。")
        async with busy:
            try:
                payload = await read_payload(request)
                return await run_in_threadpool(format_corrected_text,payload)
            except FormatError as error:
                return format_error_response(error)

    @app.post("/imports/validate-json")
    async def validate_json(request: Request):
        try:
            payload = await read_payload(request)
            if not isinstance(payload,dict) or set(payload) != {"draft"}:
                raise FormatError("json")
            return validate_draft(payload["draft"])
        except FormatError as error:
            return format_error_response(error)

    @app.post("/imports/analyses")
    async def analyse_draft(request: Request):
        try:
            payload = await read_payload(request)
            if set(payload) != {"draft", "analysis_confirmed"} or payload["analysis_confirmed"] is not True:
                raise FormatError("input")
            validated = validate_draft(payload["draft"])
            if not validated["schema_valid"]:
                return JSONResponse({"detail": "岗位和候选人资料必须完整提供，请补充后重新校验。",
                                     "error_code": "incomplete"}, status_code=422)
        except FormatError as error:
            return format_error_response(error)
        # 验证和分析使用同一份内存草稿；不读取案例文件、保存或调用模型。
        try:
            report = await run_in_threadpool(analyse_private_case, validated["draft"])
        except Exception:
            return JSONResponse({"detail": "本机分析暂不可用，未生成可展示结果。",
                                 "error_code": "analysis"}, status_code=503)
        return {"report": report, "analysis_performed": True, "saved": False}

    if workspace_enabled:
        from career_agent.workbench.api import install_workbench
        from career_agent.workbench.storage import WorkspaceStore, default_data_dir
        install_workbench(app, WorkspaceStore(workspace_data_dir if workspace_data_dir is not None else default_data_dir()), busy,
                          workspace_chat_mode, chat_provider, chat_timeout, free_chat_provider,
                          research_searcher, research_reader, lifecycle_clock)
    return app


def main(argv=None):
    parser = SafeArgumentParser(description="本机文件文字导入；完整 JSON 确认后可离线分析，无保存接口。")
    parser.add_argument("--port", type=int, default=8002)
    parser.add_argument("--enable-model-format",action="store_true",help="允许确认后将脱敏校对文字发送到已有千问服务（产生API用量）。")
    parser.add_argument("--workspace", action="store_true", help="启用本机工作台与SQLite保存；不启用聊天模型。")
    parser.add_argument("--workspace-data-dir", help="工作台资料目录；默认本机LOCALAPPDATA下CareerAgent目录。")
    parser.add_argument("--workspace-chat-mode", choices=("disabled", "fixture", "qwen"), default="disabled", help="独立聊天开关：关闭/本机替身/千问（每次发送仍须预览确认，可能收费）。")
    try:
        args = parser.parse_args(argv)
        app = create_import_app(port=args.port, enable_model_format=args.enable_model_format,
                                workspace_enabled=args.workspace, workspace_data_dir=args.workspace_data_dir,
                                workspace_chat_mode=args.workspace_chat_mode)
    except ValueError:
        print("启动失败：参数无效，使用 --help 查看用法。", file=sys.stderr)
        return 2
    print(f"本机文件导入：http://127.0.0.1:{args.port}/import；按 Ctrl+C 停止。")
    if args.workspace:
        print(f"本机工作台：http://127.0.0.1:{args.port}/workspace；聊天模式：{args.workspace_chat_mode}，每次发送另行确认。")
        print(f"自由聊天：http://127.0.0.1:{args.port}/workspace/chat")
    print("先用虚构或脱敏文件；无身份验证，不用于共享电脑、公网或代理。旧导入页分析不保存；工作台保存须显式启用并确认留存范围。")
    if args.enable_model_format:
        print("已启用可选千问 JSON 整理；仅点击并同意外发后发送校对文字，可能产生费用，结果待复核。")
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
