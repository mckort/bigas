"""OKR Design and plan: live status + concrete work items toward Key Results."""

from __future__ import annotations

import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence

from bigas.okr.context import format_evidence_pack, gather_okr_evidence
from bigas.portfolio import ISSUE_KEY_RE as _ISSUE_KEY_RE
from bigas.okr.model import normalize_key_results
from bigas.okr.research import _extract_json_object

logger = logging.getLogger(__name__)

DEFAULT_THINKING_BUDGET = 4_096
MAX_TASKS_PER_KR = 3
MAX_TASKS_TOTAL = 10

_WIRE_TITLE_RE = re.compile(r"^wire weekly snapshot for\b", re.I)
_INSTRUMENT_TITLE_RE = re.compile(r"^instrument:\s*", re.I)
_DONE_STATUSES = frozenset({"done"})
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "for",
        "from",
        "in",
        "into",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
        "via",
        "add",
        "update",
        "create",
        "make",
        "write",
    }
)
_SURFACE_WORDS = frozenset(
    {
        "homepage",
        "website",
        "web",
        "interface",
        "site",
        "page",
        "readme",
        "chat",
        "ui",
        "docs",
        "documentation",
        "bigas",
        "me",
    }
)
_DISTINCTIVE_PAIRS = frozenset(
    {
        ("star", "github"),
        ("github", "star"),
        ("x", "follow"),
        ("twitter", "card"),
        ("fork", "deploy"),
        ("fork", "run"),
    }
)

def founder_execution_label() -> str:
    name = (os.environ.get("BIGAS_FOUNDER_NAME") or "Marcus").strip() or "Marcus"
    return f"needs {name}"


def proposal_impact_score(expected_effect: float, confidence: float, effort: float) -> float:
    if effort <= 0:
        return 0.0
    return (float(expected_effect) * float(confidence)) / float(effort)


def _coerce_proposal_metric(raw: Any, *, default: float) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value) or value < 0:
        return default
    return value


def _execution_mode_for_task(item: Dict[str, Any]) -> str:
    explicit = str(item.get("execution_mode") or "").strip().lower()
    if explicit in {"ai_doable", "ai-doable"}:
        return "ai_doable"
    founder_need = founder_execution_label().lower()
    if explicit == founder_need or explicit.startswith("needs "):
        return founder_execution_label()
    if item.get("existing_key"):
        return founder_execution_label()
    return "ai_doable" if bool(item.get("ai_doable")) else founder_execution_label()


def enrich_task_proposal_scoring(item: Dict[str, Any]) -> Dict[str, Any]:
    """Attach funnel scoring fields and a deterministic impact_score."""
    out = dict(item)
    funnel_step = str(item.get("funnel_step") or item.get("funnel") or "").strip().lower()
    if funnel_step:
        out["funnel_step"] = funnel_step.replace(" ", "_")
    expected_effect = _coerce_proposal_metric(item.get("expected_effect"), default=0.0)
    confidence = _coerce_proposal_metric(item.get("confidence"), default=0.0)
    # 0–1 is already normalized. Values above 5 are percentages; 1–5 is the rubric.
    # Clamp so a later enrich pass does not divide the same number again.
    if confidence > 5.0:
        confidence = confidence / 100.0
    elif confidence > 1.0:
        confidence = confidence / 5.0
    confidence = min(1.0, max(0.0, confidence))
    effort = _coerce_proposal_metric(item.get("effort"), default=0.0)
    if effort <= 0:
        effort = 3.0
    execution_mode = _execution_mode_for_task(item)
    out["expected_effect"] = expected_effect
    out["confidence"] = confidence
    out["effort"] = effort
    out["execution_mode"] = execution_mode
    out["ai_doable"] = execution_mode == "ai_doable"
    out["impact_score"] = proposal_impact_score(expected_effect, confidence, effort)
    predicted = str(item.get("expected_effect_note") or item.get("predicted_effect") or "").strip()
    if predicted:
        out["predicted_effect"] = predicted
    return out


