"""统一启动时的页面入口与导航；配置只有端口和开关，不携带用户资料。"""

from dataclasses import asdict, dataclass
from html import escape
import ipaddress
import json

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from career_agent.paths import WEB_ROOT


ROUTES = {"demo": "/demo", "import": "/import", "private": "/private"}
LABELS = {"demo": "模拟演示", "import": "文件导入与当前草稿分析", "private": "指定 JSON 资料快照"}


@dataclass(frozen=True)
class WorkspaceConfig:
    demo_port: int
    import_port: int
    private_port: int | None = None
    model_enabled: bool = False
    workbench_enabled: bool = False

    def __post_init__(self):
        ports = [self.demo_port, self.import_port]
        if self.private_port is not None:
            ports.append(self.private_port)
        if (any(type(port) is not int or not 1 <= port <= 65535 for port in ports)
                or len(set(ports)) != len(ports)
                or type(self.model_enabled) is not bool
                or type(self.workbench_enabled) is not bool):
            raise ValueError("页面启动配置无效。")

    def port(self, key):
        return getattr(self, f"{key}_port")

    def url(self, key):
        port = self.port(key)
        return None if port is None else f"http://127.0.0.1:{port}{ROUTES[key]}"

    def encode(self):
        data = {"demo_port": self.demo_port, "import_port": self.import_port,
                "private_port": self.private_port, "model_enabled": self.model_enabled}
        if self.workbench_enabled:
            data["workbench_enabled"] = True
        return json.dumps(data, separators=(",", ":"))

    @classmethod
    def decode(cls, value):
        if not isinstance(value, str) or len(value) > 256:
            raise ValueError("页面启动配置无效。")
        data = json.loads(value)
        base_keys = {"demo_port", "import_port", "private_port", "model_enabled"}
        if not isinstance(data, dict) or not base_keys <= set(data) or not set(data) <= (base_keys | {"workbench_enabled"}):
            raise ValueError("页面启动配置无效。")
        return cls(**data)


def page_navigation(request, page_paths):
    """仅放行同站顶层 HTML 跳转；跨端口 fetch、表单和资料 API 不适用。"""
    return (request.method == "GET" and request.url.path in page_paths
            and request.headers.get("sec-fetch-site") == "same-site"
            and request.headers.get("sec-fetch-mode") == "navigate"
            and request.headers.get("sec-fetch-dest") == "document")


def render_navigation(content, config, current):
    if config is None:
        return content
    links = ['<a href="/">功能首页</a>']
    for key, label in LABELS.items():
        url = config.url(key)
        if url is None:
            links.append(f'<span aria-disabled="true">{label}（未启用）</span>')
        elif key == current:
            links.append(f'<span aria-current="page">{label}（当前页）</span>')
        else:
            links.append(f'<a href="{escape(url, quote=True)}" rel="noreferrer">{label}</a>')
    if config.workbench_enabled:
        base = f"http://127.0.0.1:{config.import_port}"
        links.append(f'<a href="{escape(base + "/workspace", quote=True)}" rel="noreferrer">求职工作台</a>')
        links.append(f'<a href="{escape(base + "/workspace/chat", quote=True)}" rel="noreferrer">自由聊天</a>')
    nav = ('<nav class="workspace-nav" aria-label="功能导航">' + " ".join(links)
           + '<small>页面不自动共享资料；离开导入页可能丢失草稿。可在新标签页打开其他功能。</small></nav>')
    style = ('<style>.workspace-nav{display:flex;flex-wrap:wrap;gap:10px 14px;align-items:center;'
             'padding:12px 24px;background:#171717;border-bottom:1px solid rgba(255,255,255,0.1);'
             'color:#d4d4d4;font:14px/1.6 system-ui,sans-serif}'
             '.workspace-nav a{color:#ececec;text-decoration:underline;text-underline-offset:4px}'
             '.workspace-nav [aria-disabled]{color:#737373}.workspace-nav small{width:100%;color:#a3a3a3}'
             '.workspace-nav [aria-current]{font-weight:650;color:#ffffff}</style>')
    # 所有模板都只有一个 body 起始标签；导航不含资料或客户端可控 URL。
    return content.replace("</head>", style + "</head>", 1).replace("<body>", "<body>" + nav, 1)


