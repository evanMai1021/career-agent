"""当前档案显式确认的长期目标和偏好。"""

import json
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from career_agent.evaluation.evaluation_privacy import find_sensitive_kinds
from career_agent.services.private_case_runner import _validate_text_safety
from career_agent.workbench.free_chat import FreeChatStore, FreeConversation
from career_agent.workbench.storage import StoreError, encode, now


MAX_ACTIVE_MEMORIES = 8


class MemoryPreview(FreeConversation):
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    change: Literal["add","edit","revoke"]
    memory_id: str | None = Field(default=None,pattern=r"^[a-f0-9]{32}$")
    revision: int | None = Field(default=None,ge=0)
    category: Literal["goal","preference"] | None = None
    text: str | None = Field(default=None,min_length=1,max_length=280)

    @model_validator(mode="after")
    def valid_change(self):
        if self.change == "add" and (self.memory_id is not None or self.revision is not None):
            raise ValueError()
        if self.change != "add" and (self.memory_id is None or self.revision is None):
            raise ValueError()
        if self.change == "revoke":
            if self.text is not None or self.category is not None:
                raise ValueError()
        else:
            if not self.text or not self.text.strip() or self.category is None or find_sensitive_kinds(self.text):
                raise ValueError()
            _validate_text_safety(self.text)
        return self


def migrate_free_memory(db):
    db.execute("""CREATE TABLE free_memories(
        id TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
        source_chat_id TEXT, category TEXT NOT NULL CHECK(category IN ('goal','preference')),
        text TEXT NOT NULL, revision INTEGER NOT NULL, updated TEXT NOT NULL)""")
    db.execute("CREATE INDEX free_memories_profile ON free_memories(profile_id,updated,id)")
    db.execute("""CREATE TABLE free_memory_previews(
        id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
        payload TEXT NOT NULL, receipt TEXT, created TEXT NOT NULL,
        FOREIGN KEY(conversation_id,profile_id) REFERENCES free_conversations(id,profile_id))""")
    db.execute("""CREATE TABLE free_memory_uses(
        run_id TEXT NOT NULL REFERENCES free_runs(id), memory_id TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(run_id,memory_id))""")


def memory_snapshot(db, profile):
    return [dict(row) for row in db.execute("""SELECT m.id,m.revision,m.category,m.text,m.updated,m.source_chat_id,
        CASE WHEN c.id IS NULL THEN 0 ELSE 1 END AS source_available FROM free_memories m
        LEFT JOIN active_free_conversations c ON c.id=m.source_chat_id AND c.profile_id=m.profile_id
        WHERE m.profile_id=? ORDER BY m.updated,m.id""", (profile,))]


class FreeMemory:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _existing(db, owner, memory_id, revision):
        row = db.execute("SELECT * FROM free_memories WHERE profile_id=? AND id=?", (owner,memory_id)).fetchone()
        if row is None:
            raise StoreError("未找到当前档案的记忆，可能已撤销。",404)
        if row["revision"] != revision:
            raise StoreError("记忆已更新，请重新读取并预览。",409)
        return row

    def preview(self, request):
        def insert(db):
            FreeChatStore._conversation(db,request)
            previous = None
            if request.change != "add":
                row = self._existing(db,request.profile_id,request.memory_id,request.revision)
                previous = {"category":row["category"],"text":row["text"]}
            preview_id = uuid4().hex
            payload = request.model_dump(exclude={"operation_id","conversation_id","profile_id"})
            if payload["text"] is not None:
                payload["text"] = payload["text"].strip()
            db.execute("INSERT INTO free_memory_previews VALUES(?,?,?,?,NULL,?)",
                       (preview_id,request.profile_id,request.conversation_id,encode(payload),now()))
            return {"preview_id":preview_id,"change":request.change,"before":previous,
                    "after":{"category":payload["category"],"text":payload["text"]} if payload["text"] else None}
        return self.store._write("free_memory_preview",request.model_dump(),insert)

    def confirm(self, request):
        from career_agent.workbench.free_operations import PREVIEW_LIFETIME
        with self.store.transaction(write=True) as db:
            FreeChatStore._conversation(db,request)
            row = db.execute("""SELECT * FROM free_memory_previews
                WHERE id=? AND profile_id=? AND conversation_id=?""",
                (request.preview_id,request.profile_id,request.conversation_id)).fetchone()
            if row is None:
                raise StoreError("未找到当前聊天的记忆预览。",404)
            if row["receipt"]:
                return json.loads(row["receipt"])
            if datetime.now(timezone.utc) >= datetime.fromisoformat(row["created"]) + PREVIEW_LIFETIME:
                raise StoreError("记忆预览已过期，请重新预览。",409)
            payload = json.loads(row["payload"])
            memory_id = payload["memory_id"]
            if payload["change"] == "add":
                count = db.execute("SELECT COUNT(*) FROM free_memories WHERE profile_id=?",(request.profile_id,)).fetchone()[0]
                if count >= MAX_ACTIVE_MEMORIES:
                    raise StoreError("当前档案最多可启用 8 条长期记忆，请先撤销一条。",409)
                memory_id = uuid4().hex
                db.execute("INSERT INTO free_memories VALUES(?,?,?,?,?,0,?)",
                           (memory_id,request.profile_id,request.conversation_id,payload["category"],payload["text"],now()))
            else:
                self._existing(db,request.profile_id,memory_id,payload["revision"])
                if payload["change"] == "revoke":
                    db.execute("DELETE FROM free_memories WHERE id=? AND profile_id=?",(memory_id,request.profile_id))
                else:
                    db.execute("""UPDATE free_memories SET category=?,text=?,revision=revision+1,updated=?
                        WHERE id=? AND profile_id=?""",
                        (payload["category"],payload["text"],now(),memory_id,request.profile_id))
            receipt = {"saved":True,"change":payload["change"],"memory_id":memory_id}
            db.execute("UPDATE free_memory_previews SET receipt=? WHERE id=?",(encode(receipt),request.preview_id))
            return receipt
