"""偏好分组与证据优先级：确定性理由，不提供概率或任意加权分数。"""

from datetime import date, datetime, timedelta, timezone


RULE_VERSION = "workspace_priority_v1"


def hong_kong_today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def rank_jobs(snapshots, reports, preferences, states, joined, today):
    rows = []
    for snapshot, report in zip(snapshots, reports, strict=True):
        body, state = snapshot["body"], states[snapshot["document_id"]]
        meta = body["metadata"]
        reasons, excluded = [], []
        if state["availability"] == "not_considering":
            excluded.append("用户明确不考虑")
        if state["availability"] == "closed":
            excluded.append("用户标记已关闭")
        deadline = date.fromisoformat(meta["deadline"]) if meta.get("deadline") else None
        if deadline and deadline < today:
            excluded.append("截止日期已过（依据所选版本记录）")
        preference_keys = []
        for name, field in (("方向", "direction"), ("地点", "city")):
            preferred = preferences["directions" if field == "direction" else "cities"]
            value = meta.get(field, "")
            if not preferred:
                key, reason = 0, name + "偏好中立" + ("；资料未知" if not value else "")
            elif not value:
                key, reason = 2, name + "未知，独立显示，不认定不匹配"
            elif value.strip().casefold() in {v.casefold() for v in preferred}:
                key, reason = 0, name + "符合明确偏好：" + value
            else:
                key, reason = 1, name + "已知，未列入偏好：" + value
            preference_keys.append(key)
            reasons.append(reason)
        required = [m for m in report["matches"] if m["category"] == "required"]
        if any(m["status"] in {"matched", "partial"} for m in required):
            evidence_group, evidence_reason = 0, "有已核实必需要求证据支持；仍须核对具体覆盖范围"
        elif any(m["status"] == "unverified" for m in required):
            evidence_group, evidence_reason = 1, "有待核实必需要求证据关联，不等于已匹配"
        else:
            evidence_group, evidence_reason = 2, "暂无必需要求关联证据（或未列必需要求），不代表缺少现实能力"
        reasons.extend([evidence_reason, "已知截止日期：" + deadline.isoformat() if deadline else "截止日期未知，日期排序置后", "同组最终按资料加入顺序"])
        key = (1, 0, 0, 0, (False, 0), joined[snapshot["document_id"]]) if excluded else (
            0, *preference_keys, evidence_group, (deadline is None, deadline.toordinal() if deadline else 0), joined[snapshot["document_id"]])
        rows.append({"version_id": snapshot["version_id"], "document_id": snapshot["document_id"], "number": snapshot["number"],
                     "title": body["title"], "metadata": meta, "state": state, "group": "separate" if excluded else "active",
                     "reasons": excluded + reasons, "evidence_group": evidence_group, "sort_key": key,
                     "qualification_status": "unverified", "recruitment_validity": "not_verified"})
    rows.sort(key=lambda row: row["sort_key"])
    for row in rows:
        del row["sort_key"]
    return rows
