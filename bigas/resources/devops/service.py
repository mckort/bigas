"""DevOps deployment services: risk assessment, workflow triggers, health checks."""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from bigas.providers.monitoring.service import _check_http_status
from bigas.resources.devops.config import RISKY_PATH_PATTERNS, DeployTarget, parse_repo, resolve_deploy_target
from bigas.resources.devops.github_actions import (
    DEFAULT_LOG_TAIL_LINES,
    DEFAULT_LOG_ZIP_MAX_BYTES,
    HOTFIX_BRANCH_PREFIX,
    GitHubActionsClient,
    GitHubActionsError,
    extract_job_logs_from_zip,
    excerpt_gha_logs,
    find_failed_jobs,
    format_commit_diff,
    truncate_log_text,
)

logger = logging.getLogger(__name__)

_RUN_POLL_INTERVAL_SEC = 1.0
_RUN_POLL_TIMEOUT_SEC = 30.0

_WEB_PATH_PREFIXES = ("web/", "frontend/", "client/", "apps/web/")
_BACKEND_PATH_PREFIXES = (
    "backend/",
    "api/",
    "server/",
    "db/",
    "apps/api/",
    "apps/backend/",
    "alembic/",
    "prisma/",
)


class DevOpsError(RuntimeError):
    pass


def _github_client(token: Optional[str] = None) -> GitHubActionsClient:
    key = (token or "").strip() or (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not key:
        raise DevOpsError("GITHUB_TOKEN is required for DevOps deployment tools")
    return GitHubActionsClient(key)


_OTHER_RISKY_TOKENS: tuple[str, ...] = (
    "secret",
    "credential",
    "production",
    "prod",
)

# Longer tokens first so "production" wins over a bare "prod" segment when both
# could apply; optional trailing "s" covers secrets/credentials folders.
_OTHER_RISKY_TOKEN_RE = [
    (token, re.compile(rf"(?<![a-z0-9]){re.escape(token)}s?(?![a-z0-9])"))
    for token in sorted(_OTHER_RISKY_TOKENS, key=len, reverse=True)
]

_FINDING_CATEGORY_LABELS: Dict[str, str] = {
    "database_migration": "database migration",
    "dependency_change": "dependency / lockfile",
    "infrastructure_config": "deploy / infrastructure config",
    "other_risky": "secrets-or-production path heuristic",
}

_RISK_RATIONALE_INSTRUCTIONS = (
    "You explain elevated deployment risk to a human who must say yes or no. "
    "Use the flagged files, match reasons, and any second-pass change review "
    "(what changed and why it is risky). Say what specifically raised the "
    "risk and what could go wrong in production if those changes are wrong. "
    "Do not change or contradict the stated risk level. No preamble, no "
    "bullet list, no \"as an AI\". Under 120 words. Speak directly."
)

_CHANGE_REVIEW_INSTRUCTIONS = (
    "You review candidate deploy-risk files. For each file, decide whether "
    "the actual diff is a real production risk (schema, secrets, credentials, "
    "deploy/infra config, lockfile/dependency that can break runtime) or a "
    "false positive (product code, UI, tests, docs, rename-only, comments). "
    "Reply with ONLY a JSON array. Each item: "
    '{"path":"...","risky":true|false,"change_summary":"one short sentence '
    'of what changed","why":"one short sentence why risky or not"}. '
    "Include every path you were given. No markdown fences."
)

_PATCH_REVIEW_MAX_CHARS = 6000
_PATCH_REVIEW_TOTAL_MAX_CHARS = 24000
# One JSON row is a path plus two short sentences. 900 covered a handful of
# files; more candidates need a larger completion or the array is cut off and
# the whole batch fails closed.
_CHANGE_REVIEW_MAX_TOKENS_FLOOR = 900
_CHANGE_REVIEW_TOKENS_PER_FILE = 180
_CHANGE_REVIEW_MAX_TOKENS_CAP = 8192
# Suffix is "\n…(truncated)". Budgets at or below this cannot hold a prefix
# plus that suffix; ``text[: max_chars - 20]`` would be a negative slice and
# would keep almost the entire patch.
_PATCH_SNIPPET_MIN_BUDGET = 20


def _path_for_token_match(path: str) -> str:
    """Normalize a path so camelCase and separators become token boundaries.

    ``ProductionMetrics.tsx`` → ``…/production/metrics.tsx`` so ``production``
    matches, while ``product/…`` still does not match the short token ``prod``.
    ``PRODMetrics.tsx`` → ``…/prod/metrics.tsx`` so an acronym prefix matches too.
    """
    raw = (path or "").replace("\\", "/")
    if not raw:
        return ""
    split = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1/\2", raw)
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1/\2", split)
    return split.lower()


def _other_risky_token(path: str) -> Optional[str]:
    """Return a secrets/prod path token when it appears as its own segment.

    ``product/...`` must not match ``prod``; ``secrets/`` and ``prod.env`` must.
    """
    haystack = _path_for_token_match(path)
    if not haystack:
        return None
    for token, pattern in _OTHER_RISKY_TOKEN_RE:
        if pattern.search(haystack):
            return token
    return None


def _change_review_max_tokens(candidate_count: int) -> int:
    """Output budget grows with the number of flagged files."""
    needed = max(1, candidate_count) * _CHANGE_REVIEW_TOKENS_PER_FILE
    return min(
        _CHANGE_REVIEW_MAX_TOKENS_CAP,
        max(_CHANGE_REVIEW_MAX_TOKENS_FLOOR, needed),
    )


def _truncate_patch(patch: str, *, max_chars: int = _PATCH_REVIEW_MAX_CHARS) -> str:
    text = (patch or "").strip()
    if len(text) <= max_chars:
        return text
    # A budget this small cannot hold a snippet. A negative slice would return
    # almost the whole patch and blow the prompt budget.
    if max_chars <= _PATCH_SNIPPET_MIN_BUDGET:
        return ""
    return text[: max_chars - _PATCH_SNIPPET_MIN_BUDGET].rstrip() + "\n…(truncated)"


def _parse_change_review_json(raw: str) -> List[Dict[str, Any]]:
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("[")
        end = text.rfind("]")
        if start < 0 or end <= start:
            return []
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return []
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def build_change_review_prompt(
    candidates: List[Dict[str, Any]],
) -> Tuple[str, FrozenSet[str]]:
    """User prompt, plus paths whose diffs were actually included.

    Paths missing from the set (empty patch, binary, or over the char budget)
    were not inspected. Callers must fail closed on those paths.
    """
    lines = [
        "Review these candidate risk files. Decide if each change is truly "
        "risky for a production deploy.",
        "",
    ]
    budget = _PATCH_REVIEW_TOTAL_MAX_CHARS
    inspected: set[str] = set()
    for item in candidates:
        path = (item.get("path") or "").strip()
        if not path:
            continue
        category = (item.get("category") or "").strip()
        label = _FINDING_CATEGORY_LABELS.get(category, category or "risky")
        reason = (item.get("reason") or "").strip()
        change = (item.get("change") or "modified").strip() or "modified"
        lines.append(f"### `{path}`")
        lines.append(f"Category: {label}")
        lines.append(f"Status: {change}")
        if reason:
            lines.append(f"Path flag: {reason}")
        patch = _truncate_patch(str(item.get("patch") or ""))
        use = ""
        if patch and len(patch) <= budget:
            use = patch
        elif patch and budget > _PATCH_SNIPPET_MIN_BUDGET:
            use = _truncate_patch(patch, max_chars=budget)
        if use:
            budget -= len(use)
            inspected.add(path)
            lines.append("Diff:")
            lines.append(use)
        else:
            lines.append("Diff: (not available — binary, too large, or omitted)")
        lines.append("")
    lines.append("Return the JSON array now.")
    return "\n".join(lines), frozenset(inspected)


def review_flagged_risk_changes(
    candidates: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Second pass: keep only changes that are actually deploy-risky.

    Each returned row includes ``risky``, ``reviewed``, ``change_summary``, and
    ``assessment`` (why). Fail closed (``risky=True``, ``reviewed=False``) when
    the LLM is unavailable or the diff was not included in the prompt. An
    inspected diff stays risky unless the model returns an explicit boolean
    ``false`` — a missing or null ``risky`` does not clear the file.
    """
    if not candidates:
        return []

    by_path = {
        (row.get("path") or "").strip(): row
        for row in candidates
        if (row.get("path") or "").strip()
    }
    prompt, inspected = build_change_review_prompt(candidates)
    try:
        from bigas.llm.factory import get_llm_client
        from bigas.llm.limits import cap_output_tokens

        llm, model = get_llm_client(feature="chat")
        max_tokens = cap_output_tokens(
            model, _change_review_max_tokens(len(by_path))
        )
        raw = (
            llm.complete(
                [
                    {"role": "system", "content": _CHANGE_REVIEW_INSTRUCTIONS},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=max_tokens,
                temperature=0.1,
            )
            or ""
        ).strip()
        parsed = _parse_change_review_json(raw)
    except Exception:
        logger.warning("Deploy risk change review failed", exc_info=True)
        parsed = []

    assessments: Dict[str, Dict[str, Any]] = {}
    for row in parsed:
        path = (row.get("path") or "").strip()
        if not path or path not in by_path:
            continue
        assessments[path] = row

    out: List[Dict[str, Any]] = []
    for item in candidates:
        path = (item.get("path") or "").strip()
        if not path:
            continue
        reviewed_row = dict(item)
        hit = assessments.get(path)
        # No model row, or the diff never made it into the prompt (binary,
        # omitted by GitHub, or past the char budget). Do not accept a clear.
        if hit is None or path not in inspected:
            reviewed_row["risky"] = True
            reviewed_row["reviewed"] = False
            reviewed_row["change_summary"] = (
                f"{(item.get('change') or 'modified').strip() or 'modified'} `{path}`"
            )
            if path not in inspected:
                fallback = "path flagged; diff was not available to review"
            else:
                fallback = "path flagged; change review unavailable"
            reviewed_row["assessment"] = (item.get("reason") or "").strip() or fallback
            out.append(reviewed_row)
            continue
        # Only an explicit boolean false clears the file. null / omitted stays risky.
        risky = hit.get("risky") is not False
        why = str(hit.get("why") or "").strip()
        summary = str(hit.get("change_summary") or "").strip()
        reviewed_row["risky"] = risky
        reviewed_row["reviewed"] = True
        reviewed_row["change_summary"] = summary or (
            f"{(item.get('change') or 'modified').strip() or 'modified'} `{path}`"
        )
        reviewed_row["assessment"] = why or (
            "reviewed as risky" if risky else "reviewed as not a deploy risk"
        )
        out.append(reviewed_row)
    return out


def _classify_file(path: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (category, pattern) for the first pattern that maps to a category.

    A path can match several entries in ``RISKY_PATH_PATTERNS``. An earlier
    match that does not map to a category must not hide a later one that does.
    """
    lower = (path or "").lower()
    for pattern in RISKY_PATH_PATTERNS:
        if pattern.lower() not in lower:
            continue
        if (
            "migration" in pattern
            or "alembic" in pattern
            or "prisma" in pattern
            or "db/migrate" in pattern
            or "schema" in pattern
        ):
            return "database_migration", pattern
        if "lock" in pattern or pattern in ("requirements.txt",):
            return "dependency_change", pattern
        if "deploy" in pattern or "docker-compose" in pattern or ".env" in pattern:
            return "infrastructure_config", pattern
    return None, None


def _finding_flag_reason(
    filename: str,
    category: str,
    pattern: Optional[str],
) -> str:
    if category == "other_risky":
        token = _other_risky_token(filename)
        if token:
            return f"path segment matches '{token}'"
        return "heuristic path match"
    if pattern:
        return f"path matches '{pattern}'"
    return f"classified as {category}"


def build_risk_rationale_prompt(risk: Dict[str, Any]) -> str:
    """User prompt for an LLM rationale of medium/high deploy risk."""
    level = (risk.get("risk_level") or "unknown").strip() or "unknown"
    lines = [
        f"Risk level: {level}",
        f"Repo: {(risk.get('repo') or 'unknown').strip() or 'unknown'}",
        f"Head: {(risk.get('head_ref') or 'unknown').strip() or 'unknown'}",
    ]
    base_ref = (risk.get("base_ref") or "").strip()
    if base_ref:
        lines.append(f"Compared from: {base_ref}")
    if risk.get("compare_failed"):
        lines.append(
            "Git compare against production failed; the full change set is unknown."
        )
    if risk.get("no_prod_version"):
        lines.append("No production deploy version is recorded yet.")
    details = risk.get("finding_details") or []
    if isinstance(details, list) and details:
        lines.append("Flagged files:")
        for item in details[:40]:
            if not isinstance(item, dict):
                continue
            path = (item.get("path") or "").strip()
            if not path:
                continue
            category = (item.get("category") or "").strip()
            label = _FINDING_CATEGORY_LABELS.get(category, category or "risky")
            reason = (item.get("reason") or "").strip()
            change = (item.get("change") or "").strip()
            change_summary = (item.get("change_summary") or "").strip()
            assessment = (item.get("assessment") or "").strip()
            bit = f"- `{path}` ({label}"
            if change:
                bit += f", {change}"
            if reason:
                bit += f"; {reason}"
            bit += ")"
            lines.append(bit)
            if change_summary:
                lines.append(f"  Change: {change_summary}")
            if assessment:
                lines.append(f"  Why risky: {assessment}")
    else:
        findings = risk.get("findings") or {}
        if isinstance(findings, dict):
            any_files = False
            for key, label in _FINDING_CATEGORY_LABELS.items():
                paths = [
                    str(p).strip()
                    for p in (findings.get(key) or [])
                    if str(p).strip()
                ]
                if not paths:
                    continue
                any_files = True
                lines.append(f"{label}: {', '.join(f'`{p}`' for p in paths[:12])}")
            if not any_files:
                lines.append("No specific risky files were listed.")
    warnings = [
        str(w).strip() for w in (risk.get("warnings") or []) if str(w).strip()
    ]
    if warnings:
        lines.append("Warnings: " + "; ".join(warnings[:12]))
    summary = (risk.get("summary") or "").strip()
    if summary:
        lines.append(f"Summary: {summary}")
    lines.append("Explain why this deploy risk is elevated.")
    return "\n".join(lines)


def explain_deployment_risk(risk: Dict[str, Any]) -> Optional[str]:
    """Best-effort LLM explanation of medium/high deploy risk. None on skip/fail."""
    level = (risk.get("risk_level") or "").strip().lower()
    if level not in ("high", "medium"):
        return None
    try:
        from bigas.llm.factory import get_llm_client

        llm, _model = get_llm_client(feature="chat")
        text = (
            llm.complete(
                [
                    {"role": "system", "content": _RISK_RATIONALE_INSTRUCTIONS},
                    {"role": "user", "content": build_risk_rationale_prompt(risk)},
                ],
                max_tokens=220,
                temperature=0.2,
            )
            or ""
        ).strip()
        return text or None
    except Exception:
        logger.warning("Deploy risk rationale failed", exc_info=True)
        return None


def path_deploy_components(path: str) -> FrozenSet[str]:
    """Which deploy surfaces a changed path belongs to."""
    lower = (path or "").strip().replace("\\", "/").lower()
    if not lower:
        return frozenset()
    if lower.startswith(_WEB_PATH_PREFIXES):
        return frozenset({"web"})
    if lower.startswith(_BACKEND_PATH_PREFIXES):
        return frozenset({"backend"})
    return frozenset({"backend", "web", "app"})


def workflow_deploy_kind(workflow: str) -> str:
    name = (workflow or "").strip().lower()
    if "backend" in name:
        return "backend"
    if "web" in name or "frontend" in name:
        return "web"
    return "app"


def stamp_unchanged_prod_markers(
    client: GitHubActionsClient,
    owner: str,
    repo: str,
    ref: str,
    skipped: List[Dict[str, str]],
    workflows_to_run: Optional[List[str]] = None,
) -> List[Dict[str, str]]:
    """Record a deploy-* prerelease for surfaces whose build was skipped.

    Prepare compares every lagging deploy-* tag to main. A skipped web or
    backend workflow used to leave the old tag in place, so the next prepare
    treated already released commits as extra. The marker is the commit being
    deployed, and only when that surface is not already tagged there.
    """
    stamped: List[Dict[str, str]] = []
    if not skipped:
        return stamped
    try:
        deploy_sha = client.get_commit_sha(owner, repo, ref)
    except Exception:
        logger.exception("Could not resolve %s@%s for a prod marker", repo, ref)
        return stamped

    active_kinds = {workflow_deploy_kind(w) for w in (workflows_to_run or [])}
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for item in skipped:
        reason = (item.get("reason") or "").strip().lower()
        if not reason.startswith("no "):
            continue
        kind = workflow_deploy_kind(item.get("workflow") or "")
        if (
            kind not in ("backend", "web", "app")
            or kind in seen
            or kind in active_kinds
        ):
            continue
        seen.add(kind)
        prefix = f"deploy-{kind}-"
        try:
            current = client.latest_release_with_prefix(owner, repo, prefix)
        except Exception:
            logger.exception("Could not read current %s prod marker", kind)
            continue
        current_tag = ((current or {}).get("tag_name") or "").strip()
        if current_tag:
            try:
                current_sha = client.get_commit_sha(owner, repo, current_tag)
            except Exception:
                logger.exception("Could not resolve prod tag %s", current_tag)
                current_sha = ""
            if current_sha and current_sha == deploy_sha:
                continue
        short = deploy_sha[:7]
        ts = now.strftime("%Y%m%d-%H%M%S")
        tag_name = f"{prefix}{ts}-{short}"
        title = f"Deploy {kind} {ts} ({short})"
        body = (
            f"Production {kind} marker for {deploy_sha}. "
            f"No {kind} file changes versus the previous prod tag; "
            "recorded so the next prepare compares from this commit."
        )
        try:
            created = client.create_prerelease(
                owner,
                repo,
                tag_name=tag_name,
                target_sha=deploy_sha,
                name=title,
                body=body,
            )
        except Exception:
            logger.exception("Could not record %s prod marker %s", kind, tag_name)
            continue
        stamped.append(
            {
                "component": kind,
                "tag_name": (created.get("tag_name") or tag_name).strip(),
                "sha": deploy_sha,
                "html_url": (created.get("html_url") or "").strip(),
            }
        )
    return stamped


def _prod_marker_line(stamped: List[Dict[str, str]]) -> str:
    if not stamped:
        return ""
    bits = []
    for item in stamped:
        label = f"{item['component']} {item['tag_name']}"
        url = (item.get("html_url") or "").strip()
        bits.append(f"{label} ({url})" if url else label)
    if len(stamped) > 1:
        return "Recorded prod markers: " + "; ".join(bits) + "."
    return "Recorded prod marker " + "; ".join(bits) + "."


def stamp_cross_repo_deploy_marker(
    client: GitHubActionsClient,
    owner: str,
    repo: str,
    ref: str,
) -> Optional[Dict[str, str]]:
    """Record deploy-app-* on the product repo after a successful cross-repo deploy.

    Cockpit freshness for VM sites compares main to this marker (then semver).
    Without it, Next deploy has no baseline and cannot clear after ship.
    """
    try:
        deploy_sha = client.get_commit_sha(owner, repo, ref)
    except Exception:
        logger.exception("Could not resolve %s@%s for a cross-repo deploy marker", repo, ref)
        return None
    if not deploy_sha:
        return None
    prefix = "deploy-app-"
    try:
        current = client.latest_release_with_prefix(owner, repo, prefix)
    except Exception:
        logger.exception("Could not read current deploy-app marker for %s/%s", owner, repo)
        current = None
    current_tag = ((current or {}).get("tag_name") or "").strip() if isinstance(current, dict) else ""
    if current_tag:
        try:
            current_sha = client.get_commit_sha(owner, repo, current_tag)
        except Exception:
            logger.exception("Could not resolve prod tag %s", current_tag)
            current_sha = ""
        if current_sha and current_sha == deploy_sha:
            return None
    short = deploy_sha[:7]
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    tag_name = f"{prefix}{ts}-{short}"
    title = f"Deploy app {ts} ({short})"
    body = (
        f"Production app marker for {deploy_sha} after a cross-repo deploy. "
        "Recorded so the ship card compares from this commit."
    )
    try:
        created = client.create_prerelease(
            owner,
            repo,
            tag_name=tag_name,
            target_sha=deploy_sha,
            name=title,
            body=body,
        )
    except Exception:
        logger.exception("Could not record cross-repo deploy marker %s", tag_name)
        return None
    created_dict = created if isinstance(created, dict) else {}
    return {
        "component": "app",
        "tag_name": (created_dict.get("tag_name") or tag_name).strip(),
        "sha": deploy_sha,
        "html_url": (created_dict.get("html_url") or "").strip(),
    }


def filter_unchanged_workflows(
    workflows: List[str],
    risk: Optional[Dict[str, Any]],
) -> Tuple[List[str], List[Dict[str, str]]]:
    """Drop backend/web/app workflows when that surface has no prod diff."""
    names = [w.strip() for w in (workflows or []) if w and w.strip()]
    if not risk or risk.get("no_prod_version"):
        return names, []
    # Failed compares leave total_files_changed=0 — do not treat that as "unchanged".
    if risk.get("compare_failed"):
        return names, []
    has_components = "component_changes" in risk
    has_total = "total_files_changed" in risk
    if not has_components and not has_total:
        return names, []

    components = risk.get("component_changes") or {}
    total = int(risk.get("total_files_changed") or 0)
    # Pending deploys created before component_changes existed only have total_files_changed.
    if not has_components and has_total and total > 0:
        return names, []
    to_run: List[str] = []
    skipped: List[Dict[str, str]] = []
    for workflow in names:
        kind = workflow_deploy_kind(workflow)
        if kind in ("backend", "web"):
            files = components.get(kind) or []
            if not files:
                skipped.append(
                    {"workflow": workflow, "reason": f"no {kind} changes vs prod"}
                )
                continue
        elif total == 0:
            skipped.append({"workflow": workflow, "reason": "no files changed vs prod"})
            continue
        to_run.append(workflow)
    return to_run, skipped


def _record_component_file(
    component_changes: Dict[str, Dict[str, Dict[str, Any]]],
    label: str,
    filename: str,
    item: Dict[str, Any],
) -> None:
    comps = path_deploy_components(filename)
    if label == "backend":
        if "backend" in comps:
            component_changes["backend"][filename] = item
        return
    if label == "web":
        if "web" in comps:
            component_changes["web"][filename] = item
        return
    component_changes["app"][filename] = item
    for component in comps:
        if component in component_changes:
            component_changes[component][filename] = item


def _wait_for_new_workflow_run(
    client: GitHubActionsClient,
    owner: str,
    name: str,
    workflow_id: str,
    branch: str,
    previous_run_id: Optional[int],
) -> Optional[Dict[str, Any]]:
    """Poll until a workflow run newer than previous_run_id appears, or timeout."""
    deadline = time.monotonic() + _RUN_POLL_TIMEOUT_SEC
    while time.monotonic() < deadline:
        time.sleep(_RUN_POLL_INTERVAL_SEC)
        try:
            runs = client.list_workflow_runs(owner, name, workflow_id, branch=branch, limit=1)
        except GitHubActionsError as e:
            logger.warning(
                "Could not list workflow runs for %s after trigger: %s",
                workflow_id,
                e,
            )
            return None
        run = runs[0] if runs else {}
        run_id = run.get("id")
        if run_id and run_id != previous_run_id:
            return run
    logger.warning(
        "Timed out waiting for new workflow run for %s (previous run_id=%s)",
        workflow_id,
        previous_run_id,
    )
    return None


def dispatch_workflow(
    *,
    repo: str,
    workflow: str,
    ref: str,
    inputs: Optional[Dict[str, str]] = None,
    github_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Dispatch one workflow and return the new run, if GitHub has registered it."""
    owner, name = parse_repo(repo)
    client = _github_client(github_token)
    branch = (ref or "").strip() or client.get_default_branch(owner, name)
    workflow_id = (workflow or "").strip()
    if not workflow_id:
        raise DevOpsError("workflow is required")
    previous_run_id: Optional[int] = None
    try:
        prior = client.list_workflow_runs(owner, name, workflow_id, branch=branch, limit=1)
        if prior:
            previous_run_id = prior[0].get("id")
    except GitHubActionsError as exc:
        logger.warning("Could not list prior runs for %s: %s", workflow_id, exc)
    client.trigger_workflow(owner, name, workflow_id, branch, inputs=inputs or None)
    run = _wait_for_new_workflow_run(
        client, owner, name, workflow_id, branch, previous_run_id
    )
    return {
        "repo": repo,
        "workflow": workflow_id,
        "ref": branch,
        "run_id": run.get("id") if run else None,
        "html_url": run.get("html_url") if run else None,
        "status": run.get("status") if run else None,
    }


def _collect_compare_files(compare: Dict[str, Any]) -> List[Dict[str, Any]]:
    files = compare.get("files") or []
    return files if isinstance(files, list) else []


def _collect_compare_commits(compare: Dict[str, Any]) -> List[Dict[str, Any]]:
    commits = compare.get("commits") or []
    return commits if isinstance(commits, list) else []


def _prod_compare_bases(
    client: GitHubActionsClient,
    owner: str,
    name: str,
    *,
    head: str,
    explicit_base: Optional[str] = None,
) -> List[tuple]:
    """Same prod tags check_deployment_risk uses: deploy-* then latest release."""
    explicit = (explicit_base or "").strip()
    if explicit:
        return [("explicit", explicit)]

    backend_rel = client.latest_release_with_prefix(owner, name, "deploy-backend-")
    web_rel = client.latest_release_with_prefix(owner, name, "deploy-web-")
    app_rel = client.latest_release_with_prefix(owner, name, "deploy-app-")
    bases: List[tuple] = []
    for label, rel in (
        ("backend", backend_rel),
        ("web", web_rel),
        ("app", app_rel),
    ):
        tag = (rel or {}).get("tag_name") if rel else None
        if tag:
            bases.append((label, str(tag)))
    if not bases:
        fallback = client.get_latest_release_tag(owner, name)
        if fallback and fallback != head:
            bases.append(("release", fallback))
    return bases


def _normalize_compare_commit(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    sha = (item.get("sha") or "").strip()
    if not sha:
        return None
    message = ((item.get("commit") or {}).get("message") or "").strip()
    return {
        "sha": sha,
        "message": message,
        "html_url": (item.get("html_url") or "").strip(),
        "subject": message.split("\n", 1)[0].strip() if message else "",
    }


def list_shipping_commits(
    *,
    repo: Optional[str] = None,
    project_key: Optional[str] = None,
    head_ref: Optional[str] = None,
    github_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Commits that will ship: prod deploy tags (or latest release) → head.

    Head defaults to the project feature branch (``staging`` for ACME) so squash
    merges onto ``main`` do not hide ticket keys in the original commits.
    """
    target = resolve_deploy_target(project_key=project_key, repo=repo)
    if not target and repo:
        owner, name = parse_repo(repo)
        target = DeployTarget(
            project_key=project_key or "",
            repo=f"{owner}/{name}",
            workflows=[],
            site_urls=[],
        )
    if not target:
        raise DevOpsError(
            "Could not resolve deployment target. Provide repo (owner/repo) or project_key."
        )

    owner, name = parse_repo(target.repo)
    client = _github_client(github_token)
    default_branch = client.get_default_branch(owner, name)
    head = (head_ref or "").strip()
    if not head and project_key:
        from bigas.resources.product.jira_automation.config import JiraAutomationConfig

        cfg = JiraAutomationConfig.from_env()
        default_version = ""
        try:
            from bigas.tickets.releases import default_fix_version

            default_version = default_fix_version(project_key) or ""
        except Exception:
            default_version = ""
        head = (
            cfg.automerge_branch_for_project(
                project_key, target.repo, fix_version=default_version
            )
            or ""
        ).strip()
    if not head:
        head = default_branch

    bases = _prod_compare_bases(client, owner, name, head=head)
    if not bases:
        bases = [("production", default_branch)] if default_branch != head else []

    by_sha: Dict[str, Dict[str, Any]] = {}
    compared: List[str] = []
    compare_errors: List[str] = []
    truncated = False
    ahead_by = 0
    for _label, tag in bases:
        if tag == head:
            continue
        try:
            compare = client.compare_refs(owner, name, tag, head)
        except GitHubActionsError as exc:
            compare_errors.append(f"{tag} → {head}: {exc}")
            continue
        compared.append(f"{tag} → {head}")
        ahead_by = max(ahead_by, int(compare.get("ahead_by") or 0))
        rows = _collect_compare_commits(compare)
        if ahead_by > len(rows):
            truncated = True
        for raw in rows:
            normalized = _normalize_compare_commit(raw)
            if normalized:
                by_sha[normalized["sha"]] = normalized

    return {
        "status": "ok" if not compare_errors or by_sha else "error",
        "repo": target.repo,
        "project_key": target.project_key or None,
        "head_ref": head,
        "compared": compared,
        "commits": list(by_sha.values()),
        "ahead_by": ahead_by,
        "truncated": truncated,
        "errors": compare_errors,
    }


def check_deployment_risk(
    *,
    repo: Optional[str] = None,
    project_key: Optional[str] = None,
    base_ref: Optional[str] = None,
    head_ref: Optional[str] = None,
    github_token: Optional[str] = None,
) -> Dict[str, Any]:
    target = resolve_deploy_target(project_key=project_key, repo=repo)
    if not target and repo:
        owner, name = parse_repo(repo)
        target = DeployTarget(
            project_key=project_key or "",
            repo=f"{owner}/{name}",
            workflows=[],
            site_urls=[],
        )
    if not target:
        raise DevOpsError(
            "Could not resolve deployment target. Provide repo (owner/repo) or project_key, "
            "and configure BIGAS_DEPLOY_WORKFLOW_MAP."
        )

    owner, name = parse_repo(target.repo)
    client = _github_client(github_token)
    default_branch = client.get_default_branch(owner, name)
    head = (head_ref or default_branch).strip()
    explicit_base = (base_ref or "").strip()

    backend_rel = client.latest_release_with_prefix(owner, name, "deploy-backend-")
    web_rel = client.latest_release_with_prefix(owner, name, "deploy-web-")
    app_rel = client.latest_release_with_prefix(owner, name, "deploy-app-")
    prod_backend_tag = (backend_rel or {}).get("tag_name") if backend_rel else None
    prod_web_tag = (web_rel or {}).get("tag_name") if web_rel else None
    prod_app_tag = (app_rel or {}).get("tag_name") if app_rel else None

    bases: List[tuple[str, str]] = []
    if explicit_base:
        bases.append(("explicit", explicit_base))
    else:
        if prod_backend_tag:
            bases.append(("backend", str(prod_backend_tag)))
        if prod_web_tag:
            bases.append(("web", str(prod_web_tag)))
        if prod_app_tag:
            bases.append(("app", str(prod_app_tag)))
        if not bases:
            fallback = client.get_latest_release_tag(owner, name)
            if fallback and fallback != head:
                bases.append(("release", fallback))

    files_by_name: Dict[str, Dict[str, Any]] = {}
    component_changes: Dict[str, Dict[str, Dict[str, Any]]] = {
        "backend": {},
        "web": {},
        "app": {},
    }
    compared: List[str] = []
    compare_errors: List[str] = []
    for label, tag in bases:
        if tag == head:
            continue
        try:
            compare = client.compare_refs(owner, name, tag, head)
        except GitHubActionsError as e:
            compare_errors.append(f"{tag} → {head}: {e}")
            continue
        compared.append(f"{tag} → {head}")
        for item in _collect_compare_files(compare):
            if not isinstance(item, dict):
                continue
            filename = (item.get("filename") or "").strip()
            if filename:
                files_by_name[filename] = item
                _record_component_file(component_changes, label, filename, item)

    files = list(files_by_name.values())
    # One successful component compare must not hide a sibling that failed
    # (missing tag, rate limit, network). An unknown diff is not "no changes".
    compare_failed = bool(compare_errors)
    if compared:
        base_display = " + ".join(compared)
    elif bases and all(tag == head for _label, tag in bases):
        base_display = f"{head} → {head}"
    elif compare_failed:
        base_display = f"(compare failed) → {head}"
    else:
        base_display = f"(no production version) → {head}"

    candidates: List[Dict[str, Any]] = []
    seen_finding_paths: set[str] = set()
    for item in files:
        if not isinstance(item, dict):
            continue
        filename = (item.get("filename") or "").strip()
        if not filename:
            continue
        category, pattern = _classify_file(filename)
        if not category and _other_risky_token(filename):
            category = "other_risky"
        if not category:
            continue
        if filename in seen_finding_paths:
            continue
        seen_finding_paths.add(filename)
        candidates.append(
            {
                "path": filename,
                "category": category,
                "reason": _finding_flag_reason(filename, category, pattern),
                "change": (item.get("status") or "modified").strip() or "modified",
                "patch": (item.get("patch") or "").strip(),
            }
        )

    reviewed = review_flagged_risk_changes(candidates) if candidates else []
    dismissed = [row for row in reviewed if not row.get("risky")]
    finding_details = [row for row in reviewed if row.get("risky")]
    # Patches are only for the second-pass review; drop them from the API payload.
    for row in finding_details:
        row.pop("patch", None)

    findings: Dict[str, List[str]] = {
        "database_migration": [],
        "dependency_change": [],
        "infrastructure_config": [],
        "other_risky": [],
    }
    for row in finding_details:
        category = (row.get("category") or "").strip()
        path = (row.get("path") or "").strip()
        if not category or not path:
            continue
        if category not in findings:
            findings[category] = []
        if path not in findings[category]:
            findings[category].append(path)

    migration_count = len(findings["database_migration"])
    warnings: List[str] = []
    if migration_count:
        warnings.append(f"{migration_count} database migration file(s) changed")
    if findings["dependency_change"]:
        warnings.append(f"{len(findings['dependency_change'])} dependency/lockfile change(s)")
    if findings["infrastructure_config"]:
        warnings.append(f"{len(findings['infrastructure_config'])} deploy/infrastructure config change(s)")
    if findings["other_risky"]:
        warnings.append(f"{len(findings['other_risky'])} other potentially risky file(s)")
    if dismissed:
        warnings.append(
            f"{len(dismissed)} path-flagged file(s) cleared after change review"
        )

    if compare_errors:
        warnings.extend(compare_errors)
    if compare_failed:
        warnings.append(
            "Git compare failed; change set vs prod is unknown — not skipping deploy workflows."
        )

    risk_level = "low"
    if migration_count or findings["infrastructure_config"]:
        risk_level = "high"
    elif findings["dependency_change"] or findings["other_risky"]:
        risk_level = "medium"
    elif compare_failed:
        risk_level = "medium"

    no_prod_version = not bases
    version_bits = []
    if prod_backend_tag:
        version_bits.append(f"prod backend {prod_backend_tag}")
    if prod_web_tag:
        version_bits.append(f"prod web {prod_web_tag}")
    if prod_app_tag:
        version_bits.append(f"prod app {prod_app_tag}")

    summary_parts: List[str] = []
    if version_bits:
        summary_parts.append("Currently deployed: " + "; ".join(version_bits) + ".")
    if no_prod_version:
        summary_parts.append(
            f"No production deploy version recorded yet for {target.repo}. "
            f"Cannot compare live prod against {head}."
        )
        summary_parts.append("This would be the first versioned deploy.")
    elif compare_failed:
        summary_parts.append(f"Compared {base_display} on {target.repo}.")
        summary_parts.append(
            "Could not diff against production; deploy workflows will still run."
        )
    else:
        summary_parts.append(f"Compared {base_display} on {target.repo}.")
        summary_parts.append(f"{len(files)} file(s) changed.")
    component_file_lists = {
        key: sorted(values.keys()) for key, values in component_changes.items()
    }
    workflows_to_run, skipped_workflows = filter_unchanged_workflows(
        target.workflows,
        {
            "no_prod_version": no_prod_version,
            "compare_failed": compare_failed,
            "component_changes": component_file_lists,
            "total_files_changed": len(files),
        },
    )
    if skipped_workflows:
        summary_parts.append(
            "Skipping "
            + "; ".join(
                f"{item['workflow']} ({item['reason']})" for item in skipped_workflows
            )
            + "."
        )
    if warnings:
        summary_parts.append("Warnings: " + "; ".join(warnings) + ".")
    elif not no_prod_version:
        summary_parts.append("No migration or critical config changes detected.")
    if risk_level != "low":
        summary_parts.append("Confirm with the user before deploying.")
    elif dismissed and not compare_failed:
        summary_parts.append(
            "Path heuristics matched files that change review cleared as non-risky."
        )

    base_ref_out = (
        explicit_base
        or prod_backend_tag
        or prod_web_tag
        or prod_app_tag
        or (bases[0][1] if bases else None)
    )

    dismissed_details: List[Dict[str, Any]] = []
    for row in dismissed:
        cleaned = dict(row)
        cleaned.pop("patch", None)
        dismissed_details.append(cleaned)

    result: Dict[str, Any] = {
        "status": "ok",
        "summary": " ".join(summary_parts),
        "repo": target.repo,
        "project_key": target.project_key or None,
        "base_ref": base_ref_out,
        "head_ref": head,
        "prod_backend_tag": prod_backend_tag,
        "prod_web_tag": prod_web_tag,
        "prod_app_tag": prod_app_tag,
        "total_files_changed": len(files),
        "component_changes": component_file_lists,
        "workflows_to_run": workflows_to_run,
        "skipped_workflows": skipped_workflows,
        "risk_level": risk_level,
        "warnings": warnings,
        "findings": findings,
        "finding_details": finding_details,
        "dismissed_findings": dismissed_details,
        "no_prod_version": no_prod_version,
        "compare_failed": compare_failed,
        "workflows_configured": target.workflows,
        "site_urls": target.site_urls,
        "deploy_repo": target.dispatch_repo,
    }
    rationale = explain_deployment_risk(result)
    if rationale:
        result["risk_rationale"] = rationale
    return result


def trigger_deployment(
    *,
    repo: Optional[str] = None,
    project_key: Optional[str] = None,
    workflows: Optional[List[str]] = None,
    ref: Optional[str] = None,
    github_token: Optional[str] = None,
    risk: Optional[Dict[str, Any]] = None,
    skip_unchanged: bool = True,
) -> Dict[str, Any]:
    target = resolve_deploy_target(project_key=project_key, repo=repo)
    if not target:
        raise DevOpsError(
            "Could not resolve deployment target. Set BIGAS_JIRA_PROJECT_REPO_MAP and "
            "BIGAS_DEPLOY_WORKFLOW_MAP (e.g. ACME:deploy-backend.yml,deploy-web.yml)."
        )

    product_owner, product_name = parse_repo(target.repo)
    dispatch_owner, dispatch_name = parse_repo(target.dispatch_repo)
    client = _github_client(github_token)
    product_ref = (ref or client.get_default_branch(product_owner, product_name)).strip()
    cross_repo = target.dispatch_repo.lower() != target.repo.lower()
    if cross_repo:
        dispatch_branch = client.get_default_branch(dispatch_owner, dispatch_name).strip()
    else:
        dispatch_branch = product_ref
    workflow_names = [w.strip() for w in (workflows or target.workflows) if w and w.strip()]
    if not workflow_names:
        raise DevOpsError("No deployment workflows configured for this target.")

    skipped_workflows: List[Dict[str, str]] = []
    if skip_unchanged:
        risk_info = risk
        if risk_info is None:
            try:
                risk_info = check_deployment_risk(
                    repo=target.repo,
                    project_key=target.project_key or project_key,
                    head_ref=product_ref,
                    github_token=github_token,
                )
            except Exception:
                logger.exception("Pre-check before trigger failed; deploying configured workflows")
                risk_info = None
        workflow_names, skipped_workflows = filter_unchanged_workflows(
            workflow_names, risk_info
        )

    inputs = dict(target.workflow_inputs or {})
    if cross_repo:
        inputs["ref"] = product_ref
    triggered: List[Dict[str, Any]] = []
    errors: List[str] = []
    if not workflow_names and skipped_workflows:
        prod_markers = stamp_unchanged_prod_markers(
            client,
            product_owner,
            product_name,
            product_ref,
            skipped_workflows,
            workflows_to_run=[],
        )
        marker_line = _prod_marker_line(prod_markers)
        skip_text = "; ".join(
            f"{item['workflow']} ({item['reason']})" for item in skipped_workflows
        )
        summary = (
            f"Nothing to deploy on {target.dispatch_repo} @ {dispatch_branch}. "
            f"Skipped {skip_text}."
        )
        if marker_line:
            summary = f"{summary} {marker_line}"
        return {
            "status": "ok",
            "summary": summary,
            "repo": target.repo,
            "deploy_repo": target.dispatch_repo,
            "project_key": target.project_key,
            "ref": product_ref,
            "dispatch_ref": dispatch_branch,
            "triggered": [],
            "skipped_workflows": skipped_workflows,
            "prod_markers": prod_markers,
            "errors": [],
            "site_urls": target.site_urls,
            "workflow_inputs": inputs or None,
        }
    for wf in workflow_names:
        previous_run_id: Optional[int] = None
        try:
            prior_runs = client.list_workflow_runs(
                dispatch_owner, dispatch_name, wf, branch=dispatch_branch, limit=1
            )
            if prior_runs:
                previous_run_id = prior_runs[0].get("id")
        except GitHubActionsError as e:
            logger.warning("Could not fetch prior workflow run for %s: %s", wf, e)

        try:
            client.trigger_workflow(
                dispatch_owner,
                dispatch_name,
                wf,
                dispatch_branch,
                inputs=inputs or None,
            )
        except GitHubActionsError as e:
            errors.append(f"{wf}: {e}")
            continue

        run = _wait_for_new_workflow_run(
            client, dispatch_owner, dispatch_name, wf, dispatch_branch, previous_run_id
        )
        triggered.append(
            {
                "workflow": wf,
                "ref": dispatch_branch,
                "run_id": run.get("id") if run else None,
                "status": run.get("status") if run else None,
                "conclusion": run.get("conclusion") if run else None,
                "html_url": run.get("html_url") if run else None,
            }
        )

    if not triggered and errors:
        raise DevOpsError("; ".join(errors))

    prod_markers: List[Dict[str, str]] = []
    marker_line = ""
    if not errors:
        prod_markers = stamp_unchanged_prod_markers(
            client,
            product_owner,
            product_name,
            product_ref,
            skipped_workflows,
            workflows_to_run=workflow_names,
        )
        marker_line = _prod_marker_line(prod_markers)

    lines = [
        f"Triggered {len(triggered)} workflow(s) on {target.dispatch_repo} @ {dispatch_branch}.",
    ]
    if cross_repo:
        site = (inputs or {}).get("site")
        extra = f"site={site}, ref={product_ref}" if site else f"ref={product_ref}"
        lines.append(f"Product repo {target.repo} ({extra}).")
    for item in triggered:
        url = item.get("html_url") or "(pending — check Actions tab)"
        lines.append(f"- {item['workflow']}: run #{item.get('run_id') or '?'} — {url}")
    if skipped_workflows:
        lines.append(
            "Skipped "
            + "; ".join(
                f"{item['workflow']} ({item['reason']})" for item in skipped_workflows
            )
            + "."
        )
    if marker_line:
        lines.append(marker_line)
    if errors:
        lines.append("Errors: " + "; ".join(errors))
    lines.append(
        "GitHub Actions may take several minutes. Ask for a status update with the run ID, "
        "or check the Actions tab in GitHub."
    )

    return {
        "status": "ok" if triggered else "error",
        "summary": "\n".join(lines),
        "repo": target.repo,
        "deploy_repo": target.dispatch_repo,
        "project_key": target.project_key,
        "ref": product_ref,
        "dispatch_ref": dispatch_branch,
        "triggered": triggered,
        "skipped_workflows": skipped_workflows,
        "prod_markers": prod_markers,
        "errors": errors,
        "site_urls": target.site_urls,
        "workflow_inputs": inputs or None,
    }


def get_deployment_status(
    *,
    repo: str,
    run_id: int,
    github_token: Optional[str] = None,
) -> Dict[str, Any]:
    owner, name = parse_repo(repo)
    client = _github_client(github_token)
    run = client.get_workflow_run(owner, name, int(run_id))
    status = (run.get("status") or "unknown").lower()
    conclusion = (run.get("conclusion") or "").lower()
    wf_name = run.get("name") or run.get("path") or "workflow"
    html_url = run.get("html_url") or ""

    if status == "completed":
        if conclusion == "success":
            msg = f"Run #{run_id} ({wf_name}) completed successfully."
        else:
            msg = f"Run #{run_id} ({wf_name}) completed with conclusion: {conclusion or 'unknown'}."
    else:
        msg = f"Run #{run_id} ({wf_name}) is still {status}."

    return {
        "status": "ok",
        "summary": msg,
        "run_id": run_id,
        "workflow_status": status,
        "conclusion": conclusion or None,
        "html_url": html_url,
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
    }


def _log_zip_max_bytes() -> int:
    raw = (os.environ.get("BIGAS_CI_LOG_ZIP_MAX_BYTES") or "").strip()
    if raw.isdigit():
        return max(1024, int(raw))
    return DEFAULT_LOG_ZIP_MAX_BYTES


def fetch_github_action_logs(
    *,
    repo: str,
    run_id: int,
    github_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Download and parse logs from failed jobs on a GitHub Actions workflow run."""
    owner, name = parse_repo(repo)
    client = _github_client(github_token)
    try:
        jobs = client.list_workflow_jobs(owner, name, int(run_id))
    except GitHubActionsError as e:
        raise DevOpsError(str(e)) from e

    failed = find_failed_jobs(jobs)
    if not failed:
        raise DevOpsError(f"No failed jobs found for workflow run #{run_id}")

    max_bytes = _log_zip_max_bytes()
    zip_path: Optional[str] = None
    # GitHub's logs endpoint 302s to storage that rejects HEAD, so there is no
    # usable size pre-check. Stream the zip and abort past max_bytes instead.
    use_zip = True
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp.close()
    zip_path = tmp.name
    try:
        client.download_run_logs_zip(owner, name, int(run_id), max_bytes=max_bytes, dest_path=zip_path)
    except Exception as e:
        logger.warning("Could not download run logs zip for run #%s: %s", run_id, e)
        use_zip = False
        try:
            os.unlink(zip_path)
        except OSError:
            pass
        zip_path = None

    parts: List[str] = []
    job_names: List[str] = []
    try:
        for job in failed[:3]:
            job_name = (job.get("name") or "job").strip()
            job_names.append(job_name)
            raw = ""
            if use_zip and zip_path:
                try:
                    raw = extract_job_logs_from_zip(zip_path, job_name)
                except (OSError, zipfile.BadZipFile) as e:
                    logger.warning("Could not extract zip logs for job %s: %s", job_name, e)
            if not raw.strip():
                job_id = job.get("id")
                if job_id:
                    try:
                        raw = client.get_job_logs(owner, name, int(job_id))
                    except GitHubActionsError as e:
                        parts.append(f"### {job_name}\n(could not fetch logs: {e})")
                        continue
            excerpt = truncate_log_text(raw) if raw.strip() else ""
            if excerpt:
                parts.append(f"### {job_name}\n{excerpt}")

        combined = "\n\n".join(parts).strip()
        if not combined:
            combined = f"No failed-job logs found for run #{run_id}."
        names = ", ".join(job_names) or "unknown job"
        return {
            "status": "ok",
            "summary": f"Parsed failed job logs for run #{run_id} ({names}).",
            "repo": repo,
            "run_id": int(run_id),
            "failed_job_names": job_names,
            "logs": combined[:32000],
            "used_zip_download": use_zip,
        }
    finally:
        if zip_path:
            try:
                os.unlink(zip_path)
            except OSError:
                pass


def get_commit_diff(
    *,
    repo: str,
    commit_sha: str,
    github_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch the diff/patches for a commit."""
    owner, name = parse_repo(repo)
    client = _github_client(github_token)
    try:
        commit = client.get_commit(owner, name, commit_sha.strip())
    except GitHubActionsError as e:
        raise DevOpsError(str(e)) from e
    diff_text = format_commit_diff(commit)
    sha = (commit.get("sha") or commit_sha).strip()
    return {
        "status": "ok",
        "summary": f"Fetched diff for commit {sha[:12]}.",
        "repo": repo,
        "commit_sha": sha,
        "diff": diff_text,
        "files_changed": len(commit.get("files") or []),
    }


def create_github_pr(
    *,
    repo: str,
    base_branch: str,
    new_branch_name: str,
    title: str,
    body: str,
    files_to_change: Dict[str, str],
    github_token: Optional[str] = None,
    base_commit_sha: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a branch with file changes and open a pull request."""
    if not files_to_change:
        raise DevOpsError("files_to_change must include at least one file path")
    branch = (new_branch_name or "").strip()
    if not branch.startswith(HOTFIX_BRANCH_PREFIX):
        raise DevOpsError(f"new_branch_name must start with {HOTFIX_BRANCH_PREFIX}")

    owner, name = parse_repo(repo)
    client = _github_client(github_token)
    base = (base_branch or client.get_default_branch(owner, name)).strip()
    parent_sha = (base_commit_sha or "").strip()
    if not parent_sha:
        try:
            parent_sha = client.get_ref_sha(owner, name, base)
        except GitHubActionsError as e:
            raise DevOpsError(str(e)) from e
    try:
        base_commit = client.get_commit(owner, name, parent_sha)
    except GitHubActionsError as e:
        raise DevOpsError(str(e)) from e

    base_tree = ((base_commit.get("commit") or {}).get("tree") or {}).get("sha") or ""
    if not base_tree:
        raise DevOpsError(f"Could not resolve tree for base branch {base}")

    entries: List[Dict[str, str]] = []
    for path, content in files_to_change.items():
        filename = (path or "").strip().lstrip("/")
        if not filename:
            continue
        blob_sha = client.create_blob(owner, name, content)
        entries.append({"path": filename, "mode": "100644", "type": "blob", "sha": blob_sha})
    if not entries:
        raise DevOpsError("No valid file paths in files_to_change")

    try:
        tree_sha = client.create_tree(owner, name, base_tree, entries)
        commit_sha = client.create_git_commit(
            owner,
            name,
            message=title.strip() or f"fix: {branch}",
            tree_sha=tree_sha,
            parent_sha=parent_sha,
        )
        client.create_branch_ref(owner, name, branch, commit_sha)
        pr = client.create_pull_request(
            owner,
            name,
            title=title.strip() or f"Hotfix: {branch}",
            body=(body or "").strip() or "Automated hotfix from Bigas self-healing CI.",
            head=branch,
            base=base,
        )
    except GitHubActionsError as e:
        raise DevOpsError(str(e)) from e

    pr_number = pr.get("number")
    html_url = (pr.get("html_url") or "").strip()
    return {
        "status": "ok",
        "summary": f"Opened pull request #{pr_number} from `{branch}` → `{base}`.",
        "repo": repo,
        "base_branch": base,
        "head_branch": branch,
        "pr_number": pr_number,
        "html_url": html_url,
        "commit_sha": commit_sha,
    }


def get_failed_run_excerpt(
    *,
    repo: str,
    run_id: int,
    github_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch a short log excerpt from failed jobs on a workflow run."""
    fetched = fetch_github_action_logs(repo=repo, run_id=run_id, github_token=github_token)
    return {
        "status": "ok",
        "summary": fetched.get("summary") or "",
        "repo": repo,
        "run_id": int(run_id),
        "failed_job_names": fetched.get("failed_job_names") or [],
        "excerpt": (fetched.get("logs") or "")[:8000],
    }


def check_website_health(url: str) -> Dict[str, Any]:
    target = (url or "").strip()
    if not target:
        raise DevOpsError("url is required")
    if not target.startswith("http://") and not target.startswith("https://"):
        target = f"https://{target}"

    started = time.perf_counter()
    status_code, error, connection_failure = _check_http_status(target)
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    healthy = status_code is not None and status_code < 400 and not error
    if healthy:
        summary = f"{target} returned HTTP {status_code} in {elapsed_ms}ms."
    elif connection_failure:
        summary = f"{target} is unreachable ({error})."
    else:
        summary = f"{target} check failed: {error or 'unknown error'}."

    return {
        "status": "ok",
        "summary": summary,
        "url": target,
        "http_status": status_code,
        "response_time_ms": elapsed_ms,
        "is_healthy": healthy,
        "error": error,
    }
