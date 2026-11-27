"""自由聊天附件、本机校对与精确外发预览。"""

import base64
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from career_agent.evaluation.evaluation_privacy import find_sensitive_kinds
from career_agent.imports.file_importer import _safe_text
from career_agent.workbench.attachment_worker import IMAGE_FORMATS, MAX_FILE_BYTES, TEXT_FORMATS
from career_agent.workbench.free_chat import FreeChatStore, FreeConversation
from career_agent.workbench.free_operations import PREVIEW_LIFETIME, display, item
from career_agent.workbench.models import DocumentBody
from career_agent.workbench.storage import StoreError, encode, now


MAX_FILES_PER_CHAT = 20
MAX_RAW_PER_CHAT = 50 * 1024 * 1024
MAX_SEND_TEXT = 24000
MAX_SEND_IMAGES = 6 * 1024 * 1024
ID_PATTERN = r"^[a-f0-9]{32}$"
ERROR_LABELS = {
    "dependency":"缺少本机图片或扫描件处理依赖。文字附件仍可使用。",
    "size":"附件必须在 10 MiB 以内。",
    "empty":"没有读到文字。请检查文件，或粘贴需要处理的内容。",
    "encoding":"TXT 和 Markdown 需要使用 UTF-8 编码。",
    "limit":"页数、段落数、解压大小或文字量超过限制。请拆分文档。",
    "resource":"本机无法在受限资源内处理此文件。",
    "timeout":"本机解析超时。请拆分文档或缩小图片。",
    "invalid":"文件无法解析，可能损坏、受密码保护或扩展名与内容不符。",
}


class UploadAttachment(FreeConversation):
    operation_id: str = Field(pattern=ID_PATTERN)
    filename: str = Field(min_length=1,max_length=180)

    @model_validator(mode="after")
    def safe_name(self):
        if any(char in self.filename for char in "/\\:") or self.filename != self.filename.strip():
            raise ValueError()
        _safe_text(self.filename)
        return self


class AttachmentPage(FreeConversation):
    attachment_id: str = Field(pattern=ID_PATTERN)
    page: int = Field(ge=1,le=20)


class EditAttachmentPage(AttachmentPage):
    revision: int = Field(ge=0)
    text: str = Field(max_length=100000)

    @model_validator(mode="after")
    def safe_text(self):
        _safe_text(self.text)
        return self


class PageSelection(AttachmentPage):
    revision: int = Field(ge=0)
    image: bool = False


class SelectedAttachmentPage(FreeConversation):
    operation_id: str = Field(pattern=ID_PATTERN)
    kind: Literal["resume","jd"]
    title: str = Field(min_length=1,max_length=200)
    selections: list[PageSelection] = Field(min_length=1,max_length=20)

    @model_validator(mode="after")
    def single_file(self):
        if any(page.profile_id!=self.profile_id or page.conversation_id!=self.conversation_id or page.image
               for page in self.selections):
            raise ValueError()
        if len({page.attachment_id for page in self.selections}) != 1:
            raise ValueError()
        if len({page.page for page in self.selections}) != len(self.selections):
            raise ValueError()
        return self


class AttachmentSendPreview(FreeConversation):
    question: str = Field(min_length=1,max_length=2000)
    use_memories: bool = True
    selections: list[PageSelection] = Field(min_length=1,max_length=20)

    @model_validator(mode="after")
    def safe(self):
        from career_agent.workbench.free_chat import FreeSend
        FreeSend(profile_id=self.profile_id,conversation_id=self.conversation_id,
                 operation_id="0"*32,question=self.question)
        if any(page.profile_id != self.profile_id or page.conversation_id != self.conversation_id for page in self.selections):
            raise ValueError()
        if len({(page.attachment_id,page.page) for page in self.selections}) != len(self.selections):
            raise ValueError()
        if len({page.attachment_id for page in self.selections}) > 5:
            raise ValueError()
        return self


