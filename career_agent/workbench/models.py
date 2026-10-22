"""工作台输入边界。草稿可不完整，确认资料不等于核实现实能力。"""

import json
from datetime import date
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from career_agent.core.job_data import validate_candidate_evidence, validate_job
from career_agent.evaluation.evaluation_privacy import find_sensitive_kinds
from career_agent.imports.file_importer import _safe_text
from career_agent.imports.text_json_formatter import read_json
from career_agent.services.private_case_runner import _validate_text_safety


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Metadata(InputModel):
    company: str = Field(default="", max_length=200)
    city: str = Field(default="", max_length=200)
    direction: str = Field(default="", max_length=200)
    source: str = Field(default="", max_length=1000)
    checked_on: str | None = None
    deadline: str | None = None

    @model_validator(mode="after")
    def dates(self):
        for value in (self.checked_on, self.deadline):
            if value is not None and (date.fromisoformat(value).isoformat() != value):
                raise ValueError("日期须为YYYY-MM-DD。")
        return self


class Segment(InputModel):
    location: str = Field(min_length=1, max_length=300)
    text: str = Field(max_length=60000)


class DocumentBody(InputModel):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(default="", max_length=60000)
    segments: list[Segment] = Field(default_factory=list, max_length=2000)
    structured_json: str = Field(default="", max_length=60000)
    metadata: Metadata = Field(default_factory=Metadata)

    @model_validator(mode="after")
    def safe_content(self):
        if not self.title.strip():
            raise ValueError("标题不能为空。")
        value = self.model_dump()
        raw = json.dumps(value, ensure_ascii=False)
        if len(raw.encode("utf-8")) > 240000 or sum(len(s.text) for s in self.segments) > 60000:
            raise ValueError("资料过大。")
        _validate_text_safety(value)
        # 与现有导入相同：仅保存虚构/脱敏文字，不把有限扫描当作匿名保证。
        # 来源可保存HTTP(S)网页地址；URL路径不是本机文件路径，仍扫描其中的联系方式/凭据。
        source = self.metadata.source
        parts = urlsplit(source)
        if parts.scheme in {"http", "https"} and (parts.username or parts.password):
            raise ValueError("来源地址不能包含账户或密码。")
        if parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password:
            value["metadata"]["source"] = ""
            source_risks = set(find_sensitive_kinds(source)) - {"local_path"}
        else:
            source_risks = set()
        if source_risks or find_sensitive_kinds(value):
            raise ValueError("请先脱敏，不保存联系方式、路径或密钥。")
        return self


class Scope(InputModel):
    profile_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class DocumentScope(Scope):
    document_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class CreateProfile(InputModel):
    label: str = Field(min_length=1, max_length=80)
    storage_consent: Literal[True]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def consent(self):
        if not self.label.strip() or find_sensitive_kinds(self.label):
            raise ValueError("请使用不含联系方式的档案代称。")
        _safe_text(self.label)
        return self


class CreateDocument(Scope):
    kind: Literal["resume", "jd"]
    body: DocumentBody
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class SaveDraft(DocumentScope):
    revision: int = Field(ge=0)
    body: DocumentBody
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ConfirmVersion(DocumentScope):
    revision: int = Field(ge=0)
    confirmed: Literal[True]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ExtractScope(DocumentScope):
    revision: int = Field(ge=0)


class AnalyseVersions(Scope):
    resume_version_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    job_version_ids: list[str] = Field(min_length=1, max_length=20)
    data_kind: Literal["synthetic_private_test", "real_source_sanitized_draft"]
    analysis_confirmed: Literal[True]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def unique_jobs(self):
        import re
        if len(set(self.job_version_ids)) != len(self.job_version_ids) or any(
            re.fullmatch(r"[a-f0-9]{32}", value) is None for value in self.job_version_ids
        ):
            raise ValueError("请选择不重复的岗位版本。")
        return self


