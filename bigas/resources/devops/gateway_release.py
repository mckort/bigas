"""Versioned prepare-deploy MCP helpers for outside agents (gateway Operate only)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from bigas.portfolio import normalize_project_key
from bigas.resources.devops.pipeline import _format_risk_for_chat, _all_pendings
from bigas.resources.devops.service import DevOpsError
from bigas.tickets.releases import default_fix_version, list_releases
from bigas.tickets.semver import SemverError, normalize_version_name


class GatewayReleaseError(DevOpsError):
    pass


def gateway_thread_id(agent_id: str) -> str:
    aid = (agent_id or "").strip()
    if not aid:
        raise GatewayReleaseError("agent_id is required for gateway release state.")
    return f"gateway-release:{aid}"


def _ensure_thread(agent_id: str) -> str:
    from bigas.chat.db import get_chat_store

    thread_id = gateway_thread_id(agent_id)
    store = get_chat_store()
    ensure = getattr(store, "ensure_thread", None)
    if callable(ensure):
        ensure(thread_id, user_id="gateway", agent_id=agent_id)
    elif not store.get_thread(thread_id):
        raise GatewayReleaseError("Could not persist gateway release state.")
    return thread_id


def resolve_prepare_version(project_key: str, version: Optional[str] = None) -> str:
    key = normalize_project_key(project_key)
    if not key:
        raise GatewayReleaseError("project_key is required.")
    raw = (version or "").strip()
    if raw:
        try:
            return normalize_version_name(raw)
        except SemverError as exc:
            raise GatewayReleaseError(str(exc)) from exc
    ver = (default_fix_version(key) or "").strip()
    if not ver:
        raise GatewayReleaseError(
            f"No default release version for {key}. Pass version (semver X.Y.Z) or create a release on /board."
        )
    return ver


def _version_from_poll(poll: Dict[str, Any], fallback: str) -> str:
    raw = poll.get("version")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return fallback


def _pending_risk(pending: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not pending:
        return None
    risk = pending.get("risk") if isinstance(pending.get("risk"), dict) else None
    if risk:
        return risk
    return None


def _awaiting_confirm_response(pending: Dict[str, Any], summary: str) -> Dict[str, Any]:
    risk = _pending_risk(pending) or {}
    if not risk:
        raise GatewayReleaseError("Prepare finished but risk report is missing.")
    out = _risk_response(risk, pending)
    out["status"] = "awaiting_confirm"
    out["summary"] = (summary or "").strip() or out.get("diff_summary") or ""
    return out


def _risk_response(risk: Dict[str, Any], pending: Dict[str, Any]) -> Dict[str, Any]:
    report = _format_risk_for_chat(risk)
    files_changed = risk.get("total_files_changed")
    if risk.get("compare_failed") or not isinstance(files_changed, int):
        files_changed = None
    level = (risk.get("risk_level") or "low").lower()
    out: Dict[str, Any] = {
        "status": "ready",
        "project_key": pending.get("project_key"),
        "version": pending.get("version"),
        "release_pr_number": pending.get("release_pr_number"),
        "risk_level": level,
        "diff_summary": risk.get("summary") or "",
        "breaking_changes": risk.get("findings") or {},
        "file_changes_count": files_changed,
        "risk_report": report,
        "head_ref": risk.get("head_ref") or pending.get("head_ref"),
        "repo": risk.get("repo") or pending.get("repo"),
    }
    if level == "low":
        out["recommended_action"] = "confirm_deploy"
    return out


def _pending_for_project(
    thread_id: str, project_key: str, release_pr_number: Optional[int] = None
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    key = normalize_project_key(project_key)
    pendings = _all_pendings(thread_id)
    if not pendings:
        return None, "No prepared deploy is waiting for this agent. Run prepare_deploy first."
    candidates: List[Dict[str, Any]] = []
    for pk, payload in pendings.items():
        if key and pk != key:
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("kind") != "prepare":
            continue
        candidates.append(payload)
    if release_pr_number is not None:
        wanted = int(release_pr_number)
        matched = [
            p for p in candidates if int(p.get("release_pr_number") or 0) == wanted
        ]
        if not matched:
            return None, f"No prepared deploy for release PR #{wanted}."
        if len(matched) > 1:
            return None, f"Multiple prepared deploys match PR #{wanted}; narrow by project_key."
        return matched[0], None
    if not candidates:
        return None, f"No prepared deploy for {key or 'this project'}."
    if len(candidates) > 1:
        nums = sorted(
            {int(p.get("release_pr_number") or 0) for p in candidates if p.get("release_pr_number")}
        )
        hint = ", ".join(f"#{n}" for n in nums if n) or "multiple projects"
        return None, f"Several prepared deploys are open ({hint}). Pass release_pr_number."
    return candidates[0], None


def _gateway_advance_prepare(thread_id: str, project_key: str) -> Dict[str, Any]:
    """Tick async prepare work (release PR review, merge, risk check)."""
    from bigas.resources.devops.prepare import pending_prepare_poll, poll_prepare_followup

    if not pending_prepare_poll(thread_id, project_key):
        return {}
    return poll_prepare_followup(thread_id, project_key=project_key) or {}


def _persist_gateway_prepare_placeholder(
    thread_id: str,
    *,
    project_key: str,
    version: str,
    poll: Optional[Dict[str, Any]] = None,
    release_pr_number: Optional[int] = None,
) -> None:
    """Keep gateway-visible prepare state while async prepare runs (BIG-379)."""
    from bigas.resources.devops.pipeline import _pending, _set_pending

    existing = _pending(thread_id, project_key)
    if existing and _pending_risk(existing):
        return
    poll = poll or {}
    poll_pr = _optional_pr_number(poll.get("pr_number"))
    existing_pr = _optional_pr_number((existing or {}).get("release_pr_number"))
    # Prefer the in-flight poll, then an already stored PR, then the caller.
    # A missing poll must not wipe a previously stored release_pr_number.
    pr_num: Optional[int]
    if poll_pr:
        pr_num = poll_pr
    elif existing_pr:
        pr_num = existing_pr
    else:
        pr_num = _optional_pr_number(release_pr_number)
    ver = (poll.get("version") or version or "").strip() or version
    payload: Dict[str, Any] = {
        "kind": "prepare",
        "project_key": project_key,
        "version": ver,
        "release_pr_number": pr_num,
        "head_ref": poll.get("base_branch") or (existing or {}).get("head_ref") or "main",
        "gateway_preparing": True,
    }
    if existing and existing.get("kind") == "prepare":
        payload = {**existing, **payload}
        if pr_num is None and existing_pr:
            payload["release_pr_number"] = existing_pr
    _set_pending(thread_id, payload)


def _optional_pr_number(raw: Any) -> Optional[int]:
    if raw in (None, ""):
        return None
    try:
        num = int(raw)
    except (TypeError, ValueError):
        return None
    return num or None


def _clear_gateway_prepare_placeholder(thread_id: str, project_key: str) -> None:
    from bigas.resources.devops.pipeline import _pending, _set_pending

    existing = _pending(thread_id, project_key)
    if existing and existing.get("gateway_preparing") and not _pending_risk(existing):
        _set_pending(thread_id, None, project_key=project_key)


def _poll_pr_mismatch(
    poll: Dict[str, Any], release_pr_number: Optional[int]
) -> bool:
    if release_pr_number is None:
        return False
    poll_pr = _optional_pr_number(poll.get("pr_number"))
    return bool(poll_pr and poll_pr != int(release_pr_number))


def _in_progress_prepare_response(
    *,
    project_key: str,
    version: str,
    poll: Dict[str, Any],
    summary: str,
    step: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    pr_url = poll.get("pr_url") or (step or {}).get("pr_url") or ""
    return {
        "status": "in_progress",
        "summary": summary,
        "release_pr_number": poll.get("pr_number"),
        "pr_url": pr_url,
        "head_branch": poll.get("head_branch"),
        "base_branch": poll.get("base_branch") or "main",
        "project_key": project_key,
        "version": _version_from_poll(poll, version),
    }


def _pending_risk_not_ready_response(
    pending: Dict[str, Any],
    *,
    summary: str,
    poll: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    poll = poll or {}
    out: Dict[str, Any] = {
        "status": "pending",
        "summary": summary,
        "project_key": pending.get("project_key"),
        "version": pending.get("version"),
        "release_pr_number": pending.get("release_pr_number") or poll.get("pr_number"),
    }
    if poll.get("pr_url"):
        out["pr_url"] = poll.get("pr_url")
    return out


def _open_release_prs(
    project_key: str, version: str
) -> List[Dict[str, Any]]:
    from bigas.resources.devops.prepare import _branch_pair, _project_repo
    from bigas.resources.devops.prepare import _github_client

    repo = _project_repo(project_key)
    feature, production = _branch_pair(project_key, repo, version)
    owner, name = repo.split("/", 1)
    client = _github_client()
    pr = client.find_open_pull_request(owner, name, head=feature, base=production)
    if not pr:
        return []
    return [pr]


def gateway_prepare_deploy(
    *,
    agent_id: str,
    project_key: str,
    version: Optional[str] = None,
) -> Dict[str, Any]:
    key = normalize_project_key(project_key)
    ver = resolve_prepare_version(key, version)
    thread_id = _ensure_thread(agent_id)
    from bigas.resources.devops.prepare import (
        pending_prepare_poll,
        poll_prepare_followup,
        run_prepare_deploy,
    )

    poll = pending_prepare_poll(thread_id, key)
    if poll:
        step = poll_prepare_followup(thread_id, project_key=key) or {}
        if step.get("active") or step.get("deploy_poll_active"):
            current = pending_prepare_poll(thread_id, key) or poll
            _persist_gateway_prepare_placeholder(
                thread_id, project_key=key, version=ver, poll=current
            )
            return _in_progress_prepare_response(
                project_key=key,
                version=_version_from_poll(poll, ver),
                poll=current,
                summary="Prepare deploy is still running (release PR review or merge).",
                step=step,
            )
        # A finished follow-up already stored the confirm, or it failed.
        # Return that result so a second prepare cannot clear release_pr_number.
        pending, pending_err = _pending_for_project(thread_id, key)
        if pending and _pending_risk(pending):
            return _awaiting_confirm_response(pending, str(step.get("summary") or ""))
        if pending:
            _clear_gateway_prepare_placeholder(thread_id, key)
        summary = str(step.get("summary") or "").strip()
        if not summary and pending_err and "Several prepared" in pending_err:
            summary = pending_err
        raise GatewayReleaseError(
            summary or "Prepare deploy stopped before a risk report was ready."
        )
    user_message = f"prepare deploy {key} {ver}"
    result = run_prepare_deploy(
        thread_id=thread_id,
        user_message=user_message,
        project_key=key,
        version=ver,
    )
    poll = pending_prepare_poll(thread_id, key)
    if poll or result.get("deploy_poll_active"):
        poll = poll or {}
        _persist_gateway_prepare_placeholder(
            thread_id, project_key=key, version=ver, poll=poll
        )
        return _in_progress_prepare_response(
            project_key=key,
            version=ver,
            poll=poll,
            summary=result.get("summary")
            or "Prepare deploy is running (release PR review or merge).",
            step=result,
        )
    pending, err = _pending_for_project(thread_id, key)
    if pending and _pending_risk(pending):
        return _awaiting_confirm_response(pending, result.get("summary") or "")
    prs = _open_release_prs(key, ver)
    if prs:
        pr = prs[0]
        pr_number = int(pr.get("number") or 0)
        _persist_gateway_prepare_placeholder(
            thread_id,
            project_key=key,
            version=ver,
            release_pr_number=pr_number or None,
        )
        return {
            "status": "in_progress",
            "summary": result.get("summary")
            or "Release PR is open; prepare is still waiting for review/merge.",
            "release_pr_number": pr_number or None,
            "pr_url": pr.get("html_url"),
            "head_branch": (pr.get("head") or {}).get("ref"),
            "base_branch": (pr.get("base") or {}).get("ref") or "main",
            "project_key": key,
            "version": ver,
        }
    if pending:
        _clear_gateway_prepare_placeholder(thread_id, key)
    raise GatewayReleaseError(
        result.get("summary") or "Prepare deploy did not reach a risk report."
    )


def gateway_get_deploy_risk_report(
    *,
    agent_id: str,
    project_key: str,
    release_pr_number: Optional[int] = None,
) -> Dict[str, Any]:
    from bigas.resources.devops.prepare import pending_prepare_poll

    key = normalize_project_key(project_key)
    thread_id = _ensure_thread(agent_id)
    had_poll = bool(pending_prepare_poll(thread_id, key))
    step = _gateway_advance_prepare(thread_id, key)
    pending, err = _pending_for_project(thread_id, key, release_pr_number)
    poll = pending_prepare_poll(thread_id, key) or {}
    if _poll_pr_mismatch(poll, release_pr_number):
        wanted = int(release_pr_number or 0)
        raise GatewayReleaseError(
            err or f"No prepared deploy for release PR #{wanted}."
        )
    if err and (poll or step.get("active") or step.get("deploy_poll_active")):
        ver = (poll.get("version") or "").strip()
        if not ver:
            try:
                ver = resolve_prepare_version(key)
            except GatewayReleaseError:
                ver = ""
        _persist_gateway_prepare_placeholder(
            thread_id,
            project_key=key,
            version=ver,
            poll=poll,
        )
        pending, err = _pending_for_project(thread_id, key, release_pr_number)
    if err:
        summary = str(step.get("summary") or "").strip()
        if summary and not step.get("active"):
            raise GatewayReleaseError(summary)
        raise GatewayReleaseError(err)
    assert pending is not None
    risk = _pending_risk(pending)
    if not risk:
        step_summary = str(step.get("summary") or "").strip()
        still_running = bool(
            step.get("active") or step.get("deploy_poll_active") or poll
        )
        if still_running:
            return _pending_risk_not_ready_response(
                pending,
                summary=step_summary
                or "Risk report is not ready yet. Wait for prepare deploy to finish.",
                poll=poll,
            )
        if had_poll:
            _clear_gateway_prepare_placeholder(thread_id, key)
            raise GatewayReleaseError(
                step_summary
                or "Prepare deploy stopped before a risk report was ready."
            )
        if pending.get("gateway_preparing"):
            return _pending_risk_not_ready_response(
                pending,
                summary=step_summary
                or "Risk report is not ready yet. Wait for prepare deploy to finish.",
                poll=poll,
            )
        raise GatewayReleaseError(
            step_summary
            or "Risk report is not ready yet. Wait for prepare deploy to finish."
        )
    return _risk_response(risk, pending)


def gateway_confirm_deploy(
    *,
    agent_id: str,
    project_key: str,
    release_pr_number: Optional[int] = None,
) -> Dict[str, Any]:
    from bigas.resources.devops.pipeline import start_confirmed_deploy

    key = normalize_project_key(project_key)
    thread_id = _ensure_thread(agent_id)
    pending, err = _pending_for_project(thread_id, key, release_pr_number)
    if err:
        raise GatewayReleaseError(err)
    assert pending is not None
    risk = pending.get("risk") if isinstance(pending.get("risk"), dict) else None
    if not risk:
        raise GatewayReleaseError("No risk report stored for this prepared deploy.")
    result = start_confirmed_deploy(
        thread_id=thread_id,
        project_key=pending.get("project_key") or key,
        risk=risk,
        release_version=pending.get("version") if pending.get("kind") == "prepare" else None,
        ref=(risk or {}).get("head_ref") or pending.get("head_ref") or "main",
    )
    status = (result.get("status") or "complete").lower()
    out: Dict[str, Any] = {
        "status": "deploying" if status == "in_progress" else status,
        "summary": result.get("summary") or "",
        "project_key": key,
        "version": pending.get("version"),
        "release_pr_number": pending.get("release_pr_number"),
    }
    if result.get("deploy_poll_active"):
        out["deploy_poll_active"] = True
    return out


def _close_pull_or_raise(owner: str, name: str, pr_number: int, note: str) -> None:
    from bigas.resources.devops.prepare import _github_client

    try:
        _github_client().close_pull_request(owner, name, pr_number, comment=note)
    except Exception as exc:
        raise GatewayReleaseError(
            f"Could not close release PR #{pr_number}: {exc}"
        ) from exc


def _open_release_prs_for_cancel(project_key: str) -> List[Dict[str, Any]]:
    """Open release PRs across board versions, not only the default release."""
    names: List[str] = []
    seen_names = set()

    def _add(raw: object) -> None:
        name = str(raw or "").strip()
        if name and name not in seen_names:
            seen_names.add(name)
            names.append(name)

    for item in list_releases(project_key) or []:
        if isinstance(item, dict):
            _add(item.get("name"))
    try:
        _add(resolve_prepare_version(project_key))
    except GatewayReleaseError:
        if not names:
            raise
    found: List[Dict[str, Any]] = []
    seen_nums = set()
    for ver in names:
        for pr in _open_release_prs(project_key, ver):
            if not isinstance(pr, dict):
                continue
            num = int(pr.get("number") or 0)
            if num and num not in seen_nums:
                seen_nums.add(num)
                found.append(pr)
    return found


def gateway_cancel_deploy(
    *,
    agent_id: str,
    project_key: str,
    release_pr_number: Optional[int] = None,
    reason: Optional[str] = None,
    version: Optional[str] = None,
) -> Dict[str, Any]:
    from bigas.resources.devops.pipeline import _set_pending
    from bigas.resources.devops.prepare import clear_prepare_poll, pending_prepare_poll

    if version is not None and not isinstance(version, str):
        raise GatewayReleaseError("version must be a string.")
    key = normalize_project_key(project_key)
    thread_id = _ensure_thread(agent_id)
    pending, err = _pending_for_project(thread_id, key, release_pr_number)
    note = (reason or "").strip() or "Cancelled by outside agent via gateway."
    if pending:
        pr_number = int(pending.get("release_pr_number") or release_pr_number or 0)
        _set_pending(thread_id, None, project_key=key)
        return {
            "status": "cancelled",
            "project_key": key,
            "release_pr_number": pr_number or None,
            "summary": "Prepared deploy cancelled; no production deploy was started.",
        }
    poll = pending_prepare_poll(thread_id, key)
    if poll and int(poll.get("pr_number") or 0):
        repo = (poll.get("repo") or "").strip()
        pr_number = int(poll.get("pr_number"))
        if "/" in repo:
            owner, name = repo.split("/", 1)
            _close_pull_or_raise(owner, name, pr_number, note)
        clear_prepare_poll(thread_id, project_key=key)
        return {
            "status": "cancelled",
            "project_key": key,
            "release_pr_number": pr_number,
            "summary": f"Release PR #{pr_number} closed; prepare deploy aborted.",
        }
    if release_pr_number is not None:
        # Close the named PR on the project repo. The prepare may have used a
        # version other than the default board release.
        from bigas.resources.devops.prepare import _github_client, _project_repo

        pr_number = int(release_pr_number)
        repo = _project_repo(key)
        owner, name = repo.split("/", 1)
        try:
            pr = _github_client().get_pull_request(owner, name, pr_number)
        except Exception as exc:
            raise GatewayReleaseError(
                f"Could not close release PR #{pr_number}: {exc}"
            ) from exc
        if (pr.get("state") or "").lower() != "open":
            raise GatewayReleaseError(f"Release PR #{pr_number} is not open.")
        _close_pull_or_raise(owner, name, pr_number, note)
        clear_prepare_poll(thread_id, project_key=key)
        return {
            "status": "cancelled",
            "project_key": key,
            "release_pr_number": pr_number,
            "summary": f"Release PR #{pr_number} closed; prepare deploy aborted.",
        }
    if isinstance(version, str) and version.strip():
        ver = resolve_prepare_version(key, version)
        prs = _open_release_prs(key, ver)
    else:
        prs = _open_release_prs_for_cancel(key)
    if len(prs) > 1:
        nums = ", ".join(f"#{int(p.get('number') or 0)}" for p in prs)
        raise GatewayReleaseError(
            f"Several release PRs are open ({nums}). Pass release_pr_number."
        )
    if prs:
        pr = prs[0]
        pr_number = int(pr.get("number") or 0)
        repo = ((pr.get("base") or {}).get("repo") or {}).get("full_name") or ""
        if not repo:
            from bigas.resources.devops.prepare import _project_repo

            repo = _project_repo(key)
        owner, name = repo.split("/", 1)
        _close_pull_or_raise(owner, name, pr_number, note)
        clear_prepare_poll(thread_id, project_key=key)
        return {
            "status": "cancelled",
            "project_key": key,
            "release_pr_number": pr_number,
            "summary": f"Release PR #{pr_number} closed; prepare deploy aborted.",
        }
    if err:
        raise GatewayReleaseError(err)
    raise GatewayReleaseError("No prepared deploy or open release PR to cancel.")