def migrate_free_attachments(db):
    db.execute("""CREATE TABLE free_attachments(
        id TEXT PRIMARY KEY,profile_id TEXT NOT NULL,conversation_id TEXT NOT NULL,filename TEXT NOT NULL,
        kind TEXT NOT NULL,data BLOB NOT NULL,warnings TEXT NOT NULL,created TEXT NOT NULL,
        FOREIGN KEY(conversation_id,profile_id) REFERENCES free_conversations(id,profile_id))""")
    db.execute("CREATE INDEX free_attachments_chat ON free_attachments(conversation_id,created,id)")
    db.execute("""CREATE TABLE free_attachment_pages(
        attachment_id TEXT NOT NULL REFERENCES free_attachments(id),page INTEGER NOT NULL,location TEXT NOT NULL,
        extracted_text TEXT NOT NULL,edited_text TEXT,image BLOB,revision INTEGER NOT NULL,
        PRIMARY KEY(attachment_id,page))""")
    db.execute("""CREATE TABLE free_attachment_send_previews(
        id TEXT PRIMARY KEY,profile_id TEXT NOT NULL,conversation_id TEXT NOT NULL,question TEXT NOT NULL,
        mode TEXT NOT NULL,use_memories INTEGER NOT NULL,context TEXT NOT NULL,selections TEXT NOT NULL,
        used_run_id TEXT REFERENCES free_runs(id),created TEXT NOT NULL,
        FOREIGN KEY(conversation_id,profile_id) REFERENCES free_conversations(id,profile_id))""")
    db.execute("""CREATE TABLE free_attachment_uses(
        run_id TEXT PRIMARY KEY REFERENCES free_runs(id),selections TEXT NOT NULL)""")


def attachment_capabilities():
    image = importlib.util.find_spec("PIL") is not None
    return {"images":image,"scans":image and importlib.util.find_spec("pypdfium2") is not None}


