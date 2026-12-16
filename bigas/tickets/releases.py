"""Board release lifecycle: create/delete, close on ship/deploy, carry-forward."""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bigas.resources.product.github_release import GitHubReleaseError, create_github_release
from bigas.resources.product.jira_automation.config import JiraAutomationConfig
from bigas.resources.product.release_workflow import normalize_semver_tag
from bigas.tickets.constants import is_in_release_cut
from bigas.tickets.release_store import get_release_store
from bigas.tickets.semver import (
    SemverError,
    next_product_release,
    normalize_version_name,
    parse_semver,
    version_from_git_ref,
    versions_match,
)
from bigas.tickets.store import get_ticket_store

logger = logging.getLogger(__name__)


class ReleaseError(RuntimeError):
    pass


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def list_releases(project_key: str) -> List[Dict[str, Any]]:
    return get_release_store().list_releases(project_key)


def create_release(project_key: str, *, name: str, is_default: bool = False) -> Dict[str, Any]:
    try:
        return get_release_store().create_release(
            project_key, name=name, is_default=is_default
        )
    except SemverError as exc:
        raise ReleaseError(str(exc)) from exc
    except ValueError as exc:
        raise ReleaseError(str(exc)) from exc


def delete_release(project_key: str, release_id: str) -> bool:
    store = get_release_store()
    item = store.get_release(release_id)
    if not item:
        return False
    if (item.get("project_key") or "").upper() != (project_key or "").strip().upper():
        return False
    return store.delete_release(release_id)


def set_default_release(project_key: str, release_id: str, is_default: bool = True) -> Dict[str, Any]:
    store = get_release_store()
    item = store.get_release(release_id)
    if not item or (item.get("project_key") or "").upper() != (project_key or "").strip().upper():
        raise ReleaseError("Release not found")
    if (item.get("released") or item.get("pr_locked")) and is_default:
        raise ReleaseError("A released or PR-locked version cannot be the default")
    updated = store.update_release(release_id, is_default=bool(is_default))
    if not updated:
        raise ReleaseError("Release not found")
    return updated


def default_fix_version(project_key: str) -> Optional[str]:
    item = get_release_store().get_default_release(project_key)
    if item:
        return (item.get("name") or "").strip() or None
    from bigas.resources.product.release_workflow import active_fix_version_from_env

    return active_fix_version_from_env(project_key)


def is_board_version_released(project_key: str, version: str) -> bool:
    """True when the board has this semver and it is marked released."""
    name = (version or "").strip()
    if not name:
        return False
    item = get_release_store().get_release_by_name(project_key, name)
    return bool(item and item.get("released"))


def is_board_version_closed_for_prs(project_key: str, version: str) -> bool:
    """True when new PRs must not target this cut (released or PR-locked)."""
    name = (version or "").strip()
    if not name:
        return False
    item = get_release_store().get_release_by_name(project_key, name)
    return bool(item and (item.get("released") or item.get("pr_locked")))


