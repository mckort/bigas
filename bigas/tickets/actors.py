"""Reporter and assignee actors on board cards (humans and gateway agents)."""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

ACTOR_HEADER = "X-Bigas-Actor"

_INTERNAL_AGENTS = {
    "cursor": "Cursor",
    "claude": "Claude",
    "grok": "Grok",
    "pm": "Product",
    "cto": "CTO",
    "okr": "OKR loop",
    "product": "Product",
    "chief_of_staff": "Chief of Staff",
}


def default_reporter() -> Dict[str, str]:
    actor_id = (os.environ.get("BIGAS_DEFAULT_REPORTER_ID") or "marcus").strip() or "marcus"
    name = (os.environ.get("BIGAS_DEFAULT_REPORTER_NAME") or "Marcus").strip() or "Marcus"
    return {"type": "human", "id": actor_id, "display_name": name}


def normalize_actor(value: Any, *, required: bool = False) -> Optional[Dict[str, str]]:
    if value is None or value == "":
        return default_reporter() if required else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return default_reporter() if required else None
        return _actor_from_token(text)
    if not isinstance(value, dict):
        return default_reporter() if required else None
    actor_type = str(value.get("type") or "human").strip().lower()
    if actor_type not in {"human", "agent"}:
        actor_type = "agent" if actor_type == "bot" else "human"
    actor_id = str(value.get("id") or "").strip()
    name = str(value.get("display_name") or value.get("name") or "").strip()
    if not actor_id and name:
        actor_id = _slug(name)
    if not actor_id:
        return default_reporter() if required else None
    if not name:
        name = _display_for_id(actor_id, actor_type)
    return {"type": actor_type, "id": actor_id, "display_name": name}


def parse_assignee_input(value: Any) -> Optional[Dict[str, str]]:
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        return normalize_actor(value, required=False)
    text = str(value).strip()
    if not text or text.lower() in {"unassigned", "none", "null"}:
        return None
    return _actor_from_token(text)


def _actor_from_token(text: str) -> Dict[str, str]:
    lowered = text.strip().lower()
    if lowered in _INTERNAL_AGENTS:
        return {
            "type": "agent",
            "id": lowered,
            "display_name": _INTERNAL_AGENTS[lowered],
        }
    if lowered.startswith("agent:"):
        agent_id = lowered.split(":", 1)[1].strip() or lowered
        return {
            "type": "agent",
            "id": agent_id,
            "display_name": _display_for_id(agent_id, "agent"),
        }
    if "@" in text:
        local = text.split("@", 1)[0].strip() or text
        return {
            "type": "human",
            "id": _slug(local),
            "display_name": local.title() if local.islower() else local,
        }
    # Human display name or free-text assignee from legacy cards.
    return {
        "type": "human",
        "id": _slug(text),
        "display_name": text,
    }


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return slug[:40] or "user"


def _display_for_id(actor_id: str, actor_type: str) -> str:
    key = (actor_id or "").strip().lower()
    if actor_type == "agent" and key in _INTERNAL_AGENTS:
        return _INTERNAL_AGENTS[key]
    if actor_type == "agent":
        return key.replace("-", " ").title() if key else "Agent"
    return actor_id.replace("-", " ").title() if actor_id else "Someone"