def install_workspace(app, config, current):
    """为本次独立工作进程安装无资料的首页；不代理其他进程的数据 API。"""
    from career_agent.services.private_case_server import PRIVATE_HEADERS

    port = config.port(current)
    if port is None:
        raise ValueError("页面启动配置无效。")
    app.state.workspace = config

    @app.middleware("http")
    async def page_boundary(request, call_next):
        if request.url.path in {"/", ROUTES[current]}:
            origin = f"http://127.0.0.1:{port}"
            try:
                local = request.client is not None and ipaddress.ip_address(request.client.host).is_loopback
            except ValueError:
                local = False
            site_ok = (request.headers.get("sec-fetch-site", "none") in {"same-origin", "none"}
                       or page_navigation(request, {"/", ROUTES[current]}))
            if (not local or request.headers.get("host") != f"127.0.0.1:{port}"
                    or request.headers.get("origin", origin) != origin or not site_ok
                    or any(key in request.headers for key in ("forwarded", "x-forwarded-for", "x-forwarded-host"))):
                return JSONResponse({"detail": "仅接受本机页面访问。"}, status_code=403, headers=PRIVATE_HEADERS)
            if request.query_params:
                return JSONResponse({"detail": "不接受查询参数。"}, status_code=422, headers=PRIVATE_HEADERS)
        response = await call_next(request)
        if request.url.path == "/":
            response.headers.update(PRIVATE_HEADERS)
        return response

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def home(request: Request):
        try:
            content = (WEB_ROOT / "home.html").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise HTTPException(status_code=503, detail="功能首页暂不可用。") from None
        cards = []
        if config.workbench_enabled:
            base = f"http://127.0.0.1:{config.import_port}"
            wb_links = " ".join(
                f'<a href="{escape(base + path, quote=True)}" rel="noreferrer">{name}</a>'
                for path, name in (
                    ("/workspace", "进入求职工作台"),
                    ("/workspace/chat", "自由聊天"),
                    ("/workspace/study", "学习计划"),
                    ("/workspace/retention", "提醒与回收站"),
                )
            )
            cards.append(
                '<section><p class="tag">本次启动已配置</p>'
                '<h2>求职工作台与自由聊天</h2>'
                '<p>本机 SQLite 保存简历与岗位版本、规则分析、自由聊天、联网研究、学习计划及提醒回收站。</p>'
                f'<p>{wb_links}</p></section>'
            )
        descriptions = {
            "demo": "五个固定模拟案例与独立历史资料视图，不使用当前上传草稿。",
            "import": "提取 PDF／TXT／DOCX → 校对文字 → 可选模型整理 → 校验 JSON → 确认后分析同一草稿。",
            "private": "只读启动时明确指定的 JSON 快照；不会被导入页的新草稿覆盖。",
        }
        for key, label in LABELS.items():
            url = config.url(key)
            action = (f'<a href="{escape(url, quote=True)}" rel="noreferrer">进入{label}</a>' if url
                      else '<p>未启用：启动时须明确指定 --case-file 脱敏 JSON，不会自动寻找资料。</p>')
            cards.append(f'<section><p class="tag">{"本次启动已配置" if url else "本次启动未配置"}</p>'
                         f'<h2>{label}</h2><p>{descriptions[key]}</p>{action}</section>')
        content = content.replace("<!--WORKSPACE_CARDS-->", "".join(cards))
        model = ("已允许：仍须在导入页明确同意外发并主动生成，可能产生费用。" if config.model_enabled
                 else "关闭：文字提取、JSON 校验和本机规则分析不需要密钥。")
        content = content.replace("<!--MODEL_STATE-->", model)
        return HTMLResponse(render_navigation(content, config, "home"), headers=PRIVATE_HEADERS)
