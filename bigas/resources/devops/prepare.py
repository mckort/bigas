"""Versioned prepare-deploy: merge to main, risk report, confirm, close, notes."""
from __future__ import annotations

import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from bigas.portfolio import brand_name, jira_project_keys, normalize_project_key, resolve_project
from bigas.resources.cto.autofix.heuristics import (
    review_is_ready_to_merge,
    review_needs_autofix,
    strip_leaked_review_preamble,
)
from bigas.resources.cto.pr_review.github_client import GitHubPRCommentError
from bigas.resources.devops.service import DevOpsError, check_deployment_risk, list_shipping_commits
from bigas.resources.product.create_jira_issue.lookup import parse_issue_keys
from bigas.tickets.constants import is_in_release_cut
from bigas.tickets.releases import tickets_on_version
from bigas.tickets.semver import SemverError, normalize_version_name
from bigas.tickets.store import get_ticket_store

logger = logging.getLogger(__name__)

_PREPARE_RE = re.compile(
    r"\bprepare\s+deploy\b"
    r"(?:\s+(?P<project>[A-Za-z]{2,8}))?"
    r"(?:\s+(?P<version>v?\d+\.\d+\.\d+))?",
    re.I,
)
_POLL_TIMEOUT_SEC = 45 * 60
# After a nits-only inline review, GitHub Actions may re-run review_and_comment_pr
# and overwrite the marked comment moments later.
_ACTIONS_REVIEW_WAIT_SEC = 90
# Resume an orphaned pre_check only after the live risk check has had time to
# stamp ``pre_check_running_at``. A stale stamp means the prior run crashed.
_PRE_CHECK_RESUME_AFTER_SEC = 5
_PRE_CHECK_RUNNING_STALE_SEC = 120
_PRE_CHECK_RESUME_MAX = 3
_pre_check_resume_locks: Dict[str, threading.Lock] = {}
_pre_check_resume_locks_guard = threading.Lock()


def _marked_review_body(
    gh: Any, *, owner: str, repo_name: str, pr_number: int
) -> str:
    from bigas.resources.cto.pr_review.github_client import BIGAS_REVIEW_MARKER

    getter = getattr(gh, "get_marked_comment_body", None)
    if not callable(getter):
        return ""
    try:
        body = getter(
            owner=owner,
            repo=repo_name,
            pr_number=pr_number,
            marker=BIGAS_REVIEW_MARKER,
        )
    except Exception:
        logger.warning(
            "Could not read the Bigas review comment before merge", exc_info=True
        )
        return ""
    if not isinstance(body, str):
        return ""
    return strip_leaked_review_preamble(body.strip())


def _cancel_auto_merge_quiet(
    gh: Any, *, owner: str, repo_name: str, pr_number: int
) -> None:
    """Best-effort cancel of GitHub auto-merge when review is no longer clean."""
    disabler = getattr(gh, "disable_pull_request_auto_merge", None)
    if not callable(disabler):
        return
    try:
        disabler(owner, repo_name, pr_number)
    except Exception:
        logger.warning(
            "Could not disable auto-merge on %s/%s#%s",
            owner,
            repo_name,
            pr_number,
            exc_info=True,
        )


def _fail_merged_with_open_findings(
    *,
    thread_id: Optional[str],
    pr_url: str,
    reason: str,
    project_key: Optional[str] = None,
) -> Dict[str, Any]:
    _complete_pipeline_progress(thread_id, project_key=project_key)
    _post(
        thread_id,
        "The release PR was merged before autofix could run "
        f"({reason}). I will not treat that as a clean review: {pr_url}",
        project_key=project_key,
    )
    return {
        "status": "failed",
        "summary": "Merged before review findings were fixed.",
        "pr_url": pr_url,
        "active": False,
    }


def _defer_until_review_workflow_finishes(
    *,
    repo: str,
    pr_number: int,
    pr_url: str,
    thread_id: Optional[str],
    project_key: str,
    version: str,
    cut_keys: Optional[List[str]],
    review_phase: str,
) -> Dict[str, Any]:
    _post(
        thread_id,
        "⏳ A Bigas review is still running. I will not merge until it finishes.",
        role="system",
        status="in_progress",
    )
    set_prepare_poll(thread_id, {
            "phase": "wait_review_workflow",
            "repo": repo,
            "pr_number": pr_number,
            "pr_url": pr_url,
            "project_key": project_key,
            "version": version,
            "cut_keys": list(cut_keys or []),
            "review_phase": review_phase,
            "started_at": datetime.now(timezone.utc).isoformat(),
        })
    return {"status": "polling", "deploy_poll_active": True, "pr_url": pr_url}


def _review_workflow_running(gh: Any, owner: str, repo_name: str, pr_number: int) -> bool:
    checker = getattr(gh, "pull_request_review_workflow_running", None)
    if not callable(checker):
        return False
    try:
        return bool(checker(owner, repo_name, pr_number))
    except Exception:
        logger.warning(
            "Could not check for an in-flight Bigas review on %s/%s#%s",
            owner,
            repo_name,
            pr_number,
            exc_info=True,
        )
        return False


def is_prepare_start(text: str) -> bool:
    return bool(_PREPARE_RE.search(text or ""))


def parse_prepare_command(text: str) -> Dict[str, str]:
    match = _PREPARE_RE.search(text or "")
    project = ""
    version = ""
    if match:
        project = normalize_project_key(match.group("project"))
        version = (match.group("version") or "").strip()
    if not project:
        project = resolve_project(text or "") or ""
    if version:
        try:
            version = normalize_version_name(version)
        except SemverError:
            version = version.lstrip("vV")
    return {"project_key": project, "version": version}


def _store():
    from bigas.chat.db import get_chat_store

    return get_chat_store()


def _post(
    thread_id: Optional[str],
    content: str,
    *,
    role: str = "assistant",
    status: Optional[str] = None,
    project_key: Optional[str] = None,
) -> None:
    if not thread_id or not (content or "").strip():
        return
    from bigas.resources.devops.progress_messages import pipeline_metadata

    _store().add_message(
        thread_id,
        role=role,
        content=content.strip(),
        metadata=pipeline_metadata(status=status, project_key=project_key),
    )


def _complete_pipeline_progress(
    thread_id: Optional[str], *, project_key: Optional[str] = None
) -> None:
    if not thread_id:
        return
    from bigas.resources.devops.progress_messages import complete_pipeline_progress

    complete_pipeline_progress(_store(), thread_id, project_key=project_key)


def _thread_get(thread_id: Optional[str], key: str) -> Optional[Dict[str, Any]]:
    if not thread_id:
        return None
    thread = _store().get_thread(thread_id) or {}
    value = thread.get(key)
    return value if isinstance(value, dict) else None


def _thread_set(thread_id: Optional[str], **fields: Any) -> None:
    if not thread_id or not hasattr(_store(), "patch_thread"):
        return
    _store().patch_thread(thread_id, **fields)


def pending_release_notes(thread_id: Optional[str]) -> Optional[Dict[str, Any]]:
    return _thread_get(thread_id, "pending_release_notes")


