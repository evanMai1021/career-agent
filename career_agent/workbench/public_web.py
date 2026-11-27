"""Bounded public HTTP reads and structured DashScope search results."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import httpx

from career_agent.evaluation.evaluation_privacy import find_sensitive_kinds


MAX_BODY = 768 * 1024
MAX_RESEARCH_RESPONSE = 262144
SEARCH_MODEL = "qwen-plus"
SEARCH_ENDPOINT = "https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation"
DNS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="public-web-dns")
DNS_SLOTS = threading.BoundedSemaphore(2)


class ResearchError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _unsafe():
    return ResearchError("blocked", "只允许公开的 HTTP(S) 地址。内网、环回和异常地址均已拦截。")


def global_address(value):
    address = ipaddress.ip_address(value)
    if address.version == 6 and (address.ipv4_mapped or address.sixtofour or address.teredo
                                 or address not in ipaddress.IPv6Network("2000::/3")):
        raise _unsafe()
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise _unsafe()
    return str(address)


def public_url(raw):
    if not isinstance(raw,str) or not 0 < len(raw) <= 2000 or re.search(r"[\s\\\x00-\x1f\x7f]",raw):
        raise _unsafe()
    try:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        if scheme not in {"http","https"} or not parts.hostname or parts.username is not None or parts.password is not None:
            raise _unsafe()
        if parts.port not in {None, 443 if scheme=="https" else 80}:
            raise _unsafe()
        host = parts.hostname.rstrip(".").encode("idna").decode("ascii")
        if "%" in host:
            raise _unsafe()
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            host = global_address(host)
            if literal.version==6:
                host = "["+host+"]"
        elif (len(host)>253 or "." not in host or host.rsplit(".",1)[-1].isdigit()
              or host.endswith((".localhost",".local",".internal",".test",".invalid",".onion"))
              or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",part,re.I) for part in host.split("."))):
            raise _unsafe()
        decoded = unquote(parts.path+"?"+parts.query)
        if re.search(r"[\x00-\x1f\x7f\\]",decoded) or (
                set(find_sensitive_kinds(decoded))-{"local_path"}
                or re.search(r"(?:^|[?&;])(?:access_token|token|api[_-]?key|password|sig(?:nature)?|auth|session(?:id)?|key)=",decoded,re.I)):
            raise ResearchError("blocked","链接包含凭证或应先移除的个人信息。")
        path = quote(parts.path or "/",safe="/%:@!$&'()*+,;=-._~")
        query = quote(parts.query,safe="=&;%?:@/!$'()*+,-._~")
        return urlunsplit((scheme,host,path,query,""))
    except ResearchError:
        raise
    except (ValueError,UnicodeError):
        raise _unsafe() from None


def _resolve(host, port, remaining):
    try:
        return [global_address(str(ipaddress.ip_address(host)))]
    except ResearchError:
        raise
    except ValueError:
        pass
    if not DNS_SLOTS.acquire(blocking=False):
        raise ResearchError("busy","网页地址解析繁忙，请稍后重试。")
    try:
        future = DNS.submit(socket.getaddrinfo,host,port,0,socket.SOCK_STREAM)
    except RuntimeError:
        DNS_SLOTS.release()
        raise ResearchError("failed","网页地址解析不可用。") from None
    future.add_done_callback(lambda _: DNS_SLOTS.release())
    try:
        rows = future.result(timeout=remaining)
    except TimeoutError:
        raise ResearchError("timeout","解析网页地址超时。") from None
    except OSError:
        raise ResearchError("failed","无法解析公开网页地址。") from None
    addresses = list(dict.fromkeys(global_address(row[4][0]) for row in rows))
    if not addresses:
        raise ResearchError("failed","网页没有可访问的公开地址。")
    return addresses


def _exchange(url, deadline):
    target = urlsplit(url)
    port = 443 if target.scheme=="https" else 80
    addresses = _resolve(target.hostname,port,max(.01,deadline-time.monotonic()))
    remaining = deadline-time.monotonic()
    if remaining<=0:
        raise ResearchError("timeout","读取网页超时。")
    connection_type = http.client.HTTPSConnection if target.scheme=="https" else http.client.HTTPConnection
    conn = connection_type(target.hostname,port,timeout=min(4,remaining))
    sockets = []
    expired = threading.Event()

    def abort():
        expired.set()
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def connect(_endpoint, timeout, _source):
        last_error = None
        for address in addresses:
            try:
                # Connect to the already validated IP. HTTP Host and TLS verification
                # still use the domain supplied to HTTP(S)Connection.
                sock = socket.create_connection((address,port), min(timeout, max(.01,deadline-time.monotonic())))
                sockets.append(sock)
                if expired.is_set():
                    sock.close()
                    raise TimeoutError()
                return sock
            except OSError as error:
                last_error = error
                if expired.is_set():
                    break
        raise last_error or OSError("No public connection")

    conn._create_connection = connect
    timer = threading.Timer(remaining,abort)
    timer.daemon = True
    timer.start()
    try:
        path = target.path + ("?"+target.query if target.query else "")
        conn.request("GET",path,headers={"User-Agent":"CareerAgent/1 Web Reader","Accept":"text/html, text/plain",
                                        "Accept-Encoding":"identity","Connection":"close"})
        # In HTTPS the wrapped socket owns the underlying descriptor after connect.
        if conn.sock is not None:
            sockets.append(conn.sock)
        with conn.getresponse() as response:
            status = response.status
            headers = {name.lower():value for name,value in response.getheaders()}
            if status != 200:
                return status,headers,b""
            if headers.get("content-encoding","identity").lower() != "identity":
                raise ResearchError("unsupported","站点返回了不受支持的压缩内容。")
            media = headers.get("content-type","").split(";",1)[0].strip().lower()
            if media not in {"text/html","text/plain","application/xhtml+xml"}:
                raise ResearchError("unsupported","该地址不是可读取的 HTML 或纯文字网页。")
            if response.length is not None and response.length > MAX_BODY:
                raise ResearchError("too_large","网页超出读取大小限制。")
            body = response.read(MAX_BODY+1)
            if expired.is_set():
                raise TimeoutError()
            if len(body)>MAX_BODY or (response.length is not None and response.length>0):
                raise ResearchError("too_large" if len(body)>MAX_BODY else "failed","网页过大或传输没有完成。")
            return status,headers,body
    except ResearchError:
        raise
    except TimeoutError:
        raise ResearchError("timeout","读取网页超时。") from None
    except (OSError,http.client.HTTPException):
        if expired.is_set() or time.monotonic()>=deadline:
            raise ResearchError("timeout","读取网页超时。") from None
        raise ResearchError("failed","网页连接失败或站点拒绝访问。") from None
    finally:
        timer.cancel()
        conn.close()


class PageText(HTMLParser):
    skip_tags = {"script","style","noscript","template","svg","nav","header","footer","aside","form"}
    breaks = {"p","div","section","article","main","h1","h2","h3","h4","li","br","tr","pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = []
        self.in_title = False
        self.title = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.skip_tags:
            self.skip.append(tag)
        if self.skip:
            return
        if tag=="title":
            self.in_title = True
        elif tag in self.breaks:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip[-1]==tag:
                self.skip.pop()
            return
        if tag=="title":
            self.in_title = False
        elif tag in self.breaks:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            (self.title if self.in_title else self.parts).append(data)


def read_public_page(raw, exchange=None):
    current = public_url(raw)
    exchange = exchange or _exchange
    deadline = time.monotonic()+12
    for hop in range(4):
        status, headers, body = exchange(current,deadline)
        if status in {301,302,303,307,308}:
            if hop==3 or not headers.get("location"):
                raise ResearchError("failed","网页重定向未完成。")
            following = public_url(urljoin(current,headers["location"]))
            if current.startswith("https:") and following.startswith("http:"):
                raise _unsafe()
            current = following
            continue
        if status != 200:
            raise ResearchError("failed",f"网页返回 HTTP {status}，没有读取到正文。")
        content_type = headers.get("content-type","")
        charset = re.search(r"charset\s*=\s*['\"]?([\w-]+)",content_type,re.I)
        if not charset and "html" in content_type.lower():
            charset = re.search(r"charset\s*=\s*['\"]?([\w-]+)",body[:4096].decode("ascii","ignore"),re.I)
        try:
            text = body.decode(charset[1] if charset else "utf-8-sig","replace")
        except LookupError:
            raise ResearchError("unsupported","网页使用了无法识别的文字编码。") from None
        title = urlsplit(current).hostname
        if "html" in content_type.lower():
            parser = PageText()
            try:
                parser.feed(text)
                parser.close()
            except ValueError:
                raise ResearchError("failed","网页格式无法解析。") from None
            title = " ".join("".join(parser.title).split()) or title
            text = "".join(parser.parts)
        excerpt = "\n".join(line for part in text.splitlines() if (line:=" ".join(part.split())))
        if len(excerpt.strip())<30:
            raise ResearchError("no_content","未找到可读正文。网页可能需要登录或运行脚本。")
        return {"status":"completed","summary":"已读取网页的静态文字片段。","sources":[
            {"index":1,"title":title[:200],"url":current,"excerpt":excerpt[:2400],"kind":"page",
             "retrieved_at":datetime.now(timezone.utc).isoformat()}]}
    raise ResearchError("failed","网页未能读取。")


def normalize_search(response):
    output = response.get("output") if isinstance(response,dict) else None
    if not isinstance(output,dict):
        return {"status":"not_searched","summary":"服务没有返回可核对的搜索记录。","sources":[]}
    info = output.get("search_info",response.get("search_info"))
    results = info.get("search_results") if isinstance(info,dict) else None
    if not isinstance(results,list):
        return {"status":"not_searched","summary":"服务没有返回可核对的搜索记录。","sources":[]}
    sources = []
    indexes = set()
    stamp = datetime.now(timezone.utc).isoformat()
    for raw in results[:20]:
        if not isinstance(raw,dict):
            continue
        index = raw.get("index")
        title = raw.get("title")
        if type(index) is not int or index<1 or index in indexes or not isinstance(title,str) or not title.strip():
            continue
        try:
            url = public_url(raw.get("url"))
        except ResearchError:
            continue
        indexes.add(index)
        snippet = raw.get("snippet")
        sources.append({"index":index,"title":title.strip()[:200],"url":url,"kind":"search",
                        "excerpt":snippet.strip()[:800] if isinstance(snippet,str) else "",
                        "retrieved_at":stamp})
    if not sources:
        return {"status":"no_sources","summary":"搜索服务没有返回可展示的来源。","sources":[]}
    choices = output.get("choices")
    message = choices[0].get("message") if isinstance(choices,list) and choices and isinstance(choices[0],dict) else None
    summary = message.get("content") if isinstance(message,dict) else None
    if isinstance(summary,str):
        summary = re.sub(r"\[ref_(\d{1,6})\]", lambda m: "["+m[1]+"]" if int(m[1]) in indexes else "[来源未返回]",summary)[:6000]
    else:
        summary = ""
    return {"status":"completed","summary":summary,"sources":sources[:20]}


def dashscope_search(query):
    from dotenv import load_dotenv
    from career_agent.workbench.model_provider import load_model_config
    load_dotenv()
    key = os.getenv("DASHSCOPE_API_KEY")
    if not key:
        raise ResearchError("failed","未配置千问环境密钥。")
    model_name = load_model_config().search_model
    payload = {"model":model_name,"input":{"messages":[{"role":"user","content":query}]},
               "parameters":{"enable_search":True,"enable_thinking":False,"max_tokens":1024,"result_format":"message",
                             "search_options":{"forced_search":True,"search_strategy":"turbo","enable_source":True,
                                               "enable_citation":True,"citation_format":"[ref_<number>]"}}}
    try:
        deadline = time.monotonic()+26
        with httpx.Client(timeout=httpx.Timeout(24,connect=6),trust_env=False,follow_redirects=False) as client:
            with client.stream("POST",SEARCH_ENDPOINT,headers={"Authorization":"Bearer "+key,"Accept-Encoding":"identity"},
                               json=payload) as response:
                if response.status_code!=200:
                    raise ResearchError("failed","搜索服务未能完成请求。用量未知，请核对服务设置。")
                body = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic()>deadline:
                        raise ResearchError("timeout","搜索服务响应超时，用量未知。")
                    if len(body)+len(chunk)>MAX_RESEARCH_RESPONSE:
                        raise ResearchError("failed","搜索服务结果超出读取限制。")
                    body.extend(chunk)
                return normalize_search(json.loads(body))
    except httpx.TimeoutException:
        raise ResearchError("timeout","搜索服务响应超时，用量未知。") from None
    except (httpx.HTTPError, json.JSONDecodeError, UnicodeError):
        raise ResearchError("failed","搜索服务暂不可用，用量未知。") from None


def fixture_search(query):
    if query=="模拟未搜索":
        return normalize_search({"output":{}})
    if query=="模拟无来源":
        return normalize_search({"output":{"search_info":{"search_results":[]}}})
    return normalize_search({"output":{
        "search_info":{"search_results":[{"index":1,"title":"Python 官方教程（示例来源）",
                                         "url":"https://docs.python.org/zh-cn/3/tutorial/"}]},
        "choices":[{"message":{"content":"本机替身示例，可以先阅读 Python 官方教程 [ref_1]。"}}]}})
