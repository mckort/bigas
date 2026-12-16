"""Human-readable MCP tools/call text for clients that only show content[].text."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

DESCRIPTION_MAX = 2000
COMMENT_BODY_MAX = 1000


def clip_text(text: Any, max_len: int) -> str:
    raw = str(text or "")
    if len(raw) <= max_len:
        return raw
    return raw[: max(0, max_len - 18)].rstrip() + "\n[... truncated]"


def _ticket_title(payload: Dict[str, Any]) -> str:
    return str(payload.get("title") or payload.get("summary") or payload.get("key") or "").strip()


def _format_labels(labels: Any) -> str:
    if not labels:
        return ""
    if isinstance(labels, list):
        items = [str(x).strip() for x in labels if str(x).strip()]
        if items:
            return ", ".join(items)
    return ""


def _actor_label(actor: Any) -> str:
    if isinstance(actor, dict):
        name = str(actor.get("display_name") or "").strip()
        return name or str(actor.get("id") or "").strip()
    return str(actor or "").strip()


def _format_implementer(payload: Dict[str, Any]) -> str:
    """Active Implementer lease from claim blob or flat claimed_by fields."""
    claim = payload.get("claim")
    if isinstance(claim, dict) and claim:
        holder = str(claim.get("claimed_by_label") or "").strip() or _actor_label(
            claim.get("claimed_by")
        )
        expires = str(claim.get("claim_expires_at") or "").strip()
    else:
        holder = (
            str(payload.get("claimed_by_label") or "").strip()
            or _actor_label(payload.get("implementer"))
            or _actor_label(payload.get("claimed_by"))
        )
        expires = str(payload.get("claim_expires_at") or "").strip()
    if not holder:
        return ""
    if expires:
        return f"{holder} (until {expires})"
    return holder


def _format_comments_block(comments: Any) -> str:
    if not isinstance(comments, list) or not comments:
        return ""
    lines: List[str] = ["", "Comments:"]
    for item in comments:
        if not isinstance(item, dict):
            continue
        author = str(item.get("author") or item.get("author_name") or "Unknown").strip()
        when = str(item.get("created_at") or item.get("created") or "").strip()
        body = clip_text(item.get("body"), COMMENT_BODY_MAX)
        if not body:
            continue
        prefix = f"- [{author}"
        if when:
            prefix += f" @ {when}"
        prefix += "]: "
        lines.append(prefix + body.replace("\n", " "))
    if len(lines) <= 2:
        return ""
    return "\n".join(lines)


def format_ticket_issue(payload: Dict[str, Any]) -> str:
    key = str(payload.get("key") or "").strip()
    if not key:
        return ""
    title = _ticket_title(payload)
    status = str(payload.get("status") or "").strip()
    header = f"[{key}] {title}"
    if status:
        header += f" ({status})"
    parts = [header]
    labels = _format_labels(payload.get("labels"))
    if labels:
        parts.append(f"Labels: {labels}")
    roles = []
    reporter = _actor_label(payload.get("reporter"))
    owner = _actor_label(payload.get("owner") or payload.get("assignee"))
    implementer = _format_implementer(payload)
    if reporter:
        roles.append(f"Reporter: {reporter}")
    if owner:
        roles.append(f"Owner: {owner}")
    if implementer:
        roles.append(f"Implementer: {implementer}")
    if roles:
        parts.append(" | ".join(roles))
    up_next = payload.get("up_next")
    if up_next is True:
        parts.append("Up next: yes")
    elif up_next is False and "up_next" in payload:
        parts.append("Up next: no")
    url = str(payload.get("url") or "").strip()
    if url:
        parts.append(f"URL: {url}")
    if payload.get("description"):
        parts.append("")
        parts.append(clip_text(payload.get("description"), DESCRIPTION_MAX))
    parts.append(_format_comments_block(payload.get("comments")))
    return "\n".join(part for part in parts if part is not None).strip()


def _format_lookup_result(body: Dict[str, Any]) -> Optional[str]:
    issues = body.get("issues")
    if isinstance(issues, list) and issues:
        blocks = [format_ticket_issue(item) for item in issues if isinstance(item, dict)]
        blocks = [b for b in blocks if b]
        if blocks:
            return "\n\n".join(blocks)
    issue = body.get("issue")
    if isinstance(issue, dict):
        text = format_ticket_issue(issue)
        if text:
            return text
    return None


def format_mcp_tool_response_text(tool_name: str, body: Dict[str, Any]) -> Optional[str]:
    """Return MCP text content for a tool JSON body, or None to fall back to JSON encoding."""
    if not isinstance(body, dict):
        return None

    chat = body.get("chat_summary")
    if isinstance(chat, str) and chat.strip():
        return chat.strip()

    name = (tool_name or "").strip()

    if name == "create_ticket" and body.get("ok") and body.get("key"):
        key = body["key"]
        title = _ticket_title(body)
        lines = [f"Created ticket {key}: {title}"]
        labels = _format_labels(body.get("labels"))
        if labels:
            lines.append(f"Labels: {labels}")
        url = str(body.get("url") or "").strip()
        if url:
            lines.append(f"URL: {url}")
        return "\n".join(lines)

    if name == "update_ticket" and body.get("ok") and body.get("key"):
        key = body["key"]
        title = _ticket_title(body)
        lines = [f"Updated ticket {key}: {title}"]
        labels = _format_labels(body.get("labels"))
        if labels:
            lines.append(f"Labels: {labels}")
        url = str(body.get("url") or "").strip()
        if url:
            lines.append(f"URL: {url}")
        return "\n".join(lines)

    if name == "comment_ticket" and body.get("ok") and body.get("key"):
        key = body["key"]
        comment = body.get("comment")
        comment_body = comment.get("body") if isinstance(comment, dict) else None
        preview = clip_text(body.get("comment_preview") or comment_body, 200)
        if preview:
            return f"Added comment to {key}: {preview}"
        return f"Added comment to {key}"

    if name == "lookup_ticket" and body.get("ok"):
        lookup_text = _format_lookup_result(body)
        if lookup_text:
            return lookup_text

    key = body.get("key")
    if body.get("ok") and key and (_ticket_title(body) or body.get("description") or body.get("labels")):
        ticket_text = format_ticket_issue(body)
        if ticket_text:
            return ticket_text

    summary = body.get("summary")
    if isinstance(summary, str) and summary.strip() and not key:
        return summary.strip()

    return None


def mcp_response_text(tool_name: str, body: Any, *, fallback_json: str) -> str:
    if isinstance(body, dict):
        formatted = format_mcp_tool_response_text(tool_name, body)
        if formatted:
            return formatted
    if isinstance(body, dict):
        summary = body.get("summary")
        if isinstance(summary, str) and summary.strip() and not body.get("key"):
            return summary.strip()
        return json.dumps(body, ensure_ascii=False)
    return fallback_json