def lookup_board_release_defaults(project_key: str) -> Dict[str, Any]:
    """Board releases plus the default version and suggested PR base."""
    from bigas.resources.product.release_workflow import (
        feature_branch_prefix,
        uses_versioned_feature_branches,
        versioned_feature_branch,
    )

    proj = (project_key or "").strip().upper()
    releases = [
        {
            "name": (item.get("name") or "").strip(),
            "is_default": bool(item.get("is_default")),
            "released": bool(item.get("released")),
            "pr_locked": bool(item.get("pr_locked")),
        }
        for item in list_releases(proj)
        if (item.get("name") or "").strip()
    ]
    default = default_fix_version(proj)
    pr_base = None
    prefix = "staging"
    production = "main"
    mapped_branch = prefix
    try:
        from bigas.resources.product.jira_automation.config import JiraAutomationConfig
        from bigas.resources.product.release_branches import mapped_feature_prefix

        cfg = JiraAutomationConfig.from_env()
        repo = (cfg.project_repos or {}).get(proj) or ""
        production = (
            cfg.base_branch_for_repo(repo) if repo else cfg.default_base_branch
        ) or "main"
        production = production.strip() or "main"
        mapped_branch = (
            cfg.automerge_branch_for_project(proj, repo) or production
        ).strip()
        if repo:
            mapped_prefix, production = mapped_feature_prefix(proj, repo, config=cfg)
            prefix = mapped_prefix or prefix
        else:
            prefix = feature_branch_prefix(mapped_branch) or prefix

        if default and uses_versioned_feature_branches(mapped_branch, production):
            pr_base = versioned_feature_branch(prefix, default)
        else:
            pr_base = production
    except Exception:
        try:
            from bigas.resources.product.jira_automation.config import JiraAutomationConfig

            cfg = JiraAutomationConfig.from_env()
            production = (cfg.default_base_branch or "main").strip() or "main"
            mapped_branch = (
                cfg.automerge_branch_for_project(proj, "") or production
            ).strip()
            prefix = feature_branch_prefix(mapped_branch) or prefix
        except Exception:
            pass
        if default:
            if uses_versioned_feature_branches(mapped_branch, production):
                pr_base = versioned_feature_branch(prefix, default)
            else:
                pr_base = production

    forbidden_pr_bases = [
        versioned_feature_branch(prefix, item["name"])
        for item in releases
        if (item.get("released") or item.get("pr_locked")) and item.get("name")
    ]
    needs_mark_released = [
        item["name"]
        for item in releases
        if item.get("pr_locked") and not item.get("released") and item.get("name")
    ]
    return {
        "project_key": proj,
        "default_version": default,
        "pr_base": pr_base,
        "forbidden_pr_bases": [base for base in forbidden_pr_bases if base],
        "needs_mark_released": needs_mark_released,
        "releases": releases,
    }


def _lock_released_cut(project_key: str, version: str) -> None:
    try:
        from bigas.resources.product.release_branches import lock_released_feature_branch

        lock_released_feature_branch(project_key=project_key, version=version)
    except Exception:
        logger.warning(
            "Could not lock released staging branch for %s %s",
            project_key,
            version,
            exc_info=True,
        )


def _ensure_next_assignable_version(project_key: str, locked_name: str) -> Optional[str]:
    """Next unreleased, unlocked version after locked_name, creating a minor if needed."""
    store = get_release_store()
    for name in unreleased_versions_after(project_key, locked_name):
        item = store.get_release_by_name(project_key, name)
        if item and not item.get("pr_locked"):
            return name
    candidate = next_product_release(locked_name)
    for _ in range(20):
        existing = store.get_release_by_name(project_key, candidate)
        if not existing:
            created = store.create_release(project_key, name=candidate, is_default=False)
            return created["name"]
        if not existing.get("released") and not existing.get("pr_locked"):
            return existing["name"]
        candidate = next_product_release(candidate)
    return None


def lock_release_for_new_prs(
    project_key: str,
    version: str,
    *,
    lock_github: bool = True,
) -> Dict[str, Any]:
    """Lock a cut for new PRs. Does not close the board release.

    Soft board lock (``pr_locked``) redirects new tickets / ``pr_base`` to the
    next version. Call with ``lock_github=False`` when prepare deploy starts so
    release-PR autofix can still push review fixes; call again with the default
    after the cut is on main to add the GitHub ruleset when the plan allows one.
    """
    proj = (project_key or "").strip().upper()
    try:
        name = normalize_version_name(version)
    except SemverError as exc:
        raise ReleaseError(str(exc)) from exc

    store = get_release_store()
    item = store.get_release_by_name(proj, name)
    if not item:
        raise ReleaseError(f"Release {name} not found for {proj}")

    already_released = bool(item.get("released"))
    already_locked = bool(item.get("pr_locked"))
    next_version = None
    if not already_released:
        store.update_release(item["release_id"], pr_locked=True, is_default=False)
        next_version = _ensure_next_assignable_version(proj, name)
        if next_version and not store.get_default_release(proj):
            nxt = store.get_release_by_name(proj, next_version)
            if nxt and not nxt.get("released") and not nxt.get("pr_locked"):
                store.update_release(nxt["release_id"], is_default=True)

    if lock_github:
        _lock_released_cut(proj, name)
    updated = store.get_release(item["release_id"]) or item
    return {
        "release": updated,
        "already_released": already_released,
        "already_locked": already_locked,
        "next_version": next_version,
        "github_locked": bool(lock_github),
    }