def sort_proposals_by_impact(tasks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    enriched = [enrich_task_proposal_scoring(t) for t in tasks]
    return sorted(
        enriched,
        key=lambda row: (
            -(row.get("impact_score") or 0),
            str(row.get("title") or ""),
        ),
    )


def plan_includes_funnel_sections(markdown: str) -> bool:
    text = (markdown or "").lower()
    return "funnel" in text and "bottleneck" in text and "ranked proposal" in text


def _markdown_table_cell(value: Any) -> str:
    """Keep a cell on one row. Pipes and newlines would split the table."""
    text = "" if value is None else str(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
    return text.replace("|", "\\|")


def _usable_funnel_diagnosis(funnel_diagnosis: Any) -> Optional[Dict[str, Any]]:
    """Stages or a bottleneck worth a diagnosis section. Empty input is omitted."""
    if not isinstance(funnel_diagnosis, dict):
        return None
    bottleneck = str(funnel_diagnosis.get("bottleneck") or "").strip()
    raw_stages = funnel_diagnosis.get("stages")
    stages = (
        [stage for stage in raw_stages if isinstance(stage, dict)]
        if isinstance(raw_stages, list)
        else []
    )
    if not bottleneck and not stages:
        return None
    return {"bottleneck": bottleneck, "stages": stages}


def render_funnel_plan_markdown(
    funnel_diagnosis: Any,
    tasks: Sequence[Dict[str, Any]],
) -> str:
    lines: List[str] = []
    usable = _usable_funnel_diagnosis(funnel_diagnosis)
    if usable:
        lines.extend(["## Funnel diagnosis", ""])
        stages = usable["stages"]
        if stages:
            lines.append("| Step | Metric | Value | Note |")
            lines.append("| --- | --- | --- | --- |")
            for stage in stages:
                step = _markdown_table_cell(stage.get("step") or stage.get("funnel_step") or "")
                metric = _markdown_table_cell(stage.get("metric") or "")
                value = stage.get("value") if stage.get("value") is not None else ""
                note = _markdown_table_cell(stage.get("note") or "")
                lines.append(
                    f"| {step} | {metric} | {_markdown_table_cell(value)} | {note} |"
                )
            lines.append("")
        bottleneck = usable["bottleneck"]
        if bottleneck:
            lines.append(f"**Bottleneck:** {bottleneck}")
            lines.append("")
    ranked = sort_proposals_by_impact(tasks)
    lines.extend(["## Ranked proposals", ""])
    lines.append(
        "| Rank | Title | Funnel step | Expected effect | Confidence | Effort | Score | Execution mode |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for idx, task in enumerate(ranked, start=1):
        effect = task.get("predicted_effect") or task.get("expected_effect")
        lines.append(
            "| {rank} | {title} | {step} | {effect} | {confidence} | {effort} | {score} | {mode} |".format(
                rank=idx,
                title=_markdown_table_cell(task.get("title") or ""),
                step=_markdown_table_cell(task.get("funnel_step") or ""),
                effect=_markdown_table_cell(effect),
                confidence=_markdown_table_cell(task.get("confidence")),
                effort=_markdown_table_cell(task.get("effort")),
                score=_markdown_table_cell(round(task.get("impact_score") or 0, 2)),
                mode=_markdown_table_cell(task.get("execution_mode") or ""),
            )
        )
    return "\n".join(lines)


def ensure_plan_markdown_structure(
    plan_md: str,
    tasks: Sequence[Dict[str, Any]],
    funnel_diagnosis: Any = None,
) -> str:
    base = (plan_md or "").strip()
    if plan_includes_funnel_sections(base):
        return base
    header = render_funnel_plan_markdown(funnel_diagnosis, tasks).strip()
    if not base:
        return header
    lowered = base.lower()
    # A second pass must not stack another ranked table when diagnosis is absent
    # or the headings are already present (a hollow diagnosis has no "bottleneck").
    if "## ranked proposals" in lowered and (
        "## funnel diagnosis" in lowered or _usable_funnel_diagnosis(funnel_diagnosis) is None
    ):
        return base
    return f"{header}\n\n{base}"


def okr_in_progress_system() -> str:
    """Pulse prompt. Founder label is read when the prompt is built, not at import."""
    founder_label = founder_execution_label()
    return f"""You are a Chief of Staff during the weekly OKR pulse for an Objective
already In Progress.

Only Key Results that are at_risk, off_track, or unmeasured need new steps. On-track KRs need
nothing from you this week.

For each at-risk KR, propose 1–3 concrete next steps via propose_tasks (and set_notes with a short
summary). Each step is an action — never restate the KR title. Done tickets are history: if the KR
is still red, propose a different lever, not a duplicate of closed work.

Score proposals with funnel_step, expected_effect, confidence (0.1–1.0), effort (1–5), then rank by
(expected_effect × confidence) ÷ effort. execution_mode is ai_doable or {founder_label} — a label
only, never a reason to rank lower.

- ai_doable=true when an AI agent can do the first pass. Open a new To Do (title, description, kr_id).
- Human gates (approvals, manual columns): set ai_doable=false and existing_key to the open ticket
  key (e.g. SHOP-36). Do not clone that gate into a new card.
- Skip open duplicates, KR clones, analytics-wiring tickets, and work already live in evidence.

Update KR currents from evidence when numbers are present. Never auto-start cards. Call done when
finished.
"""


def okr_plan_system() -> str:
    """Plan prompt. Founder label is read when the prompt is built, not at import."""
    founder_label = founder_execution_label()
    return f"""You are a Chief of Staff planning work toward committed Key Results.

The Objective and its Key Results already exist. KRs are the scoreboard — never
turn a KR into a ticket, and never create tickets whose only job is to pull
analytics (GA4 / GitHub / Jira / internal board snapshots, “wire weekly”,
instrumentation of a source that already has a number). Design and plan itself
reads live evidence and updates KR current values.

How to work:
1. From the evidence pack (GA4, ads, store, revenue, site, board), reconstruct
   the conversion funnel with numbers where available:
   traffic → store/product visit → signup/workspace → order/paying
   Name the single weakest step (the bottleneck) with supporting evidence.
2. Set each measurable KR's current to a number that is in the evidence.
   If the evidence has no number, omit that KR from key_result_updates.
   Do not invent currents.
3. Brainstorm concrete initiatives that would move the bottleneck and the KRs.
   Tasks are actions (launch ads, cold outreach, publish a page, fix checkout)
   — not restatements of the KR title. When traffic is the bottleneck, prefer
   acquisition and distribution over another on-site CTA or banner tweak.
4. For every candidate initiative, set:
   - funnel_step: traffic | store_visit | signup | paying
   - expected_effect: numeric magnitude on the target metric (same unit scale
     across proposals, e.g. +200 sessions/week or +2 paying customers)
   - confidence: 0.1–1.0
   - effort: 1–5 (1=trivial, 5=multi-week founder or vendor work)
   - execution_mode: ai_doable OR {founder_label}
     Human-only: paid ads buy/setup, partnerships, budget, legal, in-person sales,
     sending cold email, direct outreach. ai_doable is metadata only — never use
     it to filter, skip, or rank proposals.
5. Rank ALL candidates by score = (expected_effect × confidence) ÷ effort,
   highest first. Open tasks in that order (still 1–3 tasks per KR, at most 10
   total). A {founder_label} item must stay at rank #1 when it has the highest score.
6. Same language as the Objective. Do not duplicate linked work — open or Done.
   Do not recreate something the site or repo already has (a CTA, badge, page,
   or guide that is live). Do not create Tasks named after a KR.

plan_markdown MUST include:
## Funnel diagnosis
(stages with numbers from evidence)
**Bottleneck:** <step>
## Ranked proposals
| Rank | Title | Funnel step | Expected effect | Confidence | Effort | Score | Execution mode |

Return JSON only — no markdown fences, no preamble.

JSON shape:
{{
  "briefing": "2-4 sentences for the human reviewing Design approval.",
  "funnel_diagnosis": {{
    "stages": [{{"step": "traffic", "metric": "sessions", "value": 0, "note": "from GA4"}}],
    "bottleneck": "traffic"
  }},
  "plan_markdown": "Markdown with Funnel diagnosis and Ranked proposals sections, then why the top items move each KR.",
  "key_result_updates": [
    {{"id": "kr-abc", "current": 0}}
  ],
  "tasks_to_create": [
    {{
      "title": "Short action title",
      "description": "What to do, done when, and which KR it should move.",
      "kr_id": "kr-abc",
      "funnel_step": "traffic",
      "expected_effect": 200,
      "confidence": 0.6,
      "effort": 3,
      "execution_mode": "{founder_label}",
      "ai_doable": false,
      "existing_key": "SHOP-36"
    }}
  ]
}}

existing_key is only for human gates — reference an open ticket instead of cloning it.
"""


@dataclass
class OkrPlanResult:
    tasks: List[Dict[str, Any]]
    plan_markdown: str
    briefing: str
    current_updates: List[Dict[str, Any]] = field(default_factory=list)
    model: str = ""
    used_llm: bool = False
    evidence: Dict[str, str] = field(default_factory=dict)
    at_cap: bool = False
    open_card_count: int = 0
    cap: int = 0
    wip_message: str = ""


def _thinking_budget() -> Optional[int]:
    raw = (os.environ.get("BIGAS_OKR_PLAN_THINKING_BUDGET") or "").strip()
    if raw.lower() in {"0", "none", "off", "false"}:
        return None
    if raw.lower() in {"", "default"}:
        return DEFAULT_THINKING_BUDGET
    try:
        value = int(raw)
        return value if value > 0 else None
    except ValueError:
        return DEFAULT_THINKING_BUDGET


def is_mechanical_okr_task(
    ticket: Dict[str, Any],
    key_results: Sequence[Dict[str, Any]],
) -> bool:
    """True for KR-title clones and analytics-wiring tickets from the old plan step."""
    title = str(ticket.get("title") or "").strip()
    if not title:
        return False
    if _WIRE_TITLE_RE.match(title) or _INSTRUMENT_TITLE_RE.match(title):
        return True
    lowered = title.lower()
    for kr in key_results:
        kr_title = str(kr.get("title") or "").strip().lower()
        if kr_title and lowered == kr_title:
            return True
    return False


def is_open_task(ticket: Dict[str, Any]) -> bool:
    status = str(ticket.get("status") or "").strip().lower()
    return status not in _DONE_STATUSES


def _content_tokens(title: str) -> List[str]:
    raw = re.findall(r"[a-z0-9]+", (title or "").lower())
    out: List[str] = []
    for tok in raw:
        if tok in _STOPWORDS or tok in _SURFACE_WORDS:
            continue
        if len(tok) < 2 and tok != "x":
            continue
        out.append(tok)
    if "x" in raw or "twitter" in raw:
        if "x" not in out:
            out.insert(0, "x")
    return out


def titles_are_same_work(left: str, right: str) -> bool:
    """True when two titles describe the same deliverable, including Done vs To Do wording."""
    a = (left or "").strip()
    b = (right or "").strip()
    if not a or not b:
        return False
    if a.lower() == b.lower():
        return True
    for phrase in re.findall(r"[\"']([^\"']{4,})[\"']", a):
        if phrase.lower() in b.lower():
            return True
    for phrase in re.findall(r"[\"']([^\"']{4,})[\"']", b):
        if phrase.lower() in a.lower():
            return True
    ta, tb = _content_tokens(a), _content_tokens(b)
    if not ta or not tb:
        return False
    sa, sb = set(ta), set(tb)
    overlap = sa & sb
    if (sa <= sb or sb <= sa) and len(overlap) >= 2:
        return True
    grams_a = set(zip(ta, ta[1:]))
    grams_b = set(zip(tb, tb[1:]))
    if grams_a & grams_b & _DISTINCTIVE_PAIRS:
        return True
    union = sa | sb
    return len(overlap) >= 3 and (len(overlap) / len(union)) >= 0.45


def already_in_evidence(title: str, evidence: Optional[Dict[str, str]]) -> bool:
    """True when site/repo evidence already shows the proposed deliverable."""
    if not evidence:
        return False
    blob = " ".join(str(v) for v in evidence.values()).lower()
    if not blob.strip():
        return False
    compact_blob = re.sub(r"[^a-z0-9]+", " ", blob)
    for phrase in re.findall(r"[\"']([^\"']{4,})[\"']", title or ""):
        normalized = re.sub(r"[^a-z0-9]+", " ", phrase.lower()).strip()
        if normalized and normalized in compact_blob:
            return True
    tokens = _content_tokens(title)
    for left, right in zip(tokens, tokens[1:]):
        pair = f"{left} {right}"
        if (left, right) in _DISTINCTIVE_PAIRS:
            compact = re.sub(r"[^a-z0-9]+", " ", blob)
            if pair in compact or f"{left} on {right}" in compact:
                return True
    return False


def is_duplicate_work(
    title: str,
    existing_titles: Iterable[str],
    *,
    evidence: Optional[Dict[str, str]] = None,
) -> bool:
    text = (title or "").strip()
    if not text:
        return True
    for other in existing_titles:
        if titles_are_same_work(text, str(other or "")):
            return True
    return already_in_evidence(text, evidence)


def linked_work_titles(
    tickets: Sequence[Dict[str, Any]],
    key_results: Sequence[Dict[str, Any]],
) -> set[str]:
    """Titles of linked work including Done. Mechanical KR clones are ignored."""
    titles: set[str] = set()
    for ticket in tickets:
        title = str(ticket.get("title") or "").strip()
        if not title or is_mechanical_okr_task(ticket, key_results):
            continue
        titles.add(title)
    return titles


def apply_current_updates(
    key_results: List[Dict[str, Any]],
    updates: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Copy LLM/heuristic current values onto matching measurable KRs."""
    from bigas.okr.model import append_kr_progress

    by_id = {str(kr.get("id") or ""): kr for kr in key_results}
    now = datetime.now(timezone.utc).isoformat()
    for raw in updates or []:
        if not isinstance(raw, dict):
            continue
        kr = by_id.get(str(raw.get("id") or "").strip())
        if not kr or not kr.get("measurable"):
            continue
        if "current" not in raw:
            continue
        try:
            current = float(raw["current"])
            kr["current"] = current
            ts = str(raw.get("updated_at") or "").strip() or now
            kr["updated_at"] = ts
            src = str(raw.get("source") or "").strip().lower()
            if src:
                kr["source"] = src
            if "ai_note" in raw:
                note = str(raw.get("ai_note") or "").strip()
                if note:
                    kr["ai_note"] = note
            append_kr_progress(
                kr,
                current,
                at=ts,
                source=src or str(kr.get("source") or ""),
            )
        except (TypeError, ValueError):
            continue
    return key_results


def heuristic_ga4_currents(
    key_results: Sequence[Dict[str, Any]],
    ga4_text: str,
) -> List[Dict[str, Any]]:
    """Best-effort currents from the GA4 evidence block. Never invents missing metrics."""
    text = ga4_text or ""
    if not text.strip() or text.strip().startswith("("):
        return []
    traffic = re.search(
        r"sessions\s+(\d+)\s*\(prev[^)]*\),\s*users\s+(\d+)\s*\(prev[^)]*\),\s*pageviews\s+(\d+)",
        text,
        flags=re.I,
    )
    sessions = int(traffic.group(1)) if traffic else None
    users = int(traffic.group(2)) if traffic else None
    pageviews = int(traffic.group(3)) if traffic else None
    page_rows = re.findall(
        r"pagePath=([^\s,]+).*?screenPageViews=(\d+)",
        text,
        flags=re.I,
    )
    event_rows = re.findall(
        r"eventName=([^\s,]+).*?keyEvents=(\d+)",
        text,
        flags=re.I,
    )

    updates: List[Dict[str, Any]] = []
    for kr in key_results:
        if str(kr.get("source") or "").lower() != "ga4":
            continue
        kr_id = str(kr.get("id") or "").strip()
        if not kr_id:
            continue
        blob = f"{kr.get('metric') or ''} {kr.get('title') or ''}".lower()
        current: Optional[float] = None
        if "weekly active" in blob and "founder" in blob:
            for name, count in event_rows:
                if name.lower() in ("weekly_active_founder", "weekly_active_founders"):
                    current = float(count)
                    break
        if current is None:
            for path, views in page_rows:
                path_l = path.lower().strip()
                if path_l and path_l not in {"/", "(not set)"} and path_l in blob:
                    current = float(views)
                    break
        if current is None:
            if "session" in blob and "pageview" not in blob and sessions is not None:
                current = float(sessions)
            elif "pageview" in blob and pageviews is not None:
                current = float(pageviews)
            elif re.search(r"\busers?\b", blob) and users is not None:
                current = float(users)
            else:
                for name, count in event_rows:
                    tokens = [p for p in re.split(r"[_\s]+", name.lower()) if len(p) > 3]
                    if tokens and all(token in blob for token in tokens):
                        current = float(count)
                        break
        if current is not None:
            updates.append({"id": kr_id, "current": current, "source": "ga4"})
    return updates


def _parse_revenue_block(revenue_block: Any) -> Dict[str, Any]:
    if isinstance(revenue_block, dict):
        return revenue_block
    if isinstance(revenue_block, str) and revenue_block.strip():
        try:
            import json

            parsed = json.loads(revenue_block)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {}
    return {}


def heuristic_revenue_currents(
    key_results: Sequence[Dict[str, Any]],
    revenue_block: Any,
) -> List[Dict[str, Any]]:
    """Best-effort currents from store, Stripe, and Accounted evidence."""
    block = _parse_revenue_block(revenue_block)
    if not block:
        return []
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    def _ok(name: str) -> Optional[Dict[str, Any]]:
        item = block.get(name)
        if not isinstance(item, dict) or item.get("status") != "ok":
            return None
        data = item.get("data")
        return data if isinstance(data, dict) else None

    store = _ok("store")
    stripe = _ok("stripe")
    accounted = _ok("accounted")

    updates: List[Dict[str, Any]] = []
    for kr in key_results:
        if not kr.get("measurable"):
            continue
        kr_id = str(kr.get("id") or "").strip()
        if not kr_id:
            continue
        source = str(kr.get("source") or "").lower()
        blob = f"{kr.get('metric') or ''} {kr.get('title') or ''} {kr.get('unit') or ''}".lower()
        current: Optional[float] = None
        applied_source = source

        def _from_store() -> Optional[float]:
            if not store:
                return None
            if "paying customer" in blob or "paying customers" in blob or (
                "customer" in blob and "paying" in blob
            ):
                return float(store.get("paying_customers") or 0)
            if "order" in blob and "customer" not in blob:
                return float(store.get("paid_orders") or 0)
            return None

        def _from_stripe() -> Optional[float]:
            if not stripe:
                return None
            if "mrr" in blob or "recurring" in blob:
                return float(stripe.get("mrr") or 0)
            if "customer" in blob or "paying" in blob:
                return float(stripe.get("customer_count") or 0)
            # Generic revenue and SEK targets are Accounted books, not Stripe.
            # An explicit stripe source may still read payment volume as revenue.
            if "payment" in blob or (source == "stripe" and "revenue" in blob):
                return float(stripe.get("mtd_payments") or 0)
            return None

        def _from_accounted() -> Optional[float]:
            if not accounted:
                return None
            if (
                "revenue" in blob
                or "omsätt" in blob
                or "omsatt" in blob
                or re.search(r"\bsek\b", blob)
            ):
                return float(accounted.get("mtd_revenue") or 0)
            return None

        if source == "store":
            current = _from_store()
            applied_source = "store"
        elif source == "stripe":
            current = _from_stripe()
            applied_source = "stripe"
        elif source == "accounted":
            current = _from_accounted()
            applied_source = "accounted"
        elif source in ("", "unknown", "revenue"):
            for name, fn in (
                ("store", _from_store),
                ("stripe", _from_stripe),
                ("accounted", _from_accounted),
            ):
                value = fn()
                if value is not None:
                    current = value
                    applied_source = name
                    break

        if current is not None:
            updates.append(
                {
                    "id": kr_id,
                    "current": current,
                    "source": applied_source,
                    "updated_at": now,
                }
            )
    return updates


def heuristic_okr_currents(
    key_results: Sequence[Dict[str, Any]],
    evidence: Dict[str, str],
) -> List[Dict[str, Any]]:
    """Merge GA4 and revenue heuristic updates.

    A GA4 current already chosen for a KR is kept. Revenue heuristics do not
    replace it.
    """
    ga4 = heuristic_ga4_currents(key_results, evidence.get("ga4") or "")
    revenue = heuristic_revenue_currents(key_results, evidence.get("revenue_json") or "")
    merged: Dict[str, Dict[str, Any]] = {item["id"]: item for item in ga4 if item.get("id")}
    for item in revenue:
        kr_id = str(item.get("id") or "")
        if not kr_id:
            continue
        existing = merged.get(kr_id)
        if existing and str(existing.get("source") or "").lower() == "ga4":
            continue
        merged[kr_id] = item
    return list(merged.values())


def format_next_step_line(*, objective_key: str, step: Dict[str, Any]) -> str:
    """Human-readable line for pulse, priming, and /objectives."""
    action = (step.get("action") or step.get("title") or "").strip()
    if not action:
        return ""
    prefix = f"{objective_key}: {action}"
    existing = (step.get("existing_key") or "").strip().upper()
    if existing:
        return f"{prefix} (human → {existing})"
    ticket_key = (step.get("ticket_key") or step.get("key") or "").strip().upper()
    if ticket_key:
        return f"{prefix} (→ {ticket_key})"
    return prefix


def normalize_okr_next_steps(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or item.get("title") or "").strip()
        if not action:
            continue
        step: Dict[str, Any] = {
            "kr_id": str(item.get("kr_id") or "").strip(),
            "action": action,
            "ai_doable": bool(item.get("ai_doable")),
        }
        existing = str(item.get("existing_key") or "").strip().upper()
        if existing and _ISSUE_KEY_RE.match(existing):
            step["existing_key"] = existing
        ticket_key = str(item.get("ticket_key") or item.get("key") or "").strip().upper()
        if ticket_key and _ISSUE_KEY_RE.match(ticket_key):
            step["ticket_key"] = ticket_key
        out.append(step)
    return out


def _plan_task_row(item: Dict[str, Any], *, title: str, description: str, kr_id: str) -> Dict[str, Any]:
    base = {
        "title": title,
        "description": description,
        "kr_id": kr_id,
        "ai_doable": bool(item.get("ai_doable")),
        "funnel_step": item.get("funnel_step"),
        "expected_effect": item.get("expected_effect"),
        "confidence": item.get("confidence"),
        "effort": item.get("effort"),
        "execution_mode": item.get("execution_mode"),
        "expected_effect_note": item.get("expected_effect_note"),
        "predicted_effect": item.get("predicted_effect"),
    }
    existing_key = str(item.get("existing_key") or "").strip().upper()
    if existing_key and _ISSUE_KEY_RE.match(existing_key):
        base["existing_key"] = existing_key
    return enrich_task_proposal_scoring(base)


def _normalize_plan_tasks(
    raw_tasks: Any,
    *,
    key_results: Sequence[Dict[str, Any]],
    existing_titles: set[str],
    evidence: Optional[Dict[str, str]] = None,
    max_total: Optional[int] = None,
) -> List[Dict[str, Any]]:
    kr_by_id = {str(kr.get("id") or ""): kr for kr in key_results}
    kr_titles = {
        str(kr.get("title") or "").strip().lower()
        for kr in key_results
        if str(kr.get("title") or "").strip()
    }
    seen = set(existing_titles)
    seen_existing_keys: set[str] = set()
    total_limit = MAX_TASKS_TOTAL if max_total is None else max(0, int(max_total))
    if not isinstance(raw_tasks, list) or total_limit <= 0:
        return []
    candidates: List[Dict[str, Any]] = []
    for item in raw_tasks:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("summary") or "").strip()
        description = str(item.get("description") or "").strip()
        kr_id = str(item.get("kr_id") or item.get("parent_kr_id") or "").strip()
        if not title or not description or kr_id not in kr_by_id:
            continue
        if _WIRE_TITLE_RE.match(title) or _INSTRUMENT_TITLE_RE.match(title):
            continue
        if title.lower() in kr_titles:
            continue
        existing_key = str(item.get("existing_key") or "").strip().upper()
        if existing_key and _ISSUE_KEY_RE.match(existing_key):
            gate_key = f"{kr_id}:{existing_key}"
            if gate_key in seen_existing_keys:
                continue
            kr = kr_by_id[kr_id]
            body = description or f"Human gate for KR: {kr.get('title') or kr_id}."
            seen_existing_keys.add(gate_key)
            candidates.append(
                _plan_task_row(
                    {**item, "ai_doable": False, "existing_key": existing_key},
                    title=title[:120] if title else f"Approve {existing_key}",
                    description=body,
                    kr_id=kr_id,
                )
            )
            continue
        if is_duplicate_work(title, seen, evidence=evidence):
            continue
        key = title.lower()
        kr = kr_by_id[kr_id]
        body = description
        if "**KR:**" not in body:
            body = (
                f"{body}\n\n"
                f"**Objective work toward KR:** {kr.get('title')}\n"
                f"**Metric:** {kr.get('metric')} ({kr.get('source')})"
            )
        candidates.append(_plan_task_row(item, title=title[:120], description=body, kr_id=kr_id))
        seen.add(key)
    ranked = sort_proposals_by_impact(candidates)
    out: List[Dict[str, Any]] = []
    per_kr: Dict[str, int] = {}
    for row in ranked:
        kr_id = str(row.get("kr_id") or "")
        if per_kr.get(kr_id, 0) >= MAX_TASKS_PER_KR:
            continue
        out.append(row)
        per_kr[kr_id] = per_kr.get(kr_id, 0) + 1
        if len(out) >= total_limit:
            break
    return out


def _learning_context_block(ticket: Dict[str, Any]) -> str:
    import logging

    try:
        from bigas.okr.impact_review import collect_learning_context
        from bigas.tickets.store import get_ticket_store

        store = get_ticket_store()
        board = store.get_board(ticket.get("board_id") or "") or {}
        user_id = str(board.get("user_id") or "").strip()
        if not user_id:
            return ""
        return collect_learning_context(ticket, user_id=user_id, store=store)
    except Exception:
        logging.getLogger(__name__).warning("OKR learning context unavailable", exc_info=True)
        return ""


def _build_user_prompt(
    ticket: Dict[str, Any],
    evidence: Dict[str, str],
    *,
    key_results: Sequence[Dict[str, Any]],
    existing_tasks: Sequence[Dict[str, Any]],
) -> str:
    linked = [
        {
            "key": t.get("key"),
            "title": t.get("title"),
            "status": t.get("status"),
            "parent_kr_id": t.get("parent_kr_id"),
        }
        for t in existing_tasks
        if not is_mechanical_okr_task(t, key_results)
    ]
    founder_label = founder_execution_label()
    return f"""Plan work toward these committed Key Results. Update currents from evidence.
Before proposing tasks, diagnose the funnel (traffic → store visit → signup → paying)
and name the bottleneck. Rank proposals by (expected_effect × confidence) ÷ effort.
execution_mode ({founder_label} vs ai_doable) is a label only, not a rank bias.
Do not clone KR titles into tasks. Do not create analytics-wiring tasks.
Do not recreate Done work or something already live in the evidence pack.

Objective: {ticket.get('title') or ''}

Committed KRs:
{json.dumps(list(key_results), ensure_ascii=False, indent=2)}

Linked work (open and Done — do not duplicate):
{json.dumps(linked, ensure_ascii=False, indent=2)}

Evidence pack:
{format_evidence_pack(evidence)}
"""


def run_okr_plan(
    ticket: Dict[str, Any],
    *,
    key_results: Optional[Sequence[Dict[str, Any]]] = None,
    existing_tasks: Optional[Sequence[Dict[str, Any]]] = None,
    evidence: Optional[Dict[str, str]] = None,
    llm: Any = None,
    model: Optional[str] = None,
) -> OkrPlanResult:
    krs = normalize_key_results(key_results if key_results is not None else ticket.get("key_results"))
    children = list(existing_tasks or [])
    existing_titles = linked_work_titles(children, krs)
    pack: Dict[str, str] = dict(evidence) if evidence is not None else {}
    heuristic_updates: List[Dict[str, Any]] = []

    from bigas.okr.wip import (
        build_at_cap_plan_result,
        max_open_cards_from_env,
        open_work_items,
    )

    wip_cap = max_open_cards_from_env()
    open_cards = open_work_items(children, krs)
    open_count = len(open_cards)
    if open_count >= wip_cap:
        if evidence is None:
            try:
                pack = gather_okr_evidence(ticket)
            except Exception:
                pack = {}
        heuristic_updates = heuristic_okr_currents(krs, pack)
        return build_at_cap_plan_result(
            ticket=ticket,
            open_cards=open_cards,
            cap=wip_cap,
            evidence=pack,
            current_updates=heuristic_updates,
        )
    proposal_limit = wip_cap - open_count

    try:
        if evidence is None:
            pack = gather_okr_evidence(ticket)
        heuristic_updates = heuristic_okr_currents(krs, pack)

        from bigas.llm.factory import get_llm_client
        from bigas.okr.loop import llm_supports_tools, run_goal_loop, snapshot_from_okr

        client = llm
        model_name = model or ""
        if client is None:
            client, model_name = get_llm_client(feature="okr_plan")

        if llm_supports_tools(client):
            try:
                looped = run_goal_loop(
                    client,
                    snapshot=snapshot_from_okr(
                        ticket,
                        phase="plan",
                        evidence=pack,
                        open_work=children,
                        key_results=krs,
                    ),
                    model=model_name,
                    thinking_budget=_thinking_budget() if str(model_name or "").lower().startswith("gemini") else None,
                )
            except Exception as exc:
                logger.warning("OKR plan goal loop failed, falling back to one-shot: %s", exc)
            else:
                if looped.wrote:
                    tasks = _normalize_plan_tasks(
                        looped.tasks,
                        key_results=krs,
                        existing_titles=existing_titles,
                        evidence=pack,
                        max_total=proposal_limit,
                    )
                    updates = heuristic_updates + list(looped.current_updates)
                    if tasks:
                        plan_md = ensure_plan_markdown_structure(
                            looped.notes_markdown or "",
                            tasks,
                        )
                        if not plan_md.strip():
                            plan_md = format_evidence_pack(pack)
                        return OkrPlanResult(
                            tasks=tasks,
                            plan_markdown=plan_md,
                            briefing=looped.briefing
                            or f"Proposed {len(tasks)} work items toward committed KRs. Review in Design approval.",
                            current_updates=updates,
                            model=model_name,
                            used_llm=looped.used_llm,
                            evidence=pack,
                        )
                    logger.warning(
                        "Goal loop returned no usable work items; falling back to one-shot"
                    )
                else:
                    logger.warning("Goal loop proposed no work; falling back to one-shot")

        learning_block = _learning_context_block(ticket)
        user_prompt = _build_user_prompt(
            ticket, pack, key_results=krs, existing_tasks=children
        )
        if learning_block:
            user_prompt = f"{user_prompt}\n\n{learning_block}"
        messages = [
            {"role": "system", "content": okr_plan_system()},
            {"role": "user", "content": user_prompt},
        ]
        call_kwargs: Dict[str, Any] = {
            "max_tokens": 8_192,
            "temperature": 0.2,
        }
        if str(model_name or "").lower().startswith("gemini"):
            budget = _thinking_budget()
            if budget is not None:
                call_kwargs["thinking_budget"] = budget
        raw = client.complete(messages=messages, **call_kwargs)
        parsed = _extract_json_object(raw)
        tasks = _normalize_plan_tasks(
            parsed.get("tasks_to_create"),
            key_results=krs,
            existing_titles=existing_titles,
            evidence=pack,
            max_total=proposal_limit,
        )
        llm_updates = parsed.get("key_result_updates")
        updates = heuristic_updates + (
            [u for u in llm_updates if isinstance(u, dict)] if isinstance(llm_updates, list) else []
        )
        plan_md = ensure_plan_markdown_structure(
            str(parsed.get("plan_markdown") or "").strip(),
            tasks,
            funnel_diagnosis=parsed.get("funnel_diagnosis"),
        )
        if not plan_md.strip():
            plan_md = format_evidence_pack(pack)
        briefing = str(parsed.get("briefing") or "").strip() or (
            f"Proposed {len(tasks)} work items toward committed KRs. Review in Design approval."
        )
        if not tasks:
            raise ValueError("LLM returned no usable work items")
        return OkrPlanResult(
            tasks=tasks,
            plan_markdown=plan_md,
            briefing=briefing,
            current_updates=updates,
            model=model_name,
            used_llm=True,
            evidence=pack,
        )
    except Exception as exc:
        logger.warning("OKR plan LLM failed: %s", exc, exc_info=True)
        if not heuristic_updates:
            heuristic_updates = heuristic_okr_currents(krs, pack)
        briefing_fallback = (
            f"Could not finish OKR planning for {(pack.get('brand') or 'this brand')}. "
            "No KR-clone or wiring tickets were created. Re-drag to Design and plan after sources work."
        )
        plan_fallback = (
            "### Plan failed\n\n"
            "The model did not return concrete work items. Live status was still read from evidence "
            "where possible. Do not treat Key Results as tasks.\n\n"
            + format_evidence_pack(pack)
        )
        return OkrPlanResult(
            tasks=[],
            plan_markdown=plan_fallback,
            briefing=briefing_fallback,
            current_updates=heuristic_updates,
            model=model or "",
            used_llm=False,
            evidence=pack,
        )