def prepare_poll_map_from_thread(
    thread: Optional[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Normalize legacy ``pending_prepare_poll`` plus ``pending_prepare_polls``."""
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(thread, dict):
        return out
    raw_map = thread.get("pending_prepare_polls")
    if isinstance(raw_map, dict):
        for key, value in raw_map.items():
            if not isinstance(value, dict):
                continue
            project = normalize_project_key(value.get("project_key") or key)
            if project:
                out[project] = {**value, "project_key": project}
    legacy = thread.get("pending_prepare_poll")
    if isinstance(legacy, dict):
        project = normalize_project_key(legacy.get("project_key"))
        if project and project not in out:
            out[project] = {**legacy, "project_key": project}
    return out


def _all_prepare_polls(thread_id: Optional[str]) -> Dict[str, Dict[str, Any]]:
    if not thread_id:
        return {}
    return prepare_poll_map_from_thread(_store().get_thread(thread_id) or {})


def pending_prepare_poll(
    thread_id: Optional[str], project_key: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    polls = _all_prepare_polls(thread_id)
    if not polls:
        return None
    if project_key:
        return polls.get(normalize_project_key(project_key))
    if len(polls) == 1:
        return next(iter(polls.values()))
    return next(iter(polls.values()))


def _write_prepare_poll_map(
    thread_id: Optional[str], polls: Dict[str, Dict[str, Any]]
) -> None:
    cleaned = {
        key: {**value, "project_key": key}
        for key, value in polls.items()
        if isinstance(value, dict) and key
    }
    legacy = next(iter(cleaned.values())) if cleaned else None
    _thread_set(
        thread_id,
        pending_prepare_polls=cleaned or None,
        pending_prepare_poll=legacy,
    )


def set_prepare_poll(
    thread_id: Optional[str], payload: Optional[Dict[str, Any]]
) -> None:
    if not thread_id:
        return
    polls = _all_prepare_polls(thread_id)
    if payload is None:
        polls = {}
        _write_prepare_poll_map(thread_id, polls)
        return
    key = normalize_project_key(payload.get("project_key"))
    if not key:
        return
    polls[key] = {**payload, "project_key": key}
    _write_prepare_poll_map(thread_id, polls)


def clear_prepare_poll(
    thread_id: Optional[str], *, project_key: Optional[str] = None
) -> None:
    if not thread_id:
        return
    if not project_key:
        _write_prepare_poll_map(thread_id, {})
        return
    polls = _all_prepare_polls(thread_id)
    polls.pop(normalize_project_key(project_key), None)
    _write_prepare_poll_map(thread_id, polls)


def clear_prepare_state(
    thread_id: Optional[str], *, project_key: Optional[str] = None
) -> None:
    if not thread_id:
        return
    clear_prepare_poll(thread_id, project_key=project_key)
    # Release notes stay a single thread slot; a new prepare supersedes them.
    _thread_set(thread_id, pending_release_notes=None)


def clear_pending_release_notes(thread_id: Optional[str]) -> None:
    if not thread_id:
        return
    _thread_set(thread_id, pending_release_notes=None)


def format_version_ticket_report(
    project_key: str,
    version: str,
    tickets: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    items = tickets if tickets is not None else tickets_on_version(project_key, version)
    in_cut: List[Dict[str, Any]] = []
    open_tickets: List[Dict[str, Any]] = []
    for ticket in items:
        if is_in_release_cut(ticket.get("status") or "", project_key=project_key):
            in_cut.append(ticket)
        else:
            open_tickets.append(ticket)

    lines = [f"**{project_key} {version} — what's in this cut**"]
    if in_cut:
        lines.append("")
        lines.append(f"Included ({len(in_cut)} Done or Final approval):")
        for ticket in in_cut[:30]:
            key = ticket.get("key") or "?"
            title = (ticket.get("title") or ticket.get("summary") or "").strip()
            status = (ticket.get("status") or "").strip()
            label = key if status == "Done" else f"{key} ({status or 'in cut'})"
            lines.append(f"- {label}: {title}" if title else f"- {label}")
        if len(in_cut) > 30:
            lines.append(f"- …and {len(in_cut) - 30} more")
    else:
        lines.append("")
        lines.append("No Done or Final approval tickets are assigned to this release.")

    if open_tickets:
        lines.append("")
        lines.append(f"**Open tickets ({len(open_tickets)}) — not in this cut if you deploy:**")
        for ticket in open_tickets[:20]:
            key = ticket.get("key") or "?"
            title = (ticket.get("title") or ticket.get("summary") or "").strip()
            status = (ticket.get("status") or "open").strip()
            label = f"{key} ({status})"
            lines.append(f"- {label}: {title}" if title else f"- {label}")
        lines.append(
            "If you deploy anyway they move to the next existing unreleased version, "
            "or lose their version assignment if none exists."
        )
    return "\n".join(lines), in_cut, open_tickets


def _ticket_keys_for_project(project_key: str, text: str) -> List[str]:
    prefix = f"{normalize_project_key(project_key)}-"
    return [key for key in parse_issue_keys(text, max_keys=200) if key.startswith(prefix)]


_SHA_TOKEN_RE = re.compile(r"\b[0-9a-f]{7,40}\b", re.I)


def _first_line(message: str) -> str:
    return (message or "").split("\n", 1)[0].strip()


def _ticket_blob(ticket: Dict[str, Any]) -> str:
    return " ".join(
        [
            str(ticket.get("description") or ""),
            str(ticket.get("title") or ""),
            str(ticket.get("summary") or ""),
        ]
    )


def _ticket_mentions_sha(ticket: Dict[str, Any], sha: str) -> bool:
    """True when the ticket text cites this commit (full or short SHA)."""
    wanted = (sha or "").strip().lower()
    if len(wanted) < 7:
        return False
    short = wanted[:7]
    for token in _SHA_TOKEN_RE.findall(_ticket_blob(ticket)):
        found = token.lower()
        if found.startswith(short) or wanted.startswith(found):
            return True
    return False


def _keys_for_shipping_commit(
    project_key: str,
    commit: Dict[str, Any],
    cut_by_key: Dict[str, Dict[str, Any]],
) -> List[str]:
    """Ticket keys from the commit message, linked PR, or SHA cited on a cut ticket."""
    key = normalize_project_key(project_key)
    prefix = f"{key}-"
    found: List[str] = []
    seen = set()

    def _add(item: str) -> None:
        normalized = (item or "").strip().upper()
        if not normalized.startswith(prefix) or normalized in seen:
            return
        seen.add(normalized)
        found.append(normalized)

    text = commit.get("message") or commit.get("subject") or ""
    for item in _ticket_keys_for_project(key, text):
        _add(item)
    for item in commit.get("pr_keys") or []:
        _add(str(item))
    if found:
        return found
    sha = (commit.get("sha") or "").strip()
    for item, ticket in cut_by_key.items():
        if _ticket_mentions_sha(ticket, sha):
            _add(item)
    return found


def _pr_project_keys(project_key: str, pull: Dict[str, Any]) -> List[str]:
    """Every project ticket key on a pull request, not only the first."""
    if not isinstance(pull, dict):
        return []
    prefix = f"{normalize_project_key(project_key)}-"
    head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
    text = "\n".join(
        [
            str(pull.get("title") or ""),
            str(pull.get("body") or ""),
            str((head or {}).get("ref") or ""),
        ]
    )
    return [item for item in parse_issue_keys(text, max_keys=200) if item.startswith(prefix)]


def _enrich_commits_with_pr_keys(
    *,
    project_key: str,
    repo: str,
    commits: List[Dict[str, Any]],
    max_lookups: int = 20,
) -> List[Dict[str, Any]]:
    """Attach every linked PR ticket key, even when the commit message already has one.

    Commits whose messages lack a project ticket key are looked up first, so a
    long release cannot spend the whole lookup budget on commits that already
    name their tickets. Repeated SHAs reuse the first pull-request response.
    """
    repo = (repo or "").strip()
    if not repo or "/" not in repo or not commits:
        return commits
    key = normalize_project_key(project_key)
    try:
        client = _github_client()
    except Exception:
        logger.warning("Could not create GitHub client to attach PR keys", exc_info=True)
        return commits
    owner, name = repo.split("/", 1)
    missing_keys: List[Dict[str, Any]] = []
    has_keys: List[Dict[str, Any]] = []
    for commit in commits:
        text = commit.get("message") or commit.get("subject") or ""
        if _ticket_keys_for_project(key, text):
            has_keys.append(commit)
        else:
            missing_keys.append(commit)
    lookups = 0
    pulls_by_sha: Dict[str, List[Dict[str, Any]]] = {}
    for commit in missing_keys + has_keys:
        sha = (commit.get("sha") or "").strip()
        if not sha:
            continue
        if sha not in pulls_by_sha:
            if lookups >= max_lookups:
                continue
            lookups += 1
            try:
                pulls_by_sha[sha] = client.list_pulls_for_commit(owner, name, sha)
            except Exception:
                logger.warning(
                    "list_pulls_for_commit failed for %s@%s", repo, sha[:7], exc_info=True
                )
                pulls_by_sha[sha] = []
                continue
        pr_keys: List[str] = []
        seen = set()
        for pull in pulls_by_sha[sha]:
            for found in _pr_project_keys(key, pull):
                if found in seen:
                    continue
                seen.add(found)
                pr_keys.append(found)
        if pr_keys:
            commit["pr_keys"] = pr_keys
    return commits


def format_git_reconcile_report(
    *,
    project_key: str,
    version: str,
    in_cut: List[Dict[str, Any]],
    commits: List[Dict[str, Any]],
    compared: Optional[List[str]] = None,
    truncated: bool = False,
    errors: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Match board cut tickets to commit messages on the shipping git range."""
    key = normalize_project_key(project_key)
    cut_by_key = {
        (ticket.get("key") or "").strip().upper(): ticket
        for ticket in in_cut
        if (ticket.get("key") or "").strip()
    }
    store = get_ticket_store()
    matched: List[Dict[str, Any]] = []
    extra: List[Dict[str, Any]] = []
    seen_cut: set = set()
    seen_extra_sha: set = set()

    for commit in commits:
        sha = (commit.get("sha") or "").strip()
        subject = (commit.get("subject") or _first_line(commit.get("message") or "")).strip()
        keys = _keys_for_shipping_commit(key, commit, cut_by_key)
        hit_cut = [item for item in keys if item in cut_by_key]
        if hit_cut:
            for item in hit_cut:
                if item in seen_cut:
                    continue
                seen_cut.add(item)
                matched.append(
                    {
                        "key": item,
                        "ticket": cut_by_key[item],
                        "sha": sha,
                        "subject": subject,
                    }
                )
            continue

        reason = "no ticket key"
        other_version = ""
        open_on_cut = ""
        if keys:
            found = None
            for item in keys:
                found = store.get_ticket_by_key(item)
                if found:
                    break
            if not found:
                reason = f"{keys[0]} has no board ticket"
            elif is_in_release_cut(found.get("status") or "", project_key=key):
                assigned = (found.get("fix_version") or "").strip() or "unassigned"
                other_version = assigned
                reason = f"{found.get('key')} is on {assigned}, not {version}"
            else:
                open_on_cut = found.get("key") or keys[0]
                reason = (
                    f"{open_on_cut} is {(found.get('status') or 'open').strip()} "
                    f"— not in this cut"
                )
        if sha and sha in seen_extra_sha:
            continue
        if sha:
            seen_extra_sha.add(sha)
        extra.append(
            {
                "sha": sha,
                "subject": subject or "(no subject)",
                "keys": keys,
                "reason": reason,
                "other_version": other_version,
                "open_on_cut": open_on_cut,
            }
        )

    compared_ok = bool(compared) or (commits and not errors)
    missing = [
        ticket
        for item, ticket in cut_by_key.items()
        if item not in seen_cut
    ] if compared_ok else []
    extra = extra if compared_ok else []

    lines = [f"**Git vs board for {key} {version}**"]
    if compared:
        lines.append("Compared `" + "`, `".join(compared) + "`.")
    elif errors:
        lines.append("Could not compare git to this cut.")
    else:
        lines.append("No production tag or branch range to compare.")

    if truncated:
        lines.append("GitHub returned a truncated commit list (more than 250 commits).")
    if errors:
        lines.append("Compare errors: " + "; ".join(errors))

    if not compared_ok:
        lines.append("Skipping ticket↔commit matching until git compare succeeds.")
        return {
            "text": "\n".join(lines),
            "matched": [],
            "missing_from_git": [],
            "extra_commits": [],
            "needs_confirm": bool(errors),
            "errors": list(errors or []),
        }

    if matched:
        lines.append("")
        lines.append(f"In this cut and in git ({len(matched)}):")
        for row in matched[:30]:
            ticket = row["ticket"]
            title = (ticket.get("title") or ticket.get("summary") or "").strip()
            short = (row.get("sha") or "")[:7]
            suffix = f" `{short}`" if short else ""
            lines.append(
                f"- {row['key']}: {title}{suffix}" if title else f"- {row['key']}{suffix}"
            )
        if len(matched) > 30:
            lines.append(f"- …and {len(matched) - 30} more")

    if missing:
        lines.append("")
        lines.append(
            f"**On this cut, not in git ({len(missing)})** — code may not be on the branch:"
        )
        for ticket in missing[:20]:
            tkey = ticket.get("key") or "?"
            title = (ticket.get("title") or ticket.get("summary") or "").strip()
            status = (ticket.get("status") or "").strip()
            label = f"{tkey} ({status})" if status else tkey
            lines.append(f"- {label}: {title}" if title else f"- {label}")
        if len(missing) > 20:
            lines.append(f"- …and {len(missing) - 20} more")

    if extra:
        lines.append("")
        lines.append(
            f"**Also shipping — not a ticket on {version} ({len(extra)}):**"
        )
        for row in extra[:20]:
            short = (row.get("sha") or "")[:7]
            subject = row.get("subject") or "(no subject)"
            reason = row.get("reason") or ""
            prefix = f"`{short}` " if short else ""
            lines.append(f"- {prefix}{subject} — {reason}")
        if len(extra) > 20:
            lines.append(f"- …and {len(extra) - 20} more")

    if not matched and not missing and not extra and not errors:
        lines.append("")
        lines.append("No commits between prod and the feature branch.")

    needs_confirm = bool(missing or extra)
    return {
        "text": "\n".join(lines),
        "matched": matched,
        "missing_from_git": missing,
        "extra_commits": extra,
        "needs_confirm": needs_confirm,
        "errors": list(errors or []),
        "compared": list(compared or []),
    }


def reconcile_release_with_git(
    *,
    project_key: str,
    version: str,
    in_cut: List[Dict[str, Any]],
    head_ref: str = "main",
) -> Dict[str, Any]:
    try:
        shipping = list_shipping_commits(project_key=project_key, head_ref=head_ref)
    except Exception as exc:
        logger.exception("list_shipping_commits failed")
        failed = format_git_reconcile_report(
            project_key=project_key,
            version=version,
            in_cut=in_cut,
            commits=[],
            errors=[str(exc)],
        )
        failed["commits"] = []
        return failed
    commits = list(shipping.get("commits") or [])
    try:
        commits = _enrich_commits_with_pr_keys(
            project_key=project_key,
            repo=str(shipping.get("repo") or ""),
            commits=commits,
        )
    except Exception:
        logger.warning("Could not attach PR keys to shipping commits", exc_info=True)
    report = format_git_reconcile_report(
        project_key=project_key,
        version=version,
        in_cut=in_cut,
        commits=commits,
        compared=shipping.get("compared") or [],
        truncated=bool(shipping.get("truncated")),
        errors=shipping.get("errors") or [],
    )
    report["commits"] = commits
    return report


def _commits_for_release_keys(project_key: str, version: str) -> List[Dict[str, Any]]:
    """Commits on the production branch and this version's branch, so a squash does not hide keys."""
    repo = ""
    heads = ["main"]
    try:
        repo = _project_repo(project_key)
        feature, production = _branch_pair(project_key, repo, version)
        feature = (feature or "").strip()
        prod_branch = (production or "").strip() or "main"
        heads = [prod_branch]
        if feature and feature not in heads:
            heads.append(feature)
    except Exception:
        logger.warning(
            "Could not resolve release branches for %s %s",
            project_key,
            version,
            exc_info=True,
        )

    commits: List[Dict[str, Any]] = []
    seen = set()
    repo_name = repo or ""
    for head in heads:
        try:
            shipping = list_shipping_commits(project_key=project_key, head_ref=head)
        except Exception:
            logger.warning(
                "Could not list commits on %s for %s %s",
                head,
                project_key,
                version,
                exc_info=True,
            )
            continue
        repo_name = repo_name or str(shipping.get("repo") or "")
        rows = list(shipping.get("commits") or [])
        if repo_name:
            try:
                rows = _enrich_commits_with_pr_keys(
                    project_key=project_key,
                    repo=repo_name,
                    commits=rows,
                )
            except Exception:
                logger.warning("Could not attach PR keys for %s %s", project_key, version, exc_info=True)
        for row in rows:
            sha = (row.get("sha") or "").strip()
            if sha:
                if sha in seen:
                    continue
                seen.add(sha)
            commits.append(row)
    return commits


def promote_open_tickets_present_in_git(project_key: str, version: str) -> List[Dict[str, Any]]:
    """Move version tickets to Final approval when their key is already in git.

    A merged feature PR can leave the card in To Do. That ticket still shipped
    and must stay on this version instead of being carried to the next one.
    """
    key = normalize_project_key(project_key)
    try:
        ver = normalize_version_name(version)
    except SemverError:
        ver = (version or "").strip()
    open_tickets = [
        ticket
        for ticket in tickets_on_version(key, ver)
        if not is_in_release_cut(ticket.get("status") or "", project_key=key)
    ]
    if not open_tickets:
        return []
    commits = _commits_for_release_keys(key, ver)
    if not commits:
        return []
    by_key = {
        (ticket.get("key") or "").strip().upper(): ticket
        for ticket in open_tickets
        if (ticket.get("key") or "").strip()
    }
    present = set()
    for commit in commits:
        for item in _keys_for_shipping_commit(key, commit, by_key):
            canonical = (item or "").strip().upper()
            if canonical in by_key:
                present.add(canonical)
    if not present:
        return []

    store = get_ticket_store()
    promoted: List[Dict[str, Any]] = []
    for item in sorted(present):
        ticket = by_key[item]
        ticket_id = ticket.get("ticket_id")
        if not ticket_id:
            continue
        try:
            updated = store.update_ticket(ticket_id, status="Final approval (manual)")
        except Exception:
            logger.warning("Could not promote %s to Final approval", item, exc_info=True)
            continue
        if not updated:
            continue
        try:
            store.add_comment(
                ticket_id,
                (
                    f"Moved to Final approval because {item} is already in the "
                    f"{ver} git history."
                ),
                author_name="Bigas",
            )
        except Exception:
            logger.warning("Could not comment on %s after promotion", item, exc_info=True)
        promoted.append(updated)
    return promoted


def _github_client():
    from bigas.resources.devops.github_actions import GitHubActionsClient, GitHubActionsError

    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        raise GitHubActionsError("GITHUB_TOKEN is required to prepare a release PR")
    return GitHubActionsClient(token)


def _project_repo(project_key: str) -> str:
    from bigas.resources.product.jira_automation.config import JiraAutomationConfig

    cfg = JiraAutomationConfig.from_env()
    repo = (cfg.repo_for_project(project_key) or "").strip()
    if not repo or "/" not in repo:
        raise DevOpsError(f"No GitHub repo mapped for {project_key}")
    return repo


def _branch_pair(project_key: str, repo: str, version: str = "") -> Tuple[str, str]:
    from bigas.resources.product.jira_automation.config import JiraAutomationConfig

    cfg = JiraAutomationConfig.from_env()
    feature = (
        cfg.automerge_branch_for_project(
            project_key, repo, fix_version=version
        )
        or "main"
    ).strip()
    production = (cfg.base_branch_for_repo(repo) or "main").strip()
    return feature, production


def compare_ahead_count(compare: Dict[str, Any]) -> int:
    """Commits (or files) that `head` has beyond `base` in a GitHub compare payload."""
    ahead = int(compare.get("ahead_by") or 0)
    total = int(compare.get("total_commits") or 0)
    commits = compare.get("commits") if isinstance(compare.get("commits"), list) else []
    files = compare.get("files") if isinstance(compare.get("files"), list) else []
    count = max(ahead, total, len(commits))
    if count <= 0 and files:
        return 1
    return count


def cut_ticket_keys(project_key: str, version: str) -> List[str]:
    keys: List[str] = []
    seen = set()
    for ticket in tickets_on_version(project_key, version):
        if not is_in_release_cut(ticket.get("status") or "", project_key=project_key):
            continue
        key = (ticket.get("key") or "").strip().upper()
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def _keys_suffix(keys: List[str], *, limit: int = 8) -> str:
    if not keys:
        return ""
    shown = keys[:limit]
    extra = f" +{len(keys) - limit}" if len(keys) > limit else ""
    return f" ({', '.join(shown)}{extra})"


def release_pr_title(version: str, feature: str, production: str, keys: List[str]) -> str:
    return (
        f"Release {version}: merge {feature} into {production}"
        f"{_keys_suffix(keys)}"
    )


def release_pr_body(
    project_key: str,
    version: str,
    feature: str,
    production: str,
    keys: List[str],
) -> str:
    lines = [
        f"Prepare deploy of **{project_key} {version}**.",
        "",
        f"Merges `{feature}` into `{production}` so production can ship this cut.",
    ]
    if keys:
        lines.append("")
        lines.append("Cut tickets:")
        for key in keys:
            lines.append(f"- {key}")
    return "\n".join(lines)


def release_commit_title(version: str, keys: List[str]) -> str:
    return f"Release {version}: merge into main{_keys_suffix(keys)}"


def format_main_ship_report(
    *,
    commits: List[Dict[str, Any]],
    compared: Optional[List[str]] = None,
    files_changed: Optional[int] = None,
    branch: str = "main",
) -> str:
    ship = (branch or "main").strip() or "main"
    lines = [f"**On `{ship}` now — yes deploys this**"]
    if compared:
        lines.append("Compared `" + "`, `".join(compared) + "`.")
    if commits:
        lines.append("")
        for commit in commits[:20]:
            short = (commit.get("sha") or "")[:7]
            subject = (
                commit.get("subject")
                or _first_line(commit.get("message") or "")
                or "(no subject)"
            )
            prefix = f"`{short}` " if short else ""
            lines.append(f"- {prefix}{subject}")
        if len(commits) > 20:
            lines.append(f"- …and {len(commits) - 20} more")
    else:
        lines.append("")
        lines.append(f"No commits on `{ship}` that are not already in production.")
    if files_changed is not None:
        lines.append("")
        lines.append(f"{files_changed} file(s) changed vs production.")
    return "\n".join(lines)


def _already_on_main(
    *,
    repo: str,
    production: str,
    reason: str,
    thread_id: Optional[str],
) -> Dict[str, Any]:
    _post(thread_id, reason)
    return {
        "status": "already_on_main",
        "repo": repo,
        "ref": production,
        "reason": reason,
    }


def _compare_feature_ahead(
    client: Any,
    owner: str,
    name: str,
    production: str,
    feature: str,
) -> Tuple[int, Dict[str, Any]]:
    from bigas.resources.devops.github_actions import GitHubActionsError

    try:
        compare = client.compare_refs(owner, name, production, feature)
    except GitHubActionsError as exc:
        raise DevOpsError(str(exc)) from exc
    return compare_ahead_count(compare), compare


def ensure_release_on_main(
    *,
    project_key: str,
    version: str,
    thread_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create/reuse a feature→main PR when needed. Returns merged or polling."""
    repo = _project_repo(project_key)
    feature, production = _branch_pair(project_key, repo, version)
    owner, name = repo.split("/", 1)
    client = _github_client()
    cut_keys = cut_ticket_keys(project_key, version)

    if feature == production:
        fallback = "staging"
        if (version or "").strip():
            from bigas.resources.product.release_workflow import versioned_feature_branch

            fallback = versioned_feature_branch("staging", version) or "staging"
        _post(
            thread_id,
            f"`{project_key}` maps `{feature}` as both feature and production. "
            f"Checking whether `{fallback}` is ahead of `{production}`…",
        )
        if feature != fallback:
            try:
                ahead, _compare = _compare_feature_ahead(
                    client, owner, name, production, fallback
                )
            except DevOpsError as exc:
                return _already_on_main(
                    repo=repo,
                    production=production,
                    reason=(
                        f"No separate feature branch to merge (`{feature}` is production), "
                        f"and `{fallback}` could not be compared ({exc})."
                    ),
                    thread_id=thread_id,
                )
            if ahead > 0:
                feature = fallback
                _post(
                    thread_id,
                    f"`{fallback}` is **{ahead}** commit(s) ahead of `{production}`. "
                    "Opening a release PR.",
                )
            else:
                return _already_on_main(
                    repo=repo,
                    production=production,
                    reason=(
                        f"`{fallback}` is not ahead of `{production}`. "
                        f"Nothing to merge; continuing with `{production}`."
                    ),
                    thread_id=thread_id,
                )
        else:
            return _already_on_main(
                repo=repo,
                production=production,
                reason=(
                    f"`{project_key}` has no separate feature branch "
                    f"(`{feature}` is also production). Continuing with `{production}`."
                ),
                thread_id=thread_id,
            )
    else:
        ahead, _compare = _compare_feature_ahead(
            client, owner, name, production, feature
        )
        if ahead <= 0:
            return _already_on_main(
                repo=repo,
                production=production,
                reason=(
                    f"`{feature}` is not ahead of `{production}` "
                    f"(0 commit(s) to merge). Continuing with `{production}`."
                ),
                thread_id=thread_id,
            )

    existing = client.find_open_pull_request(
        owner, name, head=feature, base=production
    )
    if existing:
        pr_number = int(existing.get("number") or 0)
        pr_url = (existing.get("html_url") or "").strip()
        _post(
            thread_id,
            f"🔗 **Release PR:** reusing [{repo}#{pr_number}]({pr_url}) "
            f"({feature} → {production}, {ahead} commit(s) ahead).",
        )
    else:
        created = client.create_pull_request(
            owner,
            name,
            title=release_pr_title(version, feature, production, cut_keys),
            body=release_pr_body(project_key, version, feature, production, cut_keys),
            head=feature,
            base=production,
        )
        pr_number = int(created.get("number") or 0)
        pr_url = (created.get("html_url") or "").strip()
        _post(
            thread_id,
            f"🔗 **Release PR opened:** [{repo}#{pr_number}]({pr_url}) "
            f"({feature} → {production}, {ahead} commit(s) ahead).",
        )

    if not pr_number:
        raise DevOpsError("Could not resolve a pull request number for the release merge")
    return review_and_merge_release_pr(
        repo=repo,
        pr_number=pr_number,
        thread_id=thread_id,
        project_key=project_key,
        version=version,
        cut_keys=cut_keys,
    )


def _strip_bigas_review_marker(body: str, *, marker: str) -> str:
    text = (body or "").strip()
    if marker and marker in text:
        text = text.replace(marker, "").strip()
    return text


def _pr_autofix_round_counts(
    gh: Any, *, owner: str, repo_name: str, pr_number: int
) -> Tuple[int, int]:
    """Best-effort (agent starts, nits-only starts); (0, 0) if GitHub is unavailable."""
    try:
        if hasattr(gh, "count_autofix_rounds"):
            return gh.count_autofix_rounds(owner, repo_name, pr_number)
    except Exception:
        logger.warning(
            "Could not count autofix rounds for %s/%s#%s",
            owner,
            repo_name,
            pr_number,
            exc_info=True,
        )
    return 0, 0


class _ActionsReviewPollState(NamedTuple):
    body: Optional[str]
    ready: bool
    actions_refreshed: bool


def _poll_actions_review_comment(
    gh: Any,
    *,
    owner: str,
    repo_name: str,
    pr_number: int,
    marker: str,
    initial_body: str,
) -> _ActionsReviewPollState:
    """
    Read the marked Bigas PR comment once and compare to prepare-deploy's review.

    GitHub Actions often overwrites the comment shortly after prepare-deploy posts.
    """
    initial = _strip_bigas_review_marker(initial_body, marker=marker).strip()
    try:
        raw = gh.get_marked_comment_body(owner, repo_name, pr_number)
    except GitHubPRCommentError:
        raw = None
    if not raw:
        return _ActionsReviewPollState(body=None, ready=False, actions_refreshed=False)
    body = _strip_bigas_review_marker(raw, marker=marker)
    stripped = body.strip()
    autofix_count, minor_autofix_count = _pr_autofix_round_counts(
        gh, owner=owner, repo_name=repo_name, pr_number=pr_number
    )
    if review_is_ready_to_merge(
        body,
        autofix_count=autofix_count,
        minor_autofix_count=minor_autofix_count,
    ):
        return _ActionsReviewPollState(
            body=body,
            ready=True,
            actions_refreshed=stripped != initial,
        )
    if stripped != initial:
        return _ActionsReviewPollState(
            body=body,
            ready=False,
            actions_refreshed=True,
        )
    return _ActionsReviewPollState(body=body, ready=False, actions_refreshed=False)


def _continue_release_review_from_body(
    gh: Any,
    *,
    review_body: str,
    owner: str,
    repo_name: str,
    repo: str,
    pr_number: int,
    pr_url: str,
    thread_id: Optional[str],
    project_key: str,
    version: str,
    cut_keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    autofix_count, minor_autofix_count = _pr_autofix_round_counts(
        gh, owner=owner, repo_name=repo_name, pr_number=pr_number
    )
    if review_is_ready_to_merge(
        review_body,
        autofix_count=autofix_count,
        minor_autofix_count=minor_autofix_count,
    ):
        return _merge_or_wait(
            gh,
            owner=owner,
            repo_name=repo_name,
            repo=repo,
            pr_number=pr_number,
            pr_url=pr_url,
            thread_id=thread_id,
            project_key=project_key,
            version=version,
            cut_keys=cut_keys,
        )
    needs, reason = review_needs_autofix(
        review_body,
        autofix_count=autofix_count,
        minor_autofix_count=minor_autofix_count,
    )
    if needs:
        return _launch_autofix_and_poll(
            repo=repo,
            pr_number=pr_number,
            pr_url=pr_url,
            review_body=review_body,
            thread_id=thread_id,
            project_key=project_key,
            version=version,
            reason=reason,
            cut_keys=cut_keys,
        )
    _complete_pipeline_progress(thread_id)
    _post(
        thread_id,
        "Release PR review is not ready to merge "
        f"({reason}). Remaining comments need a human: {pr_url}",
    )
    return {
        "status": "failed",
        "summary": f"Release review not ready ({reason}).",
        "pr_url": pr_url,
    }


def review_and_merge_release_pr(
    *,
    repo: str,
    pr_number: int,
    thread_id: Optional[str] = None,
    project_key: str = "",
    version: str = "",
    phase: str = "initial",
    cut_keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    from bigas.resources.cto.pr_review.github_client import GitHubPRCommentClient
    from bigas.resources.cto.pr_review.markers import reviewed_sha_marker
    from bigas.resources.cto.pr_review.service import PRReviewError, PRReviewService

    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    owner, repo_name = repo.split("/", 1)
    gh = GitHubPRCommentClient(token=token)
    pr = gh.get_pull_request(owner, repo_name, pr_number)
    pr_url = (pr.get("html_url") or f"https://github.com/{repo}/pull/{pr_number}").strip()
    reviewed_head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
    reviewed_sha = str((reviewed_head or {}).get("sha") or "").strip()

    if pr.get("merged"):
        _post(thread_id, f"✅ Release PR already merged: {pr_url}")
        return {
            "status": "merged",
            "repo": repo,
            "pr_url": pr_url,
            "ref": "main",
            "project_key": project_key,
            "version": version,
            "cut_keys": list(cut_keys or []),
        }

    if pr.get("draft"):
        try:
            gh.mark_pull_request_ready_for_review(owner, repo_name, pr_number)
        except GitHubPRCommentError as exc:
            logger.warning("Could not mark release PR ready: %s", exc)

    if _review_workflow_running(gh, owner, repo_name, pr_number):
        return _defer_until_review_workflow_finishes(
            repo=repo,
            pr_number=pr_number,
            pr_url=pr_url,
            thread_id=thread_id,
            project_key=project_key,
            version=version,
            cut_keys=cut_keys,
            review_phase=phase,
        )

    _post(
        thread_id,
        "🔎 **Review:** running CTO review on the release PR…",
        role="system",
        status="in_progress",
    )
    try:
        diff = gh.get_pr_diff(owner, repo_name, pr_number)
        from bigas.resources.cto.pr_review.diff_context import expand_pr_diff

        diff = expand_pr_diff(gh, owner, repo_name, pr_number, diff)
        review = PRReviewService().review(diff=diff, phase=phase, repo=repo)
        review_body = review.text
        gh.post_or_update_pr_comment(
            owner=owner,
            repo=repo_name,
            pr_number=pr_number,
            body=review_body,
            marker=reviewed_sha_marker(reviewed_sha),
        )
    except (PRReviewError, GitHubPRCommentError) as exc:
        _complete_pipeline_progress(thread_id)
        _post(thread_id, f"Release PR review failed: {exc}")
        return {"status": "failed", "summary": str(exc), "pr_url": pr_url}

    fresh = gh.get_pull_request(owner, repo_name, pr_number)
    fresh_head = fresh.get("head") if isinstance(fresh.get("head"), dict) else {}
    fresh_sha = str((fresh_head or {}).get("sha") or "").strip()
    if reviewed_sha and fresh_sha and reviewed_sha != fresh_sha:
        _complete_pipeline_progress(thread_id)
        _post(
            thread_id,
            "The release PR head moved during review "
            f"({reviewed_sha[:7]} → {fresh_sha[:7]}). "
            f"I will not merge that review: {pr_url}",
        )
        return {
            "status": "failed",
            "summary": "Review is stale because the PR head moved.",
            "pr_url": pr_url,
        }

    autofix_count, minor_autofix_count = _pr_autofix_round_counts(
        gh, owner=owner, repo_name=repo_name, pr_number=pr_number
    )
    if review_is_ready_to_merge(
        review_body,
        autofix_count=autofix_count,
        minor_autofix_count=minor_autofix_count,
    ):
        return _merge_or_wait(
            gh,
            owner=owner,
            repo_name=repo_name,
            repo=repo,
            pr_number=pr_number,
            pr_url=pr_url,
            thread_id=thread_id,
            project_key=project_key,
            version=version,
            cut_keys=cut_keys,
            review_phase=phase,
        )

    needs, reason = review_needs_autofix(
        review_body,
        autofix_count=autofix_count,
        minor_autofix_count=minor_autofix_count,
    )
    if not needs:
        if reason == "only non-blocking / nit suggestions":
            _post(
                thread_id,
                "Release review has only non-blocking nits; waiting briefly for "
                "GitHub Actions to refresh the Bigas review comment…",
                role="system",
                status="in_progress",
            )
            set_prepare_poll(thread_id, {
                    "phase": "wait_actions_review",
                    "repo": repo,
                    "pr_number": pr_number,
                    "pr_url": pr_url,
                    "project_key": project_key,
                    "version": version,
                    "cut_keys": list(cut_keys or []),
                    "initial_review_body": review_body,
                    "nit_only_reason": reason,
                    "started_at": datetime.now(timezone.utc).isoformat(),
                })
            return {"status": "polling", "deploy_poll_active": True, "pr_url": pr_url}
        _complete_pipeline_progress(thread_id)
        _post(
            thread_id,
            "Release PR review is not ready to merge "
            f"({reason}). Remaining comments need a human: {pr_url}",
        )
        return {
            "status": "failed",
            "summary": f"Release review not ready ({reason}).",
            "pr_url": pr_url,
        }

    return _launch_autofix_and_poll(
        repo=repo,
        pr_number=pr_number,
        pr_url=pr_url,
        review_body=review_body,
        thread_id=thread_id,
        project_key=project_key,
        version=version,
        reason=reason,
        cut_keys=cut_keys,
    )


def _merge_or_wait(
    gh: Any,
    *,
    owner: str,
    repo_name: str,
    repo: str,
    pr_number: int,
    pr_url: str,
    thread_id: Optional[str],
    project_key: str,
    version: str,
    cut_keys: Optional[List[str]] = None,
    review_phase: str = "initial",
) -> Dict[str, Any]:
    from bigas.resources.cto.pr_review.github_client import (
        GitHubMergeNotReadyError,
        GitHubPRCommentError,
    )

    if _review_workflow_running(gh, owner, repo_name, pr_number):
        return _defer_until_review_workflow_finishes(
            repo=repo,
            pr_number=pr_number,
            pr_url=pr_url,
            thread_id=thread_id,
            project_key=project_key,
            version=version,
            cut_keys=cut_keys,
            review_phase=review_phase,
        )

    posted = _marked_review_body(
        gh, owner=owner, repo_name=repo_name, pr_number=pr_number
    )
    autofix_count, minor_autofix_count = _pr_autofix_round_counts(
        gh, owner=owner, repo_name=repo_name, pr_number=pr_number
    )
    # Fail closed: never arm merge / auto-merge without a clean marked review
    # comment on the PR (Actions may still overwrite an in-memory clean result).
    if not posted:
        _post(
            thread_id,
            "⏳ Waiting for the Bigas review comment on the release PR before merge.",
            role="system",
            status="in_progress",
        )
        set_prepare_poll(thread_id, {
                "phase": "wait_merge",
                "repo": repo,
                "pr_number": pr_number,
                "pr_url": pr_url,
                "project_key": project_key,
                "version": version,
                "cut_keys": list(cut_keys or []),
                "review_phase": review_phase,
                # Merge is not armed yet. The poller must call back into
                # _merge_or_wait once the marked comment is ready.
                "auto_merge_armed": False,
                "started_at": datetime.now(timezone.utc).isoformat(),
            })
        return {"status": "polling", "deploy_poll_active": True, "pr_url": pr_url}
    if not review_is_ready_to_merge(
        posted,
        autofix_count=autofix_count,
        minor_autofix_count=minor_autofix_count,
    ):
        needs, reason = review_needs_autofix(
            posted,
            autofix_count=autofix_count,
            minor_autofix_count=minor_autofix_count,
        )
        if needs:
            _cancel_auto_merge_quiet(
                gh, owner=owner, repo_name=repo_name, pr_number=pr_number
            )
            return _launch_autofix_and_poll(
                repo=repo,
                pr_number=pr_number,
                pr_url=pr_url,
                review_body=posted,
                thread_id=thread_id,
                project_key=project_key,
                version=version,
                reason=reason,
                cut_keys=cut_keys,
            )
        _cancel_auto_merge_quiet(
            gh, owner=owner, repo_name=repo_name, pr_number=pr_number
        )
        _complete_pipeline_progress(thread_id)
        _post(
            thread_id,
            "Release PR review is not ready to merge "
            f"({reason}). Remaining comments need a human: {pr_url}",
        )
        return {
            "status": "failed",
            "summary": f"Release review not ready ({reason}).",
            "pr_url": pr_url,
        }

    try:
        gh.merge_pull_request(
            owner,
            repo_name,
            pr_number,
            merge_method="squash",
            commit_title=release_commit_title(version, list(cut_keys or []))
            if version
            else None,
        )
        _complete_pipeline_progress(thread_id)
        _post(thread_id, f"✅ Merged release PR: {pr_url}")
        return {
            "status": "merged",
            "repo": repo,
            "pr_url": pr_url,
            "ref": "main",
            "project_key": project_key,
            "version": version,
            "cut_keys": list(cut_keys or []),
        }
    except GitHubMergeNotReadyError:
        try:
            gh.enable_pull_request_auto_merge(
                owner, repo_name, pr_number, merge_method="squash"
            )
        except Exception as exc:
            logger.warning("Could not enable auto-merge on release PR: %s", exc)
        _post(
            thread_id,
            f"⏳ Waiting for required checks, then GitHub will merge {pr_url}",
            role="system",
            status="in_progress",
        )
        set_prepare_poll(thread_id, {
                "phase": "wait_merge",
                "repo": repo,
                "pr_number": pr_number,
                "pr_url": pr_url,
                "project_key": project_key,
                "version": version,
                "cut_keys": list(cut_keys or []),
                "review_phase": review_phase,
                "auto_merge_armed": True,
                "started_at": datetime.now(timezone.utc).isoformat(),
            })
        return {"status": "polling", "deploy_poll_active": True, "pr_url": pr_url}
    except GitHubPRCommentError as exc:
        _complete_pipeline_progress(thread_id)
        _post(thread_id, f"Could not merge the release PR: {exc}")
        return {"status": "failed", "summary": str(exc), "pr_url": pr_url}


def _launch_autofix_and_poll(
    *,
    repo: str,
    pr_number: int,
    pr_url: str,
    review_body: str,
    thread_id: Optional[str],
    project_key: str,
    version: str,
    reason: str,
    cut_keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    from bigas.resources.cto.autofix.service import AutofixError, AutofixService

    _post(
        thread_id,
        f"🔧 **Autofix:** {reason or 'review needs fixes'}. Launching a CTO fix agent…",
        role="system",
        status="in_progress",
    )
    try:
        launched = AutofixService().run(
            repo=repo, pr_number=pr_number, review_body=review_body
        )
    except AutofixError as exc:
        _complete_pipeline_progress(thread_id)
        _post(thread_id, f"Could not launch autofix: {exc}")
        return {"status": "failed", "summary": str(exc), "pr_url": pr_url}

    if launched.get("skipped") and launched.get("reason") == "pr_already_merged":
        needs, finding_reason = review_needs_autofix(review_body)
        if needs:
            return _fail_merged_with_open_findings(
                thread_id=thread_id,
                pr_url=pr_url,
                reason=finding_reason,
                project_key=project_key,
            )
        return review_and_merge_release_pr(
            repo=repo,
            pr_number=pr_number,
            thread_id=thread_id,
            project_key=project_key,
            version=version,
            phase="post_autofix",
            cut_keys=cut_keys,
        )
    if launched.get("skipped") and launched.get("review_clean"):
        return review_and_merge_release_pr(
            repo=repo,
            pr_number=pr_number,
            thread_id=thread_id,
            project_key=project_key,
            version=version,
            phase="post_autofix",
            cut_keys=cut_keys,
        )
    if launched.get("skipped") and not launched.get("launched"):
        _complete_pipeline_progress(thread_id)
        _post(
            thread_id,
            f"Autofix did not start ({launched.get('reason') or 'skipped'}). "
            f"Handle the release PR manually: {pr_url}",
        )
        return {"status": "failed", "summary": launched.get("reason") or "autofix skipped"}

    agent_url = (launched.get("agent_url") or "").strip()
    agent_id = (launched.get("agent_id") or "").strip()
    if not agent_url and agent_id:
        agent_url = f"https://cursor.com/agents/{agent_id}"
    _post(
        thread_id,
        "⏳ Autofix agent running"
        + (f": {agent_url}" if agent_url else ".")
        + " I'll continue when it's done.",
        role="system",
        status="in_progress",
    )
    set_prepare_poll(thread_id, {
            "phase": "autofix",
            "repo": repo,
            "pr_number": pr_number,
            "pr_url": pr_url,
            "project_key": project_key,
            "version": version,
            "cut_keys": list(cut_keys or []),
            "agent_id": agent_id,
            "agent_url": agent_url,
            "run_id": launched.get("run_id") or "",
            "started_at": datetime.now(timezone.utc).isoformat(),
        })
    return {"status": "polling", "deploy_poll_active": True, "pr_url": pr_url}


def poll_prepare_followup(
    thread_id: str, project_key: Optional[str] = None
) -> Dict[str, Any]:
    poll = pending_prepare_poll(thread_id, project_key)
    if not poll:
        return {"status": "complete", "active": False}

    from bigas.resources.devops.progress_messages import pipeline_project

    with pipeline_project(poll.get("project_key") or project_key):
        return _poll_prepare_followup_body(thread_id, poll)


def _poll_prepare_followup_body(thread_id: str, poll: Dict[str, Any]) -> Dict[str, Any]:
    started = poll.get("started_at") or datetime.now(timezone.utc).isoformat()
    try:
        started_dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
    except ValueError:
        started_dt = datetime.now(timezone.utc)
    phase = poll.get("phase") or "autofix"
    prep_key = poll.get("project_key")
    if datetime.now(timezone.utc) >= started_dt + timedelta(seconds=_POLL_TIMEOUT_SEC):
        clear_prepare_poll(thread_id, project_key=prep_key)
        _complete_pipeline_progress(thread_id, project_key=prep_key)
        if phase == "preparing":
            # The release PR does not exist yet, so don't suggest merging it.
            _post(
                thread_id,
                "⏳ Prepare timed out before the release PR was opened. "
                "Ask me to prepare deploy again.",
                project_key=prep_key,
            )
        elif phase == "pre_check":
            _post(
                thread_id,
                "⏳ Prepare timed out during the production pre-check. "
                "Ask me to prepare deploy again.",
                project_key=prep_key,
            )
        else:
            _post(
                thread_id,
                "⏳ Prepare timed out waiting for the release PR. "
                "Ask me to prepare deploy again, or merge the PR by hand.",
                project_key=prep_key,
            )
        return {"status": "complete", "active": False}
    # Early cockpit marker while the sync prepare request opens/reviews the PR,
    # or while continue_after_main_ready runs the production risk check.
    # No repo/PR yet (or PR already merged) — keep AI working + Ship "running".
    if phase in ("preparing", "pre_check"):
        if phase == "pre_check":
            resumed = _maybe_resume_orphaned_pre_check(thread_id, poll, started_dt)
            if resumed is not None:
                return resumed
        return {"status": "in_progress", "active": True}

    repo = poll.get("repo") or ""
    pr_number = int(poll.get("pr_number") or 0)
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not repo or not pr_number or "/" not in repo:
        clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
        return {"status": "complete", "active": False}

    from bigas.resources.cto.pr_review.github_client import GitHubPRCommentClient

    owner, repo_name = repo.split("/", 1)
    gh = GitHubPRCommentClient(token=token)
    pr = gh.get_pull_request(owner, repo_name, pr_number)
    pr_url = (poll.get("pr_url") or pr.get("html_url") or "").strip()
    if pr.get("merged"):
        posted = _marked_review_body(
            gh, owner=owner, repo_name=repo_name, pr_number=pr_number
        )
        # Round counts matter: leftover Minor is ready after two nits-only
        # rounds. Defaults of 0 would fail that merged release.
        needs, finding_reason = (False, "")
        if posted:
            autofix_count, minor_autofix_count = _pr_autofix_round_counts(
                gh, owner=owner, repo_name=repo_name, pr_number=pr_number
            )
            if not review_is_ready_to_merge(
                posted,
                autofix_count=autofix_count,
                minor_autofix_count=minor_autofix_count,
            ):
                needs, finding_reason = review_needs_autofix(
                    posted,
                    autofix_count=autofix_count,
                    minor_autofix_count=minor_autofix_count,
                )
        clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
        if needs:
            return _fail_merged_with_open_findings(
                thread_id=thread_id,
                pr_url=pr_url or f"https://github.com/{repo}/pull/{pr_number}",
                reason=finding_reason,
                project_key=poll.get("project_key"),
            )
        _post(thread_id, f"✅ Release PR merged: {pr_url or pr.get('html_url')}")
        return continue_after_main_ready(
            thread_id=thread_id,
            project_key=poll.get("project_key") or "",
            version=poll.get("version") or "",
            merge_status="merged",
        )

    if phase == "wait_merge":
        # Re-validate while GitHub auto-merge is armed: Actions may still be
        # reviewing or may overwrite a clean comment with Important findings.
        if _review_workflow_running(gh, owner, repo_name, pr_number):
            _cancel_auto_merge_quiet(
                gh, owner=owner, repo_name=repo_name, pr_number=pr_number
            )
            return _defer_until_review_workflow_finishes(
                repo=repo,
                pr_number=pr_number,
                pr_url=pr_url,
                thread_id=thread_id,
                project_key=poll.get("project_key") or "",
                version=poll.get("version") or "",
                cut_keys=list(poll.get("cut_keys") or []),
                review_phase=(poll.get("review_phase") or "initial").strip()
                or "initial",
            )
        posted = _marked_review_body(
            gh, owner=owner, repo_name=repo_name, pr_number=pr_number
        )
        if not posted:
            return {"status": "in_progress", "active": True}
        autofix_count, minor_autofix_count = _pr_autofix_round_counts(
            gh, owner=owner, repo_name=repo_name, pr_number=pr_number
        )
        if not review_is_ready_to_merge(
            posted,
            autofix_count=autofix_count,
            minor_autofix_count=minor_autofix_count,
        ):
            clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
            _cancel_auto_merge_quiet(
                gh, owner=owner, repo_name=repo_name, pr_number=pr_number
            )
            result = _continue_release_review_from_body(
                gh,
                review_body=posted,
                owner=owner,
                repo_name=repo_name,
                repo=repo,
                pr_number=pr_number,
                pr_url=pr_url,
                thread_id=thread_id,
                project_key=poll.get("project_key") or "",
                version=poll.get("version") or "",
                cut_keys=list(poll.get("cut_keys") or []),
            )
            return _prepare_result_to_poll(thread_id, result)
        # Armed auto-merge: GitHub merges when checks pass. If we only got
        # here because the review comment was missing, merge was never
        # requested — arm it now that the comment is ready.
        if not poll.get("auto_merge_armed") and not pr.get("auto_merge"):
            clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
            result = _merge_or_wait(
                gh,
                owner=owner,
                repo_name=repo_name,
                repo=repo,
                pr_number=pr_number,
                pr_url=pr_url,
                thread_id=thread_id,
                project_key=poll.get("project_key") or "",
                version=poll.get("version") or "",
                cut_keys=list(poll.get("cut_keys") or []),
                review_phase=(poll.get("review_phase") or "initial").strip()
                or "initial",
            )
            return _prepare_result_to_poll(thread_id, result)
        return {"status": "in_progress", "active": True}

    if phase == "wait_review_workflow":
        if _review_workflow_running(gh, owner, repo_name, pr_number):
            if datetime.now(timezone.utc) >= started_dt + timedelta(
                seconds=_POLL_TIMEOUT_SEC
            ):
                clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
                _complete_pipeline_progress(thread_id)
                _post(
                    thread_id,
                    "⏳ Timed out waiting for the Bigas review workflow on the release PR. "
                    "Ask me to prepare deploy again, or merge the PR by hand.",
                )
                return {"status": "complete", "active": False}
            return {"status": "in_progress", "active": True}
        clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
        resume_phase = (poll.get("review_phase") or "initial").strip() or "initial"
        result = review_and_merge_release_pr(
            repo=repo,
            pr_number=pr_number,
            thread_id=thread_id,
            project_key=poll.get("project_key") or "",
            version=poll.get("version") or "",
            phase=resume_phase,
            cut_keys=list(poll.get("cut_keys") or []),
        )
        result.setdefault("project_key", poll.get("project_key") or "")
        result.setdefault("version", poll.get("version") or "")
        return _prepare_result_to_poll(thread_id, result)

    if phase == "wait_actions_review":
        from bigas.resources.cto.pr_review.github_client import BIGAS_REVIEW_MARKER

        actions_started = poll.get("started_at") or started
        try:
            actions_started_dt = datetime.fromisoformat(
                actions_started.replace("Z", "+00:00")
            )
        except ValueError:
            actions_started_dt = started_dt
        if datetime.now(timezone.utc) >= actions_started_dt + timedelta(
            seconds=_ACTIONS_REVIEW_WAIT_SEC
        ):
            nit_reason = (poll.get("nit_only_reason") or "").strip()
            if not nit_reason:
                nit_reason = "only non-blocking / nit suggestions"
            clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
            _complete_pipeline_progress(thread_id)
            _post(
                thread_id,
                "Timed out waiting for GitHub Actions to refresh the Bigas review comment "
                f"({_ACTIONS_REVIEW_WAIT_SEC}s). Release PR review is not ready to merge "
                f"({nit_reason}). Remaining comments need a human: {poll.get('pr_url')}",
            )
            return {"status": "complete", "active": False}

        state = _poll_actions_review_comment(
            gh,
            owner=owner,
            repo_name=repo_name,
            pr_number=pr_number,
            marker=BIGAS_REVIEW_MARKER,
            initial_body=(poll.get("initial_review_body") or ""),
        )
        if state.ready and state.body:
            clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
            result = _merge_or_wait(
                gh,
                owner=owner,
                repo_name=repo_name,
                repo=repo,
                pr_number=pr_number,
                pr_url=(poll.get("pr_url") or "").strip(),
                thread_id=thread_id,
                project_key=poll.get("project_key") or "",
                version=poll.get("version") or "",
                cut_keys=list(poll.get("cut_keys") or []),
            )
            return _prepare_result_to_poll(thread_id, result)
        if state.actions_refreshed and state.body:
            clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
            result = _continue_release_review_from_body(
                gh,
                review_body=state.body,
                owner=owner,
                repo_name=repo_name,
                repo=repo,
                pr_number=pr_number,
                pr_url=(poll.get("pr_url") or "").strip(),
                thread_id=thread_id,
                project_key=poll.get("project_key") or "",
                version=poll.get("version") or "",
                cut_keys=list(poll.get("cut_keys") or []),
            )
            return _prepare_result_to_poll(thread_id, result)
        return {"status": "in_progress", "active": True}

    if phase == "autofix":
        agent_id = (poll.get("agent_id") or "").strip()
        if agent_id:
            from bigas.resources.cto.autofix.service import AutofixError, AutofixService

            try:
                status = AutofixService().poll_status(
                    agent_id=agent_id, run_id=poll.get("run_id") or None
                )
            except AutofixError as exc:
                logger.warning("Prepare autofix poll failed: %s", exc)
                return {"status": "in_progress", "active": True}
            if not status.get("done"):
                return {"status": "in_progress", "active": True}
            if not status.get("ok"):
                clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
                _complete_pipeline_progress(thread_id)
                _post(
                    thread_id,
                    f"Autofix failed ({status.get('status') or 'UNKNOWN'}). "
                    f"Release PR: {poll.get('pr_url')}",
                )
                return {"status": "complete", "active": False}
        clear_prepare_poll(thread_id, project_key=poll.get("project_key"))
        result = review_and_merge_release_pr(
            repo=repo,
            pr_number=pr_number,
            thread_id=thread_id,
            project_key=poll.get("project_key") or "",
            version=poll.get("version") or "",
            phase="post_autofix",
            cut_keys=list(poll.get("cut_keys") or []),
        )
        result.setdefault("project_key", poll.get("project_key") or "")
        result.setdefault("version", poll.get("version") or "")
        return _prepare_result_to_poll(thread_id, result)

    return {"status": "in_progress", "active": True}


def _prepare_result_to_poll(thread_id: str, result: Dict[str, Any]) -> Dict[str, Any]:
    if result.get("status") == "merged":
        return continue_after_main_ready(
            thread_id=thread_id,
            project_key=result.get("project_key") or "",
            version=result.get("version") or "",
            merge_status="merged",
        )
    if result.get("status") == "polling":
        return {"status": "in_progress", "active": True}
    return {"status": "complete", "active": False}


def _parse_poll_datetime(raw: Any) -> Optional[datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _pre_check_resume_lock(thread_id: str, project_key: str) -> threading.Lock:
    key = f"{thread_id}:{normalize_project_key(project_key)}"
    with _pre_check_resume_locks_guard:
        lock = _pre_check_resume_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _pre_check_resume_locks[key] = lock
        return lock


def _touch_pre_check_running(
    thread_id: Optional[str], project_key: Optional[str]
) -> None:
    """Refresh the live pre-check stamp so polls do not start a second risk run."""
    if not thread_id or not project_key:
        return
    existing = pending_prepare_poll(thread_id, project_key)
    if not existing or (existing.get("phase") or "") != "pre_check":
        return
    set_prepare_poll(
        thread_id,
        {
            **existing,
            "pre_check_running_at": datetime.now(timezone.utc).isoformat(),
        },
    )


def _maybe_resume_orphaned_pre_check(
    thread_id: str, poll: Dict[str, Any], started_dt: datetime
) -> Optional[Dict[str, Any]]:
    """Resume a crashed pre_check once, without overlapping a live risk check."""
    now = datetime.now(timezone.utc)
    age_sec = (now - started_dt).total_seconds()
    if age_sec < _PRE_CHECK_RESUME_AFTER_SEC:
        return None
    running_dt = _parse_poll_datetime(poll.get("pre_check_running_at"))
    if running_dt and (now - running_dt).total_seconds() < _PRE_CHECK_RUNNING_STALE_SEC:
        return None
    resume_count = int(poll.get("pre_check_resume_count") or 0)
    if resume_count >= _PRE_CHECK_RESUME_MAX:
        return None
    project_key = poll.get("project_key") or ""
    lock = _pre_check_resume_lock(thread_id, project_key)
    if not lock.acquire(blocking=False):
        return None
    try:
        current = pending_prepare_poll(thread_id, project_key) or poll
        if (current.get("phase") or "") != "pre_check":
            return None
        current_running = _parse_poll_datetime(current.get("pre_check_running_at"))
        now = datetime.now(timezone.utc)
        if (
            current_running
            and (now - current_running).total_seconds() < _PRE_CHECK_RUNNING_STALE_SEC
        ):
            return None
        resume_count = int(current.get("pre_check_resume_count") or 0)
        if resume_count >= _PRE_CHECK_RESUME_MAX:
            return None
        stamped = now.isoformat()
        set_prepare_poll(
            thread_id,
            {
                **current,
                "phase": "pre_check",
                "started_at": stamped,
                "pre_check_running_at": stamped,
                "pre_check_resume_count": resume_count + 1,
            },
        )
        try:
            result = continue_after_main_ready(
                thread_id=thread_id,
                project_key=current.get("project_key") or project_key,
                version=current.get("version") or "",
                merge_status=(current.get("merge_status") or "merged"),
            )
        except Exception:
            logger.exception("Could not resume orphaned prepare pre-check")
            return {"status": "in_progress", "active": True}
        return _prepare_result_to_poll(thread_id, result)
    finally:
        lock.release()


def _keep_prepare_poll_for_pre_check(
    thread_id: Optional[str], *, project_key: str, version: str
) -> None:
    """Keep ``deploy_poll_active`` true through the production risk check.

    Clearing the prepare poll before the yes-prompt made the cockpit drawer flip
    to Finished while chat was still risk-checking, so Deploy never appeared.
    """
    if not thread_id:
        return
    existing = pending_prepare_poll(thread_id, project_key) or {}
    now = datetime.now(timezone.utc).isoformat()
    set_prepare_poll(
        thread_id,
        {
            **existing,
            "phase": "pre_check",
            "project_key": project_key,
            "version": version,
            # Fresh clock so a long release-PR wait does not instantly time out.
            "started_at": now,
            "pre_check_running_at": now,
        },
    )


def continue_after_main_ready(
    *,
    thread_id: Optional[str],
    project_key: str,
    version: str,
    merge_status: str = "merged",
) -> Dict[str, Any]:
    """Risk check + feature report, then confirm or stop if main is empty."""
    key = normalize_project_key(project_key)
    # Release PR wait is done (or skipped). Keep the prepare poll in ``pre_check``
    # until this function returns, so cockpit keeps polling through the risk
    # check. A release-lock error still finishes the pre-check. Detached
    # callers pass thread_id=None.
    try:
        ver = normalize_version_name(version)
    except SemverError as exc:
        if thread_id:
            clear_prepare_poll(thread_id, project_key=key)
        _complete_pipeline_progress(thread_id)
        _post(thread_id, str(exc))
        return {"status": "complete", "summary": str(exc)}

    try:
        _keep_prepare_poll_for_pre_check(thread_id, project_key=key, version=ver)
        try:
            from bigas.tickets.releases import ReleaseError, lock_release_for_new_prs

            # Soft lock usually happened at prepare start; this pass adds the GitHub
            # ruleset once the cut is on main (idempotent for pr_locked).
            locked = lock_release_for_new_prs(key, ver)
            if not locked.get("already_locked") and not locked.get("already_released"):
                nxt = locked.get("next_version")
                extra = f" New PRs should target **{nxt}**." if nxt else ""
                _post(
                    thread_id,
                    f"🔒 **{key} {ver}** is on `main`. Locked this cut for new PRs.{extra}",
                )
        except ReleaseError as exc:
            _post(
                thread_id,
                f"Cut is on `main`, but I could not lock {key} {ver} for new PRs: {exc}",
            )
        except Exception:
            logger.exception("Could not lock %s %s for new PRs after merge", key, ver)
            _post(
                thread_id,
                f"Cut is on `main`, but I could not lock {key} {ver} for new PRs.",
            )

        try:
            promoted = promote_open_tickets_present_in_git(key, ver)
        except Exception:
            logger.exception("Could not promote shipped tickets on %s %s", key, ver)
            promoted = []
        if promoted:
            labels = ", ".join(
                f"**{ticket.get('key')}**" for ticket in promoted if ticket.get("key")
            )
            _post(
                thread_id,
                f"Moved {labels} to Final approval. "
                f"Their commits are already in **{ver}**, so they stay in this release.",
            )

        report, in_cut, open_tickets = format_version_ticket_report(key, ver)
        _touch_pre_check_running(thread_id, key)
        _post(thread_id, report)
        try:
            repo = _project_repo(key)
            _feature, production = _branch_pair(key, repo, ver)
            ship_ref = (production or "").strip() or "main"
        except Exception:
            logger.warning(
                "Could not resolve production branch for %s; falling back to main",
                key,
                exc_info=True,
            )
            ship_ref = "main"
        git = reconcile_release_with_git(
            project_key=key, version=ver, in_cut=in_cut, head_ref=ship_ref
        )
        if git.get("text"):
            _post(thread_id, git["text"])

        _post(
            thread_id,
            "🔎 **Pre-check:** comparing the code about to ship against what's running in prod…",
            role="system",
            status="in_progress",
        )
        _touch_pre_check_running(thread_id, key)
        try:
            risk = check_deployment_risk(project_key=key, head_ref=ship_ref)
        except DevOpsError as exc:
            _complete_pipeline_progress(thread_id)
            _post(thread_id, f"Pre-check failed: {exc}")
            return {"status": "complete", "summary": str(exc)}
        except Exception as exc:
            logger.exception("Prepare pre-check failed")
            _complete_pipeline_progress(thread_id)
            _post(thread_id, f"Pre-check failed: {exc}")
            return {"status": "complete", "summary": str(exc)}

        from bigas.resources.devops.pipeline import _format_risk_for_chat

        files_changed = risk.get("total_files_changed")
        # A failed compare stores 0 because the diff was never computed. Passing
        # that int makes the ship report say "0 file(s) changed" next to the
        # "could not diff" warning.
        if risk.get("compare_failed") or not isinstance(files_changed, int):
            files_changed = None
        _post(
            thread_id,
            format_main_ship_report(
                commits=list(git.get("commits") or []),
                compared=list(git.get("compared") or []),
                files_changed=files_changed,
                branch=ship_ref,
            ),
        )
        _touch_pre_check_running(thread_id, key)
        _post(thread_id, _format_risk_for_chat(risk))
        risk_level = (risk.get("risk_level") or "low").lower()
        _complete_pipeline_progress(thread_id)

        missing = git.get("missing_from_git") or []
        extra = git.get("extra_commits") or []
        shipping_commits = list(git.get("commits") or [])
        skipped_merge = (merge_status or "") == "already_on_main"
        if skipped_merge and missing and not shipping_commits:
            _post(
                thread_id,
                "I did not merge a feature branch onto `main`, and "
                f"**{len(missing)} cut ticket(s)** are not on `main`. "
                "I will not ask to deploy. Land the cut on `main` (or ask me to "
                "prepare again) once the code is there.",
            )
            return {
                "status": "complete",
                "summary": "Cut tickets are not on main; deploy skipped.",
            }

        release_pr_number = None
        if thread_id:
            prep_poll = pending_prepare_poll(thread_id, key)
            if prep_poll:
                raw_pr = prep_poll.get("pr_number")
                if raw_pr:
                    release_pr_number = int(raw_pr)
        pending = {
            "kind": "prepare",
            "project_key": key,
            "version": ver,
            "risk_level": risk_level,
            "repo": risk.get("repo"),
            "head_ref": risk.get("head_ref") or ship_ref,
            "release_pr_number": release_pr_number,
            "risk": risk,
            "open_ticket_keys": [t.get("key") for t in open_tickets if t.get("key")],
            "missing_from_git": [t.get("key") for t in missing if t.get("key")],
            "extra_commit_count": len(extra),
            "site_urls": risk.get("site_urls") or [],
        }
        from bigas.resources.devops.pipeline import (
            _all_pendings,
            _set_pending,
            risk_confirm_clause,
        )

        _set_pending(thread_id, pending)
        other = [k for k in _all_pendings(thread_id) if k != key]
        yes_hint = f"**yes {key}**" if other else "**yes**"
        no_hint = f"**no {key}**" if other else "**no**"
        reasons = []
        # An AI rationale is a full sentence. Keep it out of the "and" join so the
        # next reason does not continue that sentence.
        risk_sentence = ""
        if risk_level in ("high", "medium"):
            clause = risk_confirm_clause(risk)
            if (risk.get("risk_rationale") or "").strip().rstrip("."):
                risk_sentence = f"risk level is **{risk_level}**{clause}"
            else:
                reasons.append(f"risk level is **{risk_level}**{clause}")
        if open_tickets:
            reasons.append(f"**{len(open_tickets)} open ticket(s)** would be left out")
        if missing:
            reasons.append(f"**{len(missing)} cut ticket(s)** were not found in git")
        if extra:
            reasons.append(
                f"**{len(extra)} commit(s)** would ship without a ticket on {ver}"
            )
        if risk_sentence or reasons:
            body = []
            if risk_sentence:
                body.append(risk_sentence + ".")
            if reasons:
                body.append(" and ".join(reasons) + ".")
            prompt = (
                "Prepare is ready, but "
                + " ".join(body)
                + f" Reply {yes_hint} to deploy `main`, or {no_hint} to cancel."
            )
        else:
            prompt = (
                "Risk is **low**, the cut matches git, and there are no leftover open tickets. "
                f"Reply {yes_hint} to deploy `main`, or {no_hint} to cancel."
            )
        _post(thread_id, prompt)
        return {"status": "complete", "summary": risk.get("summary") or ""}
    finally:
        # Armed above for the whole pre-check. Every exit drops it, including
        # a later step that raises, so pre_check cannot sit until the poll timeout.
        clear_prepare_poll(thread_id, project_key=key)


def run_prepare_deploy(
    *,
    thread_id: Optional[str],
    user_message: str,
    project_key: Optional[str] = None,
    version: Optional[str] = None,
) -> Dict[str, Any]:
    parsed = parse_prepare_command(user_message)
    key = normalize_project_key(project_key or parsed.get("project_key"))
    ver = (version or parsed.get("version") or "").strip()
    if ver:
        try:
            ver = normalize_version_name(ver)
        except SemverError as exc:
            _complete_pipeline_progress(thread_id, project_key=key or None)
            _post(thread_id, str(exc), project_key=key or None)
            return {"status": "complete", "summary": str(exc)}

    if not key:
        keys = ", ".join(jira_project_keys() or ["ACME", "BIG"])
        _complete_pipeline_progress(thread_id)
        _post(
            thread_id,
            f"Which project should I prepare? Use **prepare deploy PROJECT VERSION** "
            f"(e.g. `prepare deploy ACME 0.1.0`). Known projects: {keys}.",
        )
        return {"status": "complete", "summary": "Project not specified."}
    if not ver:
        _complete_pipeline_progress(thread_id, project_key=key)
        _post(
            thread_id,
            f"Which release of **{key}**? Use **prepare deploy {key} 0.1.0** "
            "(semver X.Y.Z).",
            project_key=key,
        )
        return {"status": "complete", "summary": "Version not specified."}

    from bigas.tickets.release_store import get_release_store

    if not get_release_store().get_release_by_name(key, ver):
        _complete_pipeline_progress(thread_id, project_key=key)
        _post(
            thread_id,
            f"No board release **{ver}** for {key}. Create it on `/board` → Releases first.",
            project_key=key,
        )
        return {"status": "complete", "summary": f"Release {ver} not found."}

    from bigas.resources.devops.progress_messages import pipeline_project

    with pipeline_project(key):
        return _run_prepare_deploy_body(
            thread_id=thread_id, key=key, ver=ver, user_message=user_message
        )


def _run_prepare_deploy_body(
    *,
    thread_id: Optional[str],
    key: str,
    ver: str,
    user_message: str,
) -> Dict[str, Any]:
    from bigas.resources.devops.pipeline import _set_pending

    _set_pending(thread_id, None, project_key=key)
    clear_prepare_state(thread_id, project_key=key)
    # Visible in AI working / Ship as soon as prepare starts — before the
    # release PR reaches an async wait phase (review workflow, autofix, merge).
    set_prepare_poll(
        thread_id,
        {
            "phase": "preparing",
            "project_key": key,
            "version": ver,
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )

    # Soft-lock as soon as prepare starts so new tickets cannot join this cut
    # while the release PR is under review. GitHub ruleset waits until main.
    try:
        from bigas.tickets.releases import ReleaseError, lock_release_for_new_prs

        locked = lock_release_for_new_prs(key, ver, lock_github=False)
        if not locked.get("already_locked") and not locked.get("already_released"):
            nxt = locked.get("next_version")
            extra = f" New PRs should target **{nxt}**." if nxt else ""
            _post(
                thread_id,
                f"🔒 **{key} {ver}** locked for new PRs (prepare started). "
                f"Only review fixes for tickets already in this cut."
                f"{extra}",
            )
    except ReleaseError as exc:
        _post(
            thread_id,
            f"Could not lock {key} {ver} for new PRs before prepare: {exc}",
        )
    except Exception:
        logger.exception("Could not soft-lock %s %s at prepare start", key, ver)
        _post(
            thread_id,
            f"Could not lock {key} {ver} for new PRs before prepare.",
        )

    _post(
        thread_id,
        f"📦 **Prepare {brand_name(key) or key} {ver}:** "
        "getting this cut onto `main`, then I'll risk-check and report.",
        role="system",
        status="in_progress",
    )
    try:
        merge = ensure_release_on_main(
            project_key=key, version=ver, thread_id=thread_id
        )
    except DevOpsError as exc:
        clear_prepare_poll(thread_id, project_key=key)
        _complete_pipeline_progress(thread_id)
        _post(thread_id, f"Could not get {ver} onto main: {exc}")
        return {"status": "complete", "summary": str(exc)}
    except Exception as exc:
        logger.exception("ensure_release_on_main failed")
        clear_prepare_poll(thread_id, project_key=key)
        _complete_pipeline_progress(thread_id)
        _post(thread_id, f"Could not get {ver} onto main: {exc}")
        return {"status": "complete", "summary": str(exc)}

    if merge.get("status") == "polling":
        return {
            "status": "in_progress",
            "summary": "Waiting for release PR review/merge.",
            "deploy_poll_active": True,
        }
    if merge.get("status") == "failed":
        clear_prepare_poll(thread_id, project_key=key)
        return {"status": "complete", "summary": merge.get("summary") or "Prepare failed."}

    return continue_after_main_ready(
        thread_id=thread_id,
        project_key=key,
        version=ver,
        merge_status=str(merge.get("status") or "merged"),
    )


def finalize_versioned_deploy(thread_id: str, poll: Dict[str, Any]) -> None:
    """Close the board release, post notes, and ask about social drafts."""
    from bigas.tickets.releases import ReleaseError, close_release

    key = (poll.get("project_key") or "").strip().upper()
    version = (poll.get("release_version") or "").strip()
    if not key or not version:
        return
    try:
        closed = close_release(
            key,
            version,
            target_ref=poll.get("ref") or "main",
            create_github=True,
            create_next_if_missing=False,
        )
    except ReleaseError as exc:
        _post(thread_id, f"Deploy succeeded, but I could not close {key} {version}: {exc}")
        return

    if closed.get("already_released"):
        _post(thread_id, f"**{key} {version}** was already marked released.")
    else:
        moved = closed.get("moved") or []
        nxt = closed.get("next_version")
        gh = (closed.get("github_release") or {}).get("html_url") or ""
        extra = ""
        if moved and nxt:
            extra = f" {len(moved)} open ticket(s) moved to {nxt}."
        elif moved:
            extra = f" {len(moved)} open ticket(s) had their version cleared."
        if gh:
            extra += f" GitHub: {gh}"
        _post(thread_id, f"**{key} {version} released.**{extra}")

    try:
        from bigas.resources.product.release_branches import rebase_newer_release_branches

        rebase_newer_release_branches(
            project_key=key,
            shipped_version=version,
            thread_id=thread_id,
        )
    except Exception:
        logger.exception("Rebase of newer release branches after %s %s failed", key, version)

    notes: Dict[str, Any] = {}
    try:
        from bigas.resources.product.create_release_notes.service import (
            CreateReleaseNotesService,
        )

        notes = CreateReleaseNotesService().create(
            fix_version=version,
            project_keys=[key],
        )
    except Exception as exc:
        logger.exception("Release notes after prepare-deploy failed")
        _post(thread_id, f"Could not draft release notes ({exc}).")
        return

    markdown = (notes.get("customer_markdown") or "").strip()
    title = notes.get("release_title") or f"Release {version}"
    if markdown:
        _post(thread_id, f"**{title}**\n\n{markdown}")
    social = notes.get("social") or {}
    _thread_set(
        thread_id,
        pending_release_notes={
            "project_key": key,
            "version": version,
            "social": {
                "x": (social.get("x") or "").strip(),
                "linkedin": (social.get("linkedin") or "").strip(),
                "facebook": (social.get("facebook") or "").strip(),
                "instagram": (social.get("instagram") or "").strip(),
            },
            "blog_markdown": (notes.get("blog_markdown") or "").strip(),
        },
    )
    _post(
        thread_id,
        f"Want blog / social drafts for **{key} {version}**? Reply **yes** for an X "
        "Approve/Decline draft (other channels as copy only), or **no** to skip.",
    )


def handle_release_notes_reply(
    *,
    thread_id: Optional[str],
    user_message: str,
) -> Dict[str, Any]:
    from bigas.resources.devops.pipeline import is_cancel, is_confirm

    pending = pending_release_notes(thread_id)
    if not pending:
        return {"status": "complete", "summary": "No pending release drafts."}

    if is_cancel(user_message):
        _thread_set(thread_id, pending_release_notes=None)
        _post(thread_id, "Skipped blog / social drafts.")
        return {"status": "complete", "summary": "Skipped social drafts."}

    if not is_confirm(user_message):
        return {"status": "complete", "summary": ""}

    _thread_set(thread_id, pending_release_notes=None)
    social = pending.get("social") or {}
    x_text = (social.get("x") or "").strip()
    other_lines = []
    for label, key in (
        ("LinkedIn", "linkedin"),
        ("Facebook", "facebook"),
        ("Instagram", "instagram"),
    ):
        text = (social.get(key) or "").strip()
        if text:
            other_lines.append(f"**{label}** (copy only)\n{text}")
    blog = (pending.get("blog_markdown") or "").strip()
    if blog:
        other_lines.append(f"**Blog draft** (copy only)\n{blog}")

    if x_text:
        try:
            from bigas.resources.product.x_posts.service import (
                XPostsService,
                format_discord_message,
            )

            result = XPostsService().generate(
                project_keys=[pending.get("project_key")],
                tweets=[x_text],
            )
            _post(thread_id, format_discord_message(result))
        except Exception as exc:
            logger.exception("X draft from release notes failed")
            _post(
                thread_id,
                f"Could not store an X Approve/Decline draft ({exc}). X copy:\n\n{x_text}",
            )
    else:
        _post(thread_id, "No X copy came back from the release notes.")

    if other_lines:
        _post(thread_id, "\n\n".join(other_lines))
    return {"status": "complete", "summary": "Release drafts ready."}


def list_shortcut_projects() -> List[Dict[str, str]]:
    from bigas.portfolio import brand_name, jira_project_keys, project_name_map
    from bigas.resources.devops.config import resolve_deploy_target

    keys = jira_project_keys() or list(project_name_map().keys())

    return [
        {"key": key, "name": brand_name(key)}
        for key in keys
        if resolve_deploy_target(project_key=key)
    ]