class AnalysisScope(Scope):
    analysis_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class Preferences(InputModel):
    directions: list[str] = Field(default_factory=list, max_length=10)
    cities: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def safe_preferences(self):
        for values in (self.directions, self.cities):
            if len(set(values)) != len(values) or any(not v.strip() or v != v.strip() or len(v) > 200 for v in values):
                raise ValueError()
        _validate_text_safety(self.model_dump())
        if find_sensitive_kinds(self.model_dump()):
            raise ValueError()
        return self


class SavePreferences(Scope):
    revision: int = Field(ge=0)
    body: Preferences
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class CompareJobs(AnalysisScope):
    preference_revision: int = Field(ge=0)
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ComparisonScope(Scope):
    comparison_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class SetJobState(DocumentScope):
    revision: int = Field(ge=0)
    availability: Literal["open", "not_considering", "closed"]
    application_status: Literal["未投递", "已投递", "测评", "面试", "录用", "未通过", "已撤回"]
    note: str = Field(default="", max_length=1000)
    confirmed: Literal[True]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def safe_note(self):
        _validate_text_safety(self.note)
        if find_sensitive_kinds(self.note):
            raise ValueError()
        return self


class NewTaskPreview(ComparisonScope):
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class TaskText(InputModel):
    title: str = Field(min_length=1, max_length=200)
    detail: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def safe_text(self):
        if not self.title.strip() or not self.detail.strip() or find_sensitive_kinds([self.title, self.detail]):
            raise ValueError()
        _validate_text_safety([self.title, self.detail])
        return self


class ConfirmTaskItem(TaskText):
    key: str = Field(min_length=1, max_length=200)


class ConfirmTasks(Scope):
    preview_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    items: list[ConfirmTaskItem] = Field(min_length=1, max_length=100)
    confirmed: Literal[True]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ActionScope(Scope):
    action_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class EditTask(ActionScope, TaskText):
    revision: int = Field(ge=0)
    status: Literal["pending", "completed"]
    confirmed: Literal[True]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class MergeTasks(ActionScope):
    target_action_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    revision: int = Field(ge=0)
    target_revision: int = Field(ge=0)
    confirmed: Literal[True]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class StartTimer(Scope):
    mode: Literal['stopwatch', 'countdown', 'focus', 'break']
    duration_seconds: int | None = Field(default=None, ge=1, le=86400)
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode='after')
    def duration(self):
        if (self.mode == 'countdown') != (self.duration_seconds is not None):
            raise ValueError('只有倒计时须指定1—86400秒，其余模式使用固定默认值。')
        return self


class TimerScope(Scope):
    timer_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ControlTimer(TimerScope):
    revision: int = Field(ge=0)
    action: Literal['pause', 'resume', 'stop']
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class NewConversation(AnalysisScope):
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ConversationScope(Scope):
    conversation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class PreviewChat(ConversationScope):
    text: str = Field(min_length=1, max_length=2000)
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def safe_message(self):
        if not self.text.strip() or find_sensitive_kinds(self.text):
            raise ValueError("请使用脱敏问题。")
        _validate_text_safety(self.text)
        return self


class SendChat(ConversationScope):
    preview_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    confirmed: Literal[True]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class CancelChat(ConversationScope):
    run_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class AcceptProposal(ConversationScope):
    proposal_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    title: str = Field(min_length=1, max_length=200)
    detail: str = Field(min_length=1, max_length=2000)
    confirmed: Literal[True]
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def safe_action(self):
        if not self.title.strip() or not self.detail.strip() or find_sensitive_kinds([self.title, self.detail]):
            raise ValueError("行动内容须脱敏且不能为空。")
        _validate_text_safety([self.title, self.detail])
        return self


def validate_snapshot(kind, body):
    """可确认纯文字版本；若填写结构化资料，必须符合旧核心契约。"""
    body = DocumentBody.model_validate(body)
    if not body.structured_json.strip():
        return False
    data = read_json(body.structured_json)
    error = validate_candidate_evidence(data) if kind == "resume" else validate_job(data)
    if error:
        raise ValueError("结构化资料不符合原有数据契约，请修正或暂存草稿。")
    if kind == "resume" and any(e["verified"] is not False for e in data["evidence"]):
        raise ValueError("导入证据必须保持待核实。")
    return True