def lowest_unreleased_version(project_key: str) -> Optional[str]:
    """Lowest unreleased, unlocked board version, or None when the project has none."""
    candidates: List[tuple] = []
    for item in get_release_store().list_releases(project_key):
        if item.get("released") or item.get("pr_locked"):
            continue
        name = (item.get("name") or "").strip()
        try:
            ver = parse_semver(name)
        except SemverError:
            continue
        candidates.append((ver, name))
    candidates.sort()
    return candidates[0][1] if candidates else None


def fix_version_for_new_ticket(
    project_key: str,
    *,
    git_ref: Optional[str] = None,
) -> Optional[str]:
    """Version to stamp on a newly created ticket.

    Prefer a semver from a versioned feature branch (``staging-0.2.3``), then
    the board default / env fallback, then the lowest unreleased version.
    """
    from bigas.resources.product.release_workflow import version_from_feature_branch

    from_branch = version_from_feature_branch(git_ref or "")
    if from_branch and not is_board_version_closed_for_prs(project_key, from_branch):
        return from_branch
    return default_fix_version(project_key) or lowest_unreleased_version(project_key)


def tickets_on_version(project_key: str, version: str) -> List[Dict[str, Any]]:
    """All board tickets assigned to a release, Done and open."""
    store = get_ticket_store()
    tickets = store.list_tickets_by_project(project_key)
    wanted = normalize_version_name(version)
    return [
        ticket
        for ticket in tickets
        if versions_match(ticket.get("fix_version"), wanted)
    ]


def _open_tickets_on_version(project_key: str, version: str) -> List[Dict[str, Any]]:
    return [
        ticket
        for ticket in tickets_on_version(project_key, version)
        if not is_in_release_cut(ticket.get("status") or "", project_key=project_key)
    ]


def unreleased_versions_after(project_key: str, released_name: str) -> List[str]:
    """Unreleased board versions greater than released_name, lowest first."""
    try:
        released = parse_semver(released_name)
    except SemverError:
        return []
    candidates: List[tuple] = []
    for item in get_release_store().list_releases(project_key):
        if item.get("released"):
            continue
        name = (item.get("name") or "").strip()
        try:
            ver = parse_semver(name)
        except SemverError:
            continue
        if ver > released:
            candidates.append((ver, name))
    candidates.sort()
    return [name for _ver, name in candidates]


def _next_existing_unreleased(project_key: str, released_name: str) -> Optional[str]:
    """Lowest unreleased version greater than released_name, or None."""
    versions = unreleased_versions_after(project_key, released_name)
    return versions[0] if versions else None


def _ensure_next_minor(project_key: str, released_name: str) -> str:
    nxt = next_product_release(released_name)
    store = get_release_store()
    existing = store.get_release_by_name(project_key, nxt)
    if existing:
        return existing["name"]
    created = store.create_release(project_key, name=nxt, is_default=False)
    return created["name"]


def _move_open_tickets(project_key: str, from_version: str, to_version: str) -> List[Dict[str, str]]:
    store = get_ticket_store()
    moved: List[Dict[str, str]] = []
    for ticket in _open_tickets_on_version(project_key, from_version):
        store.update_ticket(ticket["ticket_id"], fix_version=to_version)
        try:
            store.add_comment(
                ticket["ticket_id"],
                (
                    f"{from_version} was released without this ticket. "
                    f"Moved to {to_version}."
                ),
                author_name="Bigas",
            )
        except Exception:
            logger.warning("Could not comment on %s after release carry-forward", ticket.get("key"))
        moved.append({"key": ticket.get("key") or "", "from": from_version, "to": to_version})
    return moved


def _clear_open_ticket_versions(project_key: str, from_version: str) -> List[Dict[str, str]]:
    store = get_ticket_store()
    cleared: List[Dict[str, str]] = []
    for ticket in _open_tickets_on_version(project_key, from_version):
        store.update_ticket(ticket["ticket_id"], fix_version=None)
        try:
            store.add_comment(
                ticket["ticket_id"],
                (
                    f"{from_version} was released without this ticket. "
                    "Version assignment removed (no next release exists)."
                ),
                author_name="Bigas",
            )
        except Exception:
            logger.warning("Could not comment on %s after release unassign", ticket.get("key"))
        cleared.append({"key": ticket.get("key") or "", "from": from_version, "to": ""})
    return cleared