def parse_attachment(data,suffix):
    worker = None
    try:
        worker = subprocess.Popen(
            [sys.executable,"-I",str(Path(__file__).with_name("attachment_worker.py").resolve()),suffix],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        stdout,_ = worker.communicate(data,timeout=24)
        if worker.returncode or len(stdout)>14*1024*1024:
            raise StoreError(ERROR_LABELS["resource"],503)
        result = json.loads(stdout)
    except subprocess.TimeoutExpired:
        raise StoreError(ERROR_LABELS["timeout"],408) from None
    except (OSError,ValueError) as error:
        if isinstance(error,StoreError):
            raise
        raise StoreError(ERROR_LABELS["resource"],503) from None
    finally:
        if worker is not None and worker.poll() is None:
            worker.kill()
            worker.communicate()
    if "error" in result:
        error = result["error"]
        raise StoreError(ERROR_LABELS.get(error,ERROR_LABELS["invalid"]),503 if error in {"dependency","resource"} else 422)
    return result


def attachment_catalog(db, scope):
    rows = db.execute("""SELECT id,filename,kind,warnings,created FROM free_attachments
        WHERE profile_id=? AND conversation_id=? ORDER BY created,id""",(scope.profile_id,scope.conversation_id))
    return [{**dict(row),"warnings":json.loads(row["warnings"]),"pages":[
        dict(page) for page in db.execute("""SELECT page,location,revision,image IS NOT NULL AS has_image,
            length(COALESCE(edited_text,extracted_text)) AS text_length,edited_text IS NOT NULL AS edited
            FROM free_attachment_pages WHERE attachment_id=? ORDER BY page""",(row["id"],))]
        } for row in rows]


def attachment_page(db, scope, include_image=False):
    columns = "p.*,a.filename,length(p.image) AS image_bytes" if include_image else """p.attachment_id,p.page,p.location,
        p.extracted_text,p.edited_text,p.revision,length(p.image) AS image_bytes,a.filename"""
    row = db.execute(f"""SELECT {columns} FROM free_attachment_pages p JOIN free_attachments a ON a.id=p.attachment_id
        JOIN active_free_conversations c ON c.id=a.conversation_id AND c.profile_id=a.profile_id
        WHERE a.id=? AND p.page=? AND a.profile_id=? AND a.conversation_id=?""",
        (scope.attachment_id,scope.page,scope.profile_id,scope.conversation_id)).fetchone()
    if row is None:
        raise StoreError("未找到当前聊天中的附件页。",404)
    return row


def page_text(row):
    return row["edited_text"] if row["edited_text"] is not None else row["extracted_text"]


def check_page_revision(db, page):
    row = attachment_page(db,page)
    if row["revision"] != page.revision:
        raise StoreError("附件页已修改，请重新核对选页和预览。",409)
    return row


def encode_image(data):
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def resolve_image_context(db, scope, context):
    for message in context:
        if not isinstance(message["content"],list):
            continue
        for index, part in enumerate(message["content"]):
            if part["type"] != "local_image":
                continue
            page = AttachmentPage(profile_id=scope["profile_id"],conversation_id=scope["conversation_id"],
                                  attachment_id=part["attachment_id"],page=part["page"])
            data = attachment_page(db,page,include_image=True)["image"]
            if not data:
                raise StoreError("预览中的图像已不可用。",409)
            message["content"][index] = {"type":"image_url","image_url":{"url":encode_image(data)}}
    return context


class FreeAttachments:
    def __init__(self, store, chat):
        self.store,self.chat = store,chat

    def allowed(self, request):
        with self.store.transaction() as db:
            FreeChatStore._conversation(db,request)

    def upload(self, request, data):
        suffix = Path(request.filename).suffix.lower().lstrip(".")
        if suffix not in IMAGE_FORMATS and suffix not in TEXT_FORMATS:
            raise StoreError("支持 TXT、Markdown、DOCX、PDF、PNG、JPEG 和 WebP。",415)
        if not 0 < len(data) <= MAX_FILE_BYTES:
            raise StoreError(ERROR_LABELS["size"],413)
        self.allowed(request)
        result = parse_attachment(data,suffix)
        def insert(db):
            FreeChatStore._conversation(db,request)
            count,total = db.execute("""SELECT COUNT(*),COALESCE(SUM(length(data)),0) FROM free_attachments
                WHERE profile_id=? AND conversation_id=?""",(request.profile_id,request.conversation_id)).fetchone()
            if count >= MAX_FILES_PER_CHAT or total+len(data) > MAX_RAW_PER_CHAT:
                raise StoreError("当前聊天的附件已达上限。请新建聊天或选择较小的文件。",409)
            asset_id = uuid4().hex
            db.execute("INSERT INTO free_attachments VALUES(?,?,?,?,?,?,?,?)",(
                asset_id,request.profile_id,request.conversation_id,request.filename,suffix,data,encode(result["warnings"]),now()))
            for number, page in enumerate(result["pages"],1):
                picture = base64.b64decode(page["image"],validate=True) if page.get("image") else None
                db.execute("INSERT INTO free_attachment_pages VALUES(?,?,?,?,NULL,?,0)",
                           (asset_id,number,page["location"],page["text"],picture))
            return {"id":asset_id}
        return self.store._write("free_attachment_upload",{**request.model_dump(),"digest":hashlib.sha256(data).hexdigest()},insert)

    def page(self, request):
        with self.store.transaction() as db:
            row = attachment_page(db,request,include_image=True)
            return {"filename":row["filename"],"location":row["location"],"revision":row["revision"],
                    "text":page_text(row),"extracted_text":row["extracted_text"],
                    "image":encode_image(row["image"]) if row["image"] else None}

    def edit(self, request):
        with self.store.transaction(write=True) as db:
            row = check_page_revision(db,request)
            text = request.text.strip()
            if text == page_text(row):
                return {"revision":request.revision}
            revision = request.revision+1
            db.execute("UPDATE free_attachment_pages SET edited_text=?,revision=? WHERE attachment_id=? AND page=?",
                       (text,revision,request.attachment_id,request.page))
            return {"revision":revision}

    def preview(self, request):
        if self.chat.mode == "disabled":
            raise StoreError("模型已关闭。附件可以在本机保存和校对。",409)
        question = request.question.strip()
        with self.store.transaction(write=True) as db:
            FreeChatStore._conversation(db,request)
            context = self.chat.base_context(db,request,question)
            parts = [{"type":"text","text":question}]
            selection = []
            text_chars,image_bytes = 0,0
            for index,page in enumerate(request.selections,1):
                row = check_page_revision(db,page)
                label = "附件 " + str(index) + "，" + row["location"]
                public = {**page.model_dump(),"filename":row["filename"],"label":label}
                if page.image:
                    if not row["image_bytes"]:
                        raise StoreError("选中的页没有可发送的扫描图像。",422)
                    image_bytes += row["image_bytes"]
                    parts.extend([{"type":"text","text":label},
                                  {"type":"local_image","attachment_id":page.attachment_id,"page":page.page}])
                else:
                    text = page_text(row)
                    if not text.strip() or find_sensitive_kinds(text):
                        raise StoreError("选中的页没有可发送文字，或文字需要先脱敏。请先校对。",422)
                    text_chars += len(text)
                    public["text"] = text
                    parts.append({"type":"text","text":label+"\n"+text})
                selection.append(public)
            if image_bytes>MAX_SEND_IMAGES or text_chars>MAX_SEND_TEXT:
                raise StoreError("所选内容超出一次发送的范围，请减少页数。",413)
            preview_id = uuid4().hex
            db.execute("INSERT INTO free_attachment_send_previews VALUES(?,?,?,?,?,?,?,?,NULL,?)",(
                preview_id,request.profile_id,request.conversation_id,question,self.chat.mode,int(request.use_memories),
                encode(context),encode({"parts":parts,"pages":selection}),now()))
            return {"preview_id":preview_id,"mode":self.chat.mode,"pages":selection,"messages":context[1:]}

    def document_preview(self, request):
        def insert(db):
            segments = []
            for page in sorted(request.selections,key=lambda value:value.page):
                row = check_page_revision(db,page)
                text = page_text(row).strip()
                if not text:
                    raise StoreError("选中的页尚无校对文字，请先填入核对稿。",422)
                segments.append({"location":row["filename"]+" · "+row["location"],"text":text})
            text = "\n\n".join(segment["text"] for segment in segments)
            if len(text)>60000:
                raise StoreError("请先校对本页文字，保存为正式资料的正文须为 1 至 60000 字。",422)
            body = DocumentBody(title=request.title.strip(),text=text,segments=segments)
            preview_id = uuid4().hex
            payload = {"kind":request.kind,"body":body.model_dump(),"attachment":request.model_dump()}
            shown = display("预览保存正式文字资料",[
                item("资料类型","简历" if request.kind=="resume" else "岗位"),item("标题",body.title),
                item("正文",text), item("来源","\n".join(segment["location"] for segment in segments)),item("版本","新资料 · V1")])
            timestamp = now()
            db.execute("""INSERT INTO free_operations(id,profile_id,conversation_id,command,kind,status,payload,display,created)
                VALUES(?,?,?,?,'document','preview',?,?,?)""",
                (preview_id,request.profile_id,request.conversation_id,"保存附件校对稿："+body.title,encode(payload),encode(shown),timestamp))
            return {"id":preview_id}
        return self.store._write("free_attachment_document_preview",request.model_dump(),insert)


def approved_attachment_context(db, request, mode, base_context):
    row = db.execute("""SELECT * FROM free_attachment_send_previews WHERE id=? AND profile_id=? AND conversation_id=?""",
                     (request.attachment_preview_id,request.profile_id,request.conversation_id)).fetchone()
    if row is None:
        raise StoreError("未找到当前聊天的附件发送预览。",404)
    if (row["used_run_id"] or row["mode"]!=mode or row["question"]!=request.question.strip()
            or bool(row["use_memories"]) != request.use_memories
            or json.loads(row["context"])!=base_context
            or datetime.now(timezone.utc)>=datetime.fromisoformat(row["created"])+PREVIEW_LIFETIME):
        raise StoreError("发送范围或会话已变化。请重新预览附件。",409)
    selected = json.loads(row["selections"])
    for page in selected["pages"]:
        attrs = {key:page[key] for key in PageSelection.model_fields}
        check_page_revision(db,PageSelection.model_validate(attrs))
    base_context[-1]["content"] = selected["parts"]
    return [{"filename":page["filename"],"page":page["page"],"label":page["label"],"image":page["image"]}
            for page in selected["pages"]]