def human_actor_from_user(user: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if not user:
        return default_reporter()
    email = str(user.get("email") or "").strip()
    if "@" in email:
        local = email.split("@", 1)[0].strip() or email
        return {
            "type": "human",
            "id": _slug(local),
            "display_name": local.title() if local.islower() else local,
        }
    uid = str(user.get("uid") or "").strip() or "user"
    return {"type": "human", "id": _slug(uid), "display_name": uid}


def agent_actor_from_gateway(agent: Dict[str, Any]) -> Dict[str, str]:
    if agent.get("kind") == "owner":
        name = str(agent.get("name") or "Owner").strip()
        label = name
        if label.lower().startswith("you ("):
            label = "Owner"
        return {
            "type": "human",
            "id": _slug(agent.get("id") or "owner"),
            "display_name": label,
        }
    agent_id = str(agent.get("id") or "agent").strip() or "agent"
    display = str(agent.get("name") or agent_id).strip() or agent_id
    return {"type": "agent", "id": agent_id, "display_name": display}


def actor_from_header(raw: Optional[str]) -> Optional[Dict[str, str]]:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return parse_assignee_input(text)
    if not isinstance(payload, dict):
        return None
    return normalize_actor(payload, required=False)


def request_creation_reporter(explicit: Any = None) -> Dict[str, str]:
    if explicit is not None and explicit != "":
        parsed = normalize_actor(explicit, required=False)
        if parsed:
            return parsed
    try:
        from flask import g, has_request_context

        if has_request_context():
            actor = getattr(g, "ticket_actor", None)
            if isinstance(actor, dict) and actor.get("id"):
                return normalize_actor(actor, required=True)
            header = actor_from_header(
                (getattr(g, "ticket_actor_header", None) or "")
            )
            if header:
                return header
            from flask import request

            header = actor_from_header(request.headers.get(ACTOR_HEADER))
            if header:
                return header
    except Exception:
        pass
    return default_reporter()


def actor_display(actor: Any) -> str:
    normalized = normalize_actor(actor, required=False)
    if not normalized:
        return "Unassigned"
    return str(normalized.get("display_name") or normalized.get("id") or "Unknown")


def actor_matches_filter(actor: Any, needle: str) -> bool:
    token = (needle or "").strip().lower()
    if not token:
        return True
    normalized = normalize_actor(actor, required=False)
    if token in {"unassigned", "none"}:
        return normalized is None
    if not normalized:
        return False
    return token in {
        str(normalized.get("id") or "").lower(),
        str(normalized.get("display_name") or "").lower(),
        str(normalized.get("display_name") or "").replace(" ", "").lower(),
    }


def normalize_ticket_actors(ticket: Dict[str, Any]) -> Dict[str, Any]:
    """Backfill and coerce legacy string assignees into structured actors."""
    out = dict(ticket)
    reporter = out.get("reporter")
    if reporter is None or reporter == "":
        out["reporter"] = default_reporter()
    else:
        out["reporter"] = normalize_actor(reporter, required=True)

    raw_assignee = out.get("assignee")
    if isinstance(raw_assignee, str):
        out["assignee"] = parse_assignee_input(raw_assignee)
    elif raw_assignee in (None, ""):
        out["assignee"] = None
    else:
        out["assignee"] = normalize_actor(raw_assignee, required=False)
    return out


def actor_bucket(actor: Any) -> str:
    return actor_display(actor)


def shipped_counts_by_actor(cards: List[Dict[str, Any]], field: str) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for card in cards:
        label = actor_bucket(card.get(field))
        counts[label] = counts.get(label, 0) + 1
    return counts


def split_human_agent_cards(cards: List[Dict[str, Any]]) -> Dict[str, int]:
    human = 0
    agent = 0
    for card in cards:
        assignee = card.get("assignee")
        if not isinstance(assignee, dict):
            continue
        if assignee.get("type") == "agent":
            agent += 1
        elif assignee.get("type") == "human":
            human += 1
    return {"human": human, "agent": agent}


def jira_agent_label(actor: Optional[Dict[str, str]]) -> Optional[str]:
    if not actor or actor.get("type") != "agent":
        return None
    agent_id = str(actor.get("id") or "").strip().lower()
    if not agent_id:
        return None
    return f"agent:{agent_id}"


def jira_assignee_fields(actor: Optional[Dict[str, str]]) -> Dict[str, Any]:
    """Map an actor to a Jira user object and any agent labels.

    ``user`` is that Jira user object (``displayName``), for either the
    assignee or the reporter field. ``assignee`` is the same object.
    """
    if not actor:
        user = None
        extra_labels: List[str] = []
    elif actor.get("type") == "human":
        name = str(actor.get("display_name") or actor.get("id") or "").strip()
        user = {"displayName": name} if name else None
        extra_labels = []
    else:
        label = jira_agent_label(actor)
        user = None
        extra_labels = [label] if label else []
    return {"user": user, "assignee": user, "extra_labels": extra_labels}


def list_assignable_actor_options(extra_agents: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, str]]:
    seen = set()
    options: List[Dict[str, str]] = []
    for agent_id, label in sorted(_INTERNAL_AGENTS.items()):
        seen.add(agent_id)
        options.append({"type": "agent", "id": agent_id, "display_name": label})
    for agent in extra_agents or []:
        if not isinstance(agent, dict):
            continue
        agent_id = str(agent.get("id") or "").strip()
        if not agent_id or agent_id in seen:
            continue
        seen.add(agent_id)
        options.append(
            {
                "type": "agent",
                "id": agent_id,
                "display_name": str(agent.get("name") or agent_id).strip() or agent_id,
            }
        )
    reporter = default_reporter()
    if reporter["id"] not in seen:
        options.insert(0, reporter)
    return options