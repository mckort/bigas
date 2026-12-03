"""Delivery mode for board AI: repo PR vs external publish."""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from bigas.tickets.labels import normalize_label, normalize_labels

DELIVERY_MODE_REPO_PR = "repo_pr"
DELIVERY_MODE_EXTERNAL = "external_publish"
EXTERNAL_PUBLISH_LABEL = "external-publish"

KNOWN_CHANNELS = ("devto", "hn", "x", "linkedin", "email")

_MODE_LINE_RE = re.compile(
    r"(?im)^\s*delivery_mode\s*:\s*(repo_pr|external_publish)\s*$"
)
_CHANNELS_LINE_RE = re.compile(
    r"(?im)^\s*channels\s*:\s*(.+?)\s*$"
)


def normalize_delivery_mode(raw: Any) -> str:
    text = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if text in ("external", "external_publish", "externalpublish", "outreach"):
        return DELIVERY_MODE_EXTERNAL
    if text in ("repo", "repo_pr", "repopr", "pr", "code"):
        return DELIVERY_MODE_REPO_PR
    return ""


def has_external_publish_label(labels: Optional[Iterable[Any]] = None) -> bool:
    wanted = normalize_label(EXTERNAL_PUBLISH_LABEL)
    return any(normalize_label(item) == wanted for item in (labels or []))


def normalize_channels(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,/|;]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        parts = list(raw)
    else:
        parts = [raw]
    out: List[str] = []
    seen: set[str] = set()
    aliases = {
        "dev.to": "devto",
        "dev_to": "devto",
        "hackernews": "hn",
        "hacker_news": "hn",
        "twitter": "x",
        "twitter/x": "x",
    }
    for part in parts:
        name = str(part or "").strip().lower().replace(" ", "")
        name = aliases.get(name, name)
        name = name.strip(".,")
        if not name or name not in KNOWN_CHANNELS or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


def parse_delivery_mode_from_text(text: str) -> Tuple[str, List[str]]:
    """Parse delivery_mode / channels lines from research or plan markdown."""
    body = text or ""
    mode = ""
    m = _MODE_LINE_RE.search(body)
    if m:
        mode = normalize_delivery_mode(m.group(1))
    channels: List[str] = []
    c = _CHANNELS_LINE_RE.search(body)
    if c:
        channels = normalize_channels(c.group(1))
    return mode, channels


def parse_delivery_mode(
    description: str = "",
    labels: Optional[Iterable[Any]] = None,
    *,
    research_text: str = "",
    plan_text: str = "",
) -> Dict[str, Any]:
    """
    Resolve delivery mode and channels.

    Label ``external-publish`` wins so a human can flip mode at Description
    approval without editing markdown. Otherwise parse Research (then Plan).
    Default is ``repo_pr``.
    """
    labels_list = list(labels or [])
    label_external = has_external_publish_label(labels_list)

    research = (research_text or "").strip()
    plan = (plan_text or "").strip()
    if not research or not plan:
        # Lazy import to avoid cycles when description helpers call delivery.
        from bigas.resources.product.jira_automation.description import (
            PLAN_HEADING,
            RESEARCH_HEADING,
            extract_section,
        )

        if not research:
            research = extract_section(description or "", RESEARCH_HEADING)
        if not plan:
            plan = extract_section(description or "", PLAN_HEADING)

    mode_from_text, channels = parse_delivery_mode_from_text(research)
    if not mode_from_text or not channels:
        plan_mode, plan_channels = parse_delivery_mode_from_text(plan)
        if not mode_from_text:
            mode_from_text = plan_mode
        if not channels:
            channels = plan_channels

    if label_external:
        mode = DELIVERY_MODE_EXTERNAL
        source = "label"
    elif mode_from_text:
        mode = mode_from_text
        source = "research" if mode_from_text else "default"
        # Prefer research over plan for source naming
        if parse_delivery_mode_from_text(research)[0]:
            source = "research"
        elif parse_delivery_mode_from_text(plan)[0]:
            source = "plan"
    else:
        mode = DELIVERY_MODE_REPO_PR
        source = "default"

    return {
        "mode": mode,
        "channels": channels,
        "source": source,
        "external": mode == DELIVERY_MODE_EXTERNAL,
    }


def labels_with_delivery_mode(
    labels: Optional[Iterable[Any]],
    *,
    mode: str,
) -> List[str]:
    """Return labels with ``external-publish`` added or removed for ``mode``."""
    current = normalize_labels(labels)
    wanted = normalize_label(EXTERNAL_PUBLISH_LABEL)
    without = [item for item in current if item != wanted]
    if normalize_delivery_mode(mode) == DELIVERY_MODE_EXTERNAL:
        return without + [wanted]
    return without


def sync_delivery_label_comment(*, mode: str, previous: Sequence[str], next_labels: Sequence[str]) -> str:
    prev_had = has_external_publish_label(previous)
    next_had = has_external_publish_label(next_labels)
    if prev_had == next_had:
        return f"delivery_mode={normalize_delivery_mode(mode) or DELIVERY_MODE_REPO_PR}"
    if next_had:
        return f"delivery_mode={DELIVERY_MODE_EXTERNAL}; added label `{EXTERNAL_PUBLISH_LABEL}`"
    return f"delivery_mode={DELIVERY_MODE_REPO_PR}; removed label `{EXTERNAL_PUBLISH_LABEL}`"
