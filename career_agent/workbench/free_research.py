"""Persisted, explicitly-confirmed research operations for one conversation."""

import asyncio
from datetime import datetime, timezone
import json
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from career_agent.evaluation.evaluation_privacy import find_sensitive_kinds
from career_agent.services.private_case_runner import _validate_text_safety
from career_agent.workbench.free_chat import FreeChatStore, FreeConversation
from career_agent.workbench.free_operations import ConfirmLocalPreview, PREVIEW_LIFETIME
from career_agent.workbench.public_web import (
    SEARCH_MODEL, ResearchError, dashscope_search, fixture_search, public_url, read_public_page,
)
from career_agent.workbench.storage import StoreError, encode, now

class ResearchPreview(FreeConversation):
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    kind: Literal["search","page"]
    request: str = Field(min_length=1,max_length=2000)

    @model_validator(mode="after")
    def validate_request(self):
        if self.kind=="search":
            _validate_text_safety(self.request)
            text = self.request.strip()
            if not text or len(text)>200 or "\n" in text or find_sensitive_kinds(text):
                raise ValueError("请输入 200 字以内的脱敏关键词。")
        return self


def migrate_free_research(db):
    db.execute("""CREATE TABLE free_research(
        id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('search','page')), request TEXT NOT NULL,
        mode TEXT NOT NULL CHECK(mode IN ('fixture','qwen','public')),
        status TEXT NOT NULL, result TEXT, created TEXT NOT NULL, finished TEXT,
        FOREIGN KEY(conversation_id,profile_id) REFERENCES free_conversations(id,profile_id))""")
    db.execute("CREATE INDEX free_research_chat ON free_research(conversation_id,created,id)")


def research_record(row):
    record = dict(row)
    record["result"] = json.loads(row["result"]) if row["result"] else None
    if row["status"]=="preview" and datetime.now(timezone.utc)>=datetime.fromisoformat(row["created"])+PREVIEW_LIFETIME:
        record["status"] = "expired"
    return record


def research_catalog(db, scope):
    return [research_record(row) for row in db.execute("""SELECT * FROM free_research
        WHERE profile_id=? AND conversation_id=? AND status<>'preview' ORDER BY created,id""",(scope.profile_id,scope.conversation_id))]


class FreeResearch:
    def __init__(self, store, mode, searcher=None, reader=None):
        self.store, self.mode = store, mode
        self.searcher = searcher or (fixture_search if mode=="fixture" else dashscope_search)
        self.reader = reader or read_public_page
        self.tasks = set()
        self.capacity = asyncio.Semaphore(2)

    def preview(self, scope):
        request = scope.request.strip()
        if scope.kind=="page":
            try:
                request = public_url(request)
            except ResearchError as error:
                raise StoreError(str(error),422) from None
        elif self.mode=="disabled":
            raise StoreError("联网搜索服务已关闭。仍可读取你提供的公开链接。",409)
        mode = self.mode if scope.kind=="search" else "public"
        def insert(db):
            FreeChatStore._conversation(db,scope)
            preview_id = uuid4().hex
            db.execute("INSERT INTO free_research VALUES(?,?,?,?,?,?,'preview',NULL,?,NULL)",
                       (preview_id,scope.profile_id,scope.conversation_id,scope.kind,request,mode,now()))
            return {"preview_id":preview_id,"kind":scope.kind,"request":request,"mode":mode,
                    "model":SEARCH_MODEL if mode=="qwen" else None}
        return self.store._write("free_research_preview",scope.model_dump(),insert)

    @staticmethod
    def _get(db, scope):
        FreeChatStore._conversation(db,scope)
        row = db.execute("""SELECT * FROM free_research WHERE id=? AND profile_id=? AND conversation_id=?""",
                         (scope.preview_id,scope.profile_id,scope.conversation_id)).fetchone()
        if row is None:
            raise StoreError("未找到当前聊天的联网记录。",404)
        return row

    def status(self, scope):
        with self.store.transaction() as db:
            return research_record(self._get(db,scope))

    def confirm(self, scope: ConfirmLocalPreview):
        with self.store.transaction(write=True) as db:
            row = self._get(db,scope)
            if row["status"]=="preview":
                if research_record(row)["status"]=="expired" or (row["kind"]=="search" and row["mode"]!=self.mode):
                    raise StoreError("预览已过期或模式已改变，请重新预览。",409)
                if db.execute("""SELECT 1 FROM free_research WHERE conversation_id=?
                                 AND status IN ('queued','running')""",(scope.conversation_id,)).fetchone():
                    raise StoreError("本会话已有联网操作，请等它结束。",409)
                db.execute("UPDATE free_research SET status='queued' WHERE id=?",(row["id"],))
                db.execute("UPDATE free_conversations SET updated=? WHERE id=?",(now(),scope.conversation_id))
                return {"id":row["id"],"scheduled":True}
            return {"id":row["id"],"scheduled":False}

    def interrupt(self):
        with self.store.transaction(write=True) as db:
            db.execute("""UPDATE free_research SET status='interrupted',finished=?
                          WHERE status IN ('queued','running')""",(now(),))

    def _claim(self, research_id):
        with self.store.transaction(write=True) as db:
            if not db.execute("UPDATE free_research SET status='running' WHERE id=? AND status='queued'",(research_id,)).rowcount:
                return None
            return dict(db.execute("SELECT kind,request FROM free_research WHERE id=?",(research_id,)).fetchone())

    def _finish(self, research_id, result):
        with self.store.transaction(write=True) as db:
            db.execute("""UPDATE free_research SET status=?,result=?,finished=?
                          WHERE id=? AND status IN ('queued','running')""",
                       (result["status"],encode(result),now(),research_id))

    async def _run(self, research_id):
        # Acquire before starting a thread. A timed-out await never causes an automatic second request.
        async with self.capacity:
            try:
                row = await asyncio.to_thread(self._claim,research_id)
                if row is None:
                    return
                handler = self.reader if row["kind"]=="page" else self.searcher
                result = await asyncio.to_thread(handler,row["request"])
            except ResearchError as error:
                result = {"status":error.code,"summary":str(error),"sources":[]}
            except asyncio.CancelledError:
                raise
            except Exception:
                result = {"status":"failed","summary":"本次联网处理失败。请检查请求后手动重试。","sources":[]}
            try:
                await asyncio.to_thread(self._finish,research_id,result)
            except StoreError:
                pass  # Startup marks unfinished research as interrupted.

    def schedule(self, research_id):
        task = asyncio.create_task(self._run(research_id))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def shutdown(self):
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks,return_exceptions=True)
        await asyncio.to_thread(self.interrupt)