def _notify_devops(
    project_key: str,
    version: str,
    next_version: Optional[str],
    moved: List[Dict[str, str]],
) -> None:
    lines = [
        f"**{project_key} {version} is released.**",
        "",
    ]
    if moved and next_version:
        lines.append(
            f"{len(moved)} open ticket(s) were not in this release and moved to **{next_version}**:"
        )
        for item in moved:
            lines.append(f"- {item['key']}: {item['from']} → {item['to']}")
    elif moved:
        lines.append(
            f"{len(moved)} open ticket(s) were not in this release and had their version cleared:"
        )
        for item in moved:
            lines.append(f"- {item['key']}")
    else:
        lines.append("No open tickets needed to be moved.")
    try:
        from bigas.chat.activity import post_to_agent_thread

        post_to_agent_thread(
            "devops",
            "\n".join(lines),
            metadata={"source": "board_release", "project_key": project_key, "version": version},
        )
    except Exception:
        logger.warning("Could not post release carry-forward to DevOps chat", exc_info=True)


def _publish_github_release(
    project_key: str,
    version: str,
    *,
    target_ref: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        logger.warning("GITHUB_TOKEN missing; skipped GitHub release for %s %s", project_key, version)
        return None
    try:
        cfg = JiraAutomationConfig.from_env()
        repo = cfg.repo_for_project(project_key) or ""
    except Exception:
        repo = ""
    if not repo or "/" not in repo:
        logger.warning("No GitHub repo mapped for %s; skipped GitHub release", project_key)
        return None
    owner, name = repo.split("/", 1)
    try:
        return create_github_release(
            token=token,
            owner=owner.strip(),
            repo=name.strip(),
            fix_version=version,
            title=f"Release {version}",
            body="",
            target_commitish=(target_ref or "").strip() or None,
        )
    except GitHubReleaseError as exc:
        raise ReleaseError(str(exc)) from exc


def close_release(
    project_key: str,
    version: str,
    *,
    git_sha: Optional[str] = None,
    target_ref: Optional[str] = None,
    create_github: bool = True,
    create_next_if_missing: bool = True,
) -> Dict[str, Any]:
    """Mark a board release released, carry forward leftover open tickets, notify DevOps.

    Done and Final approval stay on this version (prod-tested before Done).
    Other open tickets move to the next existing unreleased version, or lose
    their version assignment if none exists. Ship still creates the next minor
    when ``create_next_if_missing`` is true.
    """
    proj = (project_key or "").strip().upper()
    try:
        name = normalize_version_name(version)
    except SemverError as exc:
        raise ReleaseError(str(exc)) from exc

    store = get_release_store()
    item = store.get_release_by_name(proj, name)
    if not item:
        raise ReleaseError(f"Release {name} not found for {proj}")

    if item.get("released"):
        return {
            "release": item,
            "already_released": True,
            "moved": [],
            "next_version": None,
            "github_release": None,
        }

    gh_release = None
    if create_github:
        gh_release = _publish_github_release(proj, name, target_ref=target_ref)

    tag_name = None
    try:
        tag_name = normalize_semver_tag(name)
    except ValueError:
        tag_name = f"v{name}"
    if gh_release:
        tag_name = gh_release.get("tag_name") or tag_name

    try:
        from bigas.resources.devops.prepare import promote_open_tickets_present_in_git

        promote_open_tickets_present_in_git(proj, name)
    except Exception:
        logger.warning(
            "Could not keep shipped tickets on %s %s",
            proj,
            name,
            exc_info=True,
        )

    if create_next_if_missing:
        next_version = _ensure_next_minor(proj, name)
        moved = _move_open_tickets(proj, name, next_version)
    else:
        next_version = _next_existing_unreleased(proj, name)
        if next_version:
            moved = _move_open_tickets(proj, name, next_version)
        else:
            moved = _clear_open_ticket_versions(proj, name)
    updated = store.update_release(
        item["release_id"],
        released=True,
        released_at=_utcnow_iso(),
        is_default=False,
        git_sha=(git_sha or "").strip() or None,
        git_tag=tag_name,
    )
    _notify_devops(proj, name, next_version, moved)
    _lock_released_cut(proj, name)
    return {
        "release": updated or item,
        "already_released": False,
        "moved": moved,
        "next_version": next_version,
        "github_release": {
            "tag_name": (gh_release or {}).get("tag_name") or tag_name,
            "html_url": (gh_release or {}).get("html_url"),
        }
        if (gh_release or tag_name)
        else None,
    }


def project_key_for_repo(repo: str) -> Optional[str]:
    wanted = (repo or "").strip().lower()
    if not wanted:
        return None
    try:
        cfg = JiraAutomationConfig.from_env()
    except Exception:
        return None
    for key, mapped in (cfg.project_repos or {}).items():
        if (mapped or "").strip().lower() == wanted:
            return key
    return None


def maybe_close_board_release_from_workflow(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Close a board release when a deploy workflow succeeds on a semver tag."""
    action = (payload.get("action") or "").strip().lower()
    run = payload.get("workflow_run") or {}
    if action != "completed" or (run.get("conclusion") or "").strip().lower() != "success":
        return None
    path = f"{run.get('path') or ''} {run.get('name') or ''}".lower()
    if "deploy" not in path:
        return None
    ref = (run.get("head_branch") or "").strip()
    version = version_from_git_ref(ref)
    if not version:
        return None
    repo_obj = payload.get("repository") or {}
    owner = ((repo_obj.get("owner") or {}).get("login") or "").strip()
    name = (repo_obj.get("name") or "").strip()
    if not owner or not name:
        return None
    project_key = project_key_for_repo(f"{owner}/{name}")
    if not project_key:
        return None
    return close_release_from_deploy_ref(project_key, ref)


def close_release_from_deploy_ref(
    project_key: Optional[str],
    ref: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Close the board release when a successful deploy used a semver tag."""
    proj = (project_key or "").strip().upper()
    version = version_from_git_ref(ref or "")
    if not proj or not version:
        return None
    if not get_release_store().get_release_by_name(proj, version):
        return None
    try:
        return close_release(proj, version, target_ref=ref, create_github=False)
    except ReleaseError as exc:
        logger.warning("Could not close %s %s after deploy: %s", proj, version, exc)
        return None


def ship_release(
    project_key: str,
    version: str,
    *,
    target_ref: Optional[str] = None,
    deploy: bool = True,
) -> Dict[str, Any]:
    """Create the GitHub release and start a versioned deploy. Board close happens on success."""
    proj = (project_key or "").strip().upper()
    try:
        name = normalize_version_name(version)
    except SemverError as exc:
        raise ReleaseError(str(exc)) from exc
    item = get_release_store().get_release_by_name(proj, name)
    if not item:
        raise ReleaseError(f"Release {name} not found for {proj}")
    if item.get("released"):
        raise ReleaseError(f"{name} is already released")

    tag_name = (item.get("git_tag") or "").strip() or normalize_semver_tag(name)
    gh_release = None
    if (item.get("git_tag") or "").strip():
        gh_release = {"tag_name": tag_name}
    else:
        gh_release = _publish_github_release(proj, name, target_ref=target_ref)
        if gh_release:
            tag_name = gh_release.get("tag_name") or tag_name
            get_release_store().update_release(
                item["release_id"],
                git_tag=tag_name,
            )

    _lock_released_cut(proj, name)

    deploy_result = None
    if deploy:
        from bigas.resources.devops.service import DevOpsError, trigger_deployment

        try:
            deploy_result = trigger_deployment(project_key=proj, ref=tag_name)
        except DevOpsError as exc:
            raise ReleaseError(f"GitHub release created but deploy failed: {exc}") from exc

    return {
        "release": get_release_store().get_release(item["release_id"]),
        "github_release": {
            "tag_name": (gh_release or {}).get("tag_name") or tag_name,
            "html_url": (gh_release or {}).get("html_url"),
        }
        if (gh_release or tag_name)
        else None,
        "deploy": deploy_result,
    }


def mark_release_released(
    project_key: str,
    version: str,
    *,
    target_ref: Optional[str] = None,
) -> Dict[str, Any]:
    """Close a board release without deploying (prod already has this cut)."""
    return close_release(
        project_key,
        version,
        target_ref=target_ref,
        create_github=True,
        create_next_if_missing=False,
    )
