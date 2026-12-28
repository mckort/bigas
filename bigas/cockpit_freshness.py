"""Git check for the ship card: is there something new since the last deploy?

The cockpit refreshes every 15 seconds, so results are cached briefly. No
GitHub token, or a failed lookup, leaves ``ahead`` unset. The card then stays
grey unless the board already has a cut or a deploy confirm waiting.

When the compare already lists commits, those subjects come back as
``pending`` so a development or staging card can name what the next deploy
ships. A failed compare still reports ``ahead`` and an empty list.

Cross-repo targets (deploy workflow in another repo) use a ``deploy-app-``
marker or semver release as the baseline. With no baseline yet — or a
same-repo project with no successful deploy run — recent production-branch
commits fill ``pending`` so the first deploy is still visible. A cross-repo
commit list that fails leaves ``ahead`` unset; a branch with no commits is
not ahead.

A versioned production card uses that same deploy baseline first. Commits
already on ``main``/``master`` but not deployed are what the next deploy
ships, including work that landed without a version branch. Only when
production matches the last deploy does the card fall back to commits on
``staging-<version>`` that still need Prepare deploy.

Same-repo projects prefer the SHA saved when a Bigas production deploy
finishes. A deploy started in GitHub Actions (``workflow_dispatch`` or a
push to the production branch) does not move that SHA, so Next deploy stays
on the last Bigas deploy until Bigas finishes another production deploy.
A stored SHA that cannot be compared, or that was recorded for a different
repository, is ignored and the check lists workflow runs instead.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout, as_completed
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_TTL_SEC = 90
_PENDING_CAP = 20
_lock = threading.Lock()
_cache: Dict[str, tuple] = {}
_SEMVER_TAG = re.compile(r"^v?\d+\.\d+\.\d+")


def reset_cache_for_tests() -> None:
    with _lock:
        _cache.clear()


def invalidate_cache_for_project(project_key: str) -> None:
    """Drop in-memory freshness rows for one project (any mode/version)."""
    prefix = f"{(project_key or '').strip().upper()}|"
    if not prefix.strip("|"):
        return
    with _lock:
        for key in list(_cache.keys()):
            if key.startswith(prefix):
                _cache.pop(key, None)


def lookup_deploy_freshness(specs: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """``{PROJECT: {ahead, latest, pending, pending_count}}``.

    ``pending`` is the newest commit subjects that are not deployed yet,
    capped, with ``pending_count`` the full number when GitHub reports more.
    """
    if not specs:
        return {}
    client = _client()
    if client is None:
        return {}

    out: Dict[str, Dict[str, Any]] = {}
    missing: List[Dict[str, Any]] = []
    for spec in specs:
        key = (spec.get("key") or "").upper()
        if not key:
            continue
        cached = _cache_get(_cache_key(spec))
        if cached is None:
            missing.append(spec)
        else:
            out[key] = cached
    if not missing:
        return out

    def _one(spec: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return fetch_deploy_freshness(client, spec)
        except Exception:
            logger.warning("Deploy freshness failed for %s", spec.get("key"), exc_info=True)
            return {"ahead": None, "latest": None, "pending": [], "pending_count": 0}

    pool = ThreadPoolExecutor(max_workers=min(8, len(missing)))
    try:
        futures = {pool.submit(_one, spec): spec for spec in missing}
        for future in as_completed(futures, timeout=8):
            spec = futures[future]
            key = (spec.get("key") or "").upper()
            try:
                value = future.result()
            except Exception:
                logger.warning("Deploy freshness failed for %s", key, exc_info=True)
                value = {"ahead": None, "latest": None, "pending": [], "pending_count": 0}
            if not isinstance(value, dict):
                value = {"ahead": None, "latest": None, "pending": [], "pending_count": 0}
            _cache_set(_cache_key(spec), value)
            out[key] = value
    except FuturesTimeout:
        logger.warning("Deploy freshness timed out; ship cards keep the board signal")
    finally:
        # A context-manager shutdown waits for running workers. A hung GitHub
        # call would then stall the 15-second cockpit poll past this timeout.
        pool.shutdown(wait=False, cancel_futures=True)
    for spec in missing:
        key = (spec.get("key") or "").upper()
        if key in out:
            continue
        value = {"ahead": None, "latest": None, "pending": [], "pending_count": 0}
        _cache_set(_cache_key(spec), value)
        out[key] = value
    return out


def _commit_subject(message: str) -> str:
    """First line of a commit, or the pull-request title under a merge subject.

    Git leaves conflict notes (``# Conflicts:``) in a merge message. Those
    lines are not a title. The next line that does not start with ``#`` is
    used, and the merge line stays when that is all the body has.
    """
    lines = [line.strip() for line in str(message or "").splitlines() if line.strip()]
    if not lines:
        return ""
    first = lines[0]
    if first.lower().startswith("merge "):
        for line in lines[1:]:
            if line.startswith("#"):
                continue
            return line
    return first


def pending_from_compare(compare: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Newest-first subjects from a GitHub compare.

    ``{"items": [{key, title, url}], "count": n}``. ``count`` is the number
    of commits GitHub says are ahead when that is larger than the page, so
    the card can say how many more there are. Empty when nothing has a subject.
    """
    if not isinstance(compare, dict):
        return {"items": [], "count": 0}
    commits = compare.get("commits") if isinstance(compare.get("commits"), list) else []
    items: List[Dict[str, str]] = []
    named = 0
    for raw in reversed(commits):
        if not isinstance(raw, dict):
            continue
        commit = raw.get("commit") if isinstance(raw.get("commit"), dict) else {}
        title = _commit_subject(str(commit.get("message") or ""))
        if not title:
            continue
        named += 1
        if len(items) >= _PENDING_CAP:
            continue
        items.append(
            {
                "key": "",
                "title": title[:180],
                "url": str(raw.get("html_url") or "").strip(),
            }
        )
    try:
        ahead = int(compare.get("ahead_by") or 0)
    except (TypeError, ValueError):
        ahead = 0
    try:
        total = int(compare.get("total_commits") or 0)
    except (TypeError, ValueError):
        total = 0
    if not items:
        return {"items": [], "count": 0}
    count = max(ahead, total, named, len(items))
    return {"items": items, "count": count}


def _pending_tuple(compare: Optional[Dict[str, Any]]) -> Tuple[List[Dict[str, str]], int]:
    pending = pending_from_compare(compare)
    return list(pending["items"]), int(pending["count"])


def pending_from_commits(commits: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Newest-first subjects from a branch commit list (no compare base).

    Same shape as ``pending_from_compare`` so the ship card can name what a
    first deploy would ship when there is no prior deploy marker.
    """
    if not isinstance(commits, list):
        return {"items": [], "count": 0}
    items: List[Dict[str, str]] = []
    named = 0
    for raw in commits:
        if not isinstance(raw, dict):
            continue
        commit = raw.get("commit") if isinstance(raw.get("commit"), dict) else {}
        title = _commit_subject(str(commit.get("message") or ""))
        if not title:
            continue
        named += 1
        if len(items) >= _PENDING_CAP:
            continue
        items.append(
            {
                "key": "",
                "title": title[:180],
                "url": str(raw.get("html_url") or "").strip(),
            }
        )
    if not items:
        return {"items": [], "count": 0}
    return {"items": items, "count": max(named, len(items))}


def _pending_from_branch(
    client: Any, owner: str, name: str, branch: str
) -> Tuple[List[Dict[str, str]], Optional[int]]:
    """Recent commits on ``branch`` when there is no deploy baseline to compare.

    The count is ``None`` when the commit list fails, so callers can tell a
    lookup error apart from a branch that simply has no commits.
    """
    try:
        commits = client.list_commits(owner, name, sha=branch, limit=_PENDING_CAP)
    except Exception:
        logger.warning(
            "Could not list commits on %s/%s@%s for first-deploy pending",
            owner,
            name,
            branch,
            exc_info=True,
        )
        return [], None
    pending = pending_from_commits(commits if isinstance(commits, list) else [])
    return list(pending["items"]), int(pending["count"])


def fetch_deploy_freshness(client: Any, spec: Dict[str, Any]) -> Dict[str, Any]:
    """One project's ahead-of-deploy flag, pending commits, and a release when needed."""
    mode = spec.get("mode") or ""
    latest = None
    repo = ""
    if mode == "staging":
        ahead, repo, pending, count = _staging_ahead(client, (spec.get("key") or "").upper())
    else:
        ahead, repo, pending, count = _app_ahead(client, spec)
    if spec.get("need_latest") and repo:
        latest = latest_github_release(client, repo)
    return {"ahead": ahead, "latest": latest, "pending": pending, "pending_count": count}


def latest_github_release(client: Any, repo: str) -> Optional[Dict[str, str]]:
    """Newest non-draft semver release, or None."""
    from bigas.resources.devops.config import parse_repo

    try:
        owner, name = parse_repo(repo)
        releases = client.list_releases(owner, name, limit=20)
    except Exception:
        logger.warning("Could not list releases for %s", repo, exc_info=True)
        return None
    for rel in releases or []:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "").strip()
        if not tag or not _SEMVER_TAG.match(tag):
            continue
        label = tag if tag.lower().startswith("v") else f"v{tag}"
        return {
            "version": label,
            "tag": tag,
            "released_at": str(rel.get("published_at") or rel.get("created_at") or "").strip(),
        }
    return None


def _run_targets_branch(run: Dict[str, Any], production: str) -> bool:
    """True when the run was for ``production``.

    GitHub's ``branch=`` query on workflow runs can omit recent
    ``workflow_dispatch`` deploys even when ``head_branch`` matches, so callers
    list without that filter and keep only production runs here.

    An empty ``head_branch`` is accepted only for ``workflow_dispatch`` (manual
    deploys) or when ``event`` is missing (thin fixtures / older payloads).
    ``schedule``, ``release``, and other events without a branch are ignored so
    they are not treated as production deploys.
    """
    wanted = (production or "").strip().lower()
    if not wanted:
        return True
    head = str(run.get("head_branch") or "").strip().lower()
    if head:
        return head == wanted
    event = str(run.get("event") or "").strip().lower()
    return (not event) or event == "workflow_dispatch"


def newest_successful_sha(
    runs: List[Dict[str, Any]],
    *,
    production: str = "",
) -> Tuple[str, str]:
    """Sha and timestamp of the newest successful run. GitHub lists newest first.

    The timestamp is that run's own ``updated_at`` (or ``created_at``). A failed
    run that shares the sha is ignored, so it cannot win a comparison across
    workflows. When ``production`` is set, runs for other branches are skipped.
    ``("", "")`` when nothing succeeded.
    """
    for run in runs or []:
        if not isinstance(run, dict):
            continue
        if (run.get("conclusion") or "").lower() != "success":
            continue
        if production and not _run_targets_branch(run, production):
            continue
        sha = str(run.get("head_sha") or "").strip()
        at = str(run.get("updated_at") or run.get("created_at") or "")
        return sha, at
    return "", ""


def _newest_deploy_sha_from_runs(
    client: Any,
    owner: str,
    name: str,
    workflow: str,
    production: str,
) -> Tuple[str, str]:
    """Newest successful production deploy sha for one workflow.

    Prefer an unfiltered run list (GitHub's ``branch=`` filter can drop the
    newest ``workflow_dispatch`` on production). If that page has no production
    match — e.g. twenty feature-branch runs filled the window — fall back to
    ``branch=production`` so an older production deploy is still found.
    """
    try:
        runs = client.list_workflow_runs(owner, name, workflow, limit=20)
    except Exception:
        logger.warning("Could not list %s runs for %s/%s", workflow, owner, name, exc_info=True)
        raise
    sha, at = newest_successful_sha(
        runs if isinstance(runs, list) else [],
        production=production,
    )
    if sha or not production:
        return sha, at
    try:
        fallback = client.list_workflow_runs(
            owner, name, workflow, branch=production, limit=20
        )
    except Exception:
        logger.warning(
            "Could not list %s runs on %s for %s/%s",
            workflow,
            production,
            owner,
            name,
            exc_info=True,
        )
        return "", ""
    return newest_successful_sha(
        fallback if isinstance(fallback, list) else [],
        production=production,
    )


def _app_ahead(client: Any, spec: Dict[str, Any]) -> tuple:
    from bigas.resources.devops.config import parse_repo, resolve_deploy_target
    from bigas.resources.product.jira_automation.config import JiraAutomationConfig

    key = (spec.get("key") or "").upper()
    target = resolve_deploy_target(project_key=key)
    if not target:
        return None, "", [], 0
    try:
        owner, name = parse_repo(target.repo)
    except ValueError:
        return None, "", [], 0
    try:
        production = (JiraAutomationConfig.from_env().base_branch_for_repo(target.repo) or "main").strip()
    except Exception:
        logger.warning("Could not read the production branch for %s", key, exc_info=True)
        production = "main"
    version = str(spec.get("version") or "").strip()
    deploy_ahead, deploy_pending, deploy_count = _production_ahead(
        client,
        target,
        owner,
        name,
        production,
        project_key=key,
    )
    if (spec.get("release_mode") or "production") != "development" and version:
        # Merged work waiting for a terminal or Bigas deploy is the next ship.
        # Staging commits matter only after production already matches deploy.
        if deploy_ahead is True:
            return True, target.repo, deploy_pending, deploy_count
        cut_ahead, cut_pending, cut_count = _version_branch_ahead(
            client,
            owner,
            name,
            production,
            str(spec.get("release_prefix") or "staging"),
            version,
        )
        if cut_ahead is True:
            return True, target.repo, cut_pending, cut_count
        if deploy_ahead is False:
            return False, target.repo, [], 0
        if cut_ahead is False and deploy_ahead is None:
            return False, target.repo, [], 0
        return cut_ahead if cut_ahead is not None else deploy_ahead, target.repo, [], 0
    return deploy_ahead, target.repo, deploy_pending, deploy_count


def _production_ahead(
    client: Any,
    target: Any,
    owner: str,
    name: str,
    production: str,
    *,
    project_key: str,
) -> Tuple[Optional[bool], List[Dict[str, str]], int]:
    """Whether the production branch is ahead of the last deploy."""
    if (target.dispatch_repo or target.repo).lower() != target.repo.lower():
        return _tag_ahead(client, owner, name, production)
    return _workflow_ahead(
        client,
        owner,
        name,
        list(target.workflows or []),
        production,
        project_key=project_key,
    )


def _version_branch_ahead(
    client: Any,
    owner: str,
    name: str,
    production: str,
    prefix: str,
    version: str,
) -> Tuple[Optional[bool], List[Dict[str, str]], int]:
    from bigas.resources.devops.prepare import compare_ahead_count
    from bigas.resources.product.release_workflow import versioned_feature_branch

    head = versioned_feature_branch(prefix or "staging", version)
    if not head or head == production:
        return None, [], 0
    try:
        if not client.branch_exists(owner, name, head):
            return False, [], 0
        compare = client.compare_refs(owner, name, production, head)
    except Exception:
        logger.warning("Could not compare %s...%s on %s/%s", production, head, owner, name, exc_info=True)
        return None, [], 0
    if compare_ahead_count(compare) <= 0:
        return False, [], 0
    pending, count = _pending_tuple(compare)
    return True, pending, count


def _compare_to_production(
    client: Any,
    owner: str,
    name: str,
    baseline_sha: str,
    production: str,
    *,
    uncertain_on_compare_error: bool = False,
) -> Tuple[Optional[bool], List[Dict[str, str]], int]:
    """Ahead flag and pending commits for ``baseline_sha...production``.

    Production that is not ahead of the baseline (same commit, or reset behind
    it) is not ahead. A compare error reports ahead with an empty list, unless
    ``uncertain_on_compare_error`` is set — then the flag stays unset so the
    caller can try another baseline.
    """
    from bigas.resources.devops.prepare import compare_ahead_count

    try:
        branch_sha = client.get_ref_sha(owner, name, production)
    except Exception:
        logger.warning("Could not read %s on %s/%s", production, owner, name, exc_info=True)
        return None, [], 0
    if not branch_sha or branch_sha == baseline_sha:
        return False, [], 0
    try:
        compare = client.compare_refs(owner, name, baseline_sha, production)
    except Exception:
        logger.warning(
            "Could not list commits since the last deploy of %s/%s", owner, name, exc_info=True
        )
        if uncertain_on_compare_error:
            return None, [], 0
        return True, [], 0
    if not isinstance(compare, dict):
        logger.warning(
            "Compare of %s...%s on %s/%s returned no payload",
            baseline_sha,
            production,
            owner,
            name,
        )
        if uncertain_on_compare_error:
            return None, [], 0
        return True, [], 0
    if compare_ahead_count(compare) <= 0:
        return False, [], 0
    pending, count = _pending_tuple(compare)
    return True, pending, count


def _workflow_ahead(
    client: Any,
    owner: str,
    name: str,
    workflows: List[str],
    production: str,
    *,
    project_key: str = "",
) -> Tuple[Optional[bool], List[Dict[str, str]], int]:
    """True when the production branch is not the commit of the latest successful deploy.

    The commits since that successful run are the next deploy. A compare
    against a workflow-run SHA that fails still reports ahead and an empty
    list, because the branch tip already differed from that SHA.

    Prefer a Bigas-stored deploy SHA (one compare) when it belongs to this
    repo. Deploys started outside Bigas do not update that SHA, so this check
    stays on the last Bigas production deploy until Bigas deploys again. If
    the stored SHA cannot be compared, fall through to
    ``_newest_deploy_sha_from_runs``: unfiltered list first (avoids the
    ``branch=`` omit quirk), then ``branch=production`` if that page had no
    production run.
    """
    target_repo = f"{owner}/{name}"
    if project_key:
        try:
            from bigas.deploy_baseline_store import get_deploy_baseline_sha

            stored = get_deploy_baseline_sha(project_key, repo=target_repo)
        except Exception:
            logger.warning(
                "Could not read stored deploy baseline for %s", project_key, exc_info=True
            )
            stored = ""
        if stored:
            ahead, pending, count = _compare_to_production(
                client,
                owner,
                name,
                stored,
                production,
                uncertain_on_compare_error=True,
            )
            if ahead is not None:
                return ahead, pending, count
            logger.warning(
                "Stored deploy baseline for %s could not be compared to %s; using workflow runs",
                project_key,
                production,
            )

    names = [item for item in workflows if item and "eas-preview" not in item]
    if not names:
        return None, [], 0
    newest_at = ""
    newest_sha = ""
    saw = False
    for workflow in names:
        try:
            sha, at = _newest_deploy_sha_from_runs(
                client, owner, name, workflow, production
            )
        except Exception:
            continue
        saw = True
        if not sha:
            continue
        if at >= newest_at:
            newest_at = at
            newest_sha = sha
    if not saw:
        return None, [], 0
    if not newest_sha:
        pending, count = _pending_from_branch(client, owner, name, production)
        if count is None:
            return True, [], 0
        return True, pending, count
    return _compare_to_production(client, owner, name, newest_sha, production)


def _cross_repo_baseline_ref(client: Any, owner: str, name: str) -> str:
    """Git ref for the last known production deploy on a cross-repo product.

    Prefer a ``deploy-app-`` prerelease marker (stamped after a successful
    Bigas deploy), then the newest semver GitHub release.
    """
    try:
        marker = client.latest_release_with_prefix(owner, name, "deploy-app-")
    except Exception:
        logger.warning(
            "Could not read deploy-app marker for %s/%s", owner, name, exc_info=True
        )
        marker = None
    if isinstance(marker, dict):
        tag = str(marker.get("tag_name") or "").strip()
        if tag:
            return tag
    latest = latest_github_release(client, f"{owner}/{name}")
    if not latest:
        return ""
    return str(latest.get("tag") or latest.get("version") or "").strip()


def _tag_ahead(
    client: Any, owner: str, name: str, production: str
) -> Tuple[Optional[bool], List[Dict[str, str]], int]:
    """App repo whose deploy workflow lives in another repo.

    Compare production to the latest ``deploy-app-`` marker or semver release.
    With no baseline yet, recent production commits are the first deploy.
    A failed commit list leaves ``ahead`` unset. An empty branch is not ahead.
    """
    from bigas.resources.devops.prepare import compare_ahead_count

    ref = _cross_repo_baseline_ref(client, owner, name)
    if not ref:
        pending, count = _pending_from_branch(client, owner, name, production)
        if count is None:
            return None, [], 0
        if count <= 0:
            return False, [], 0
        return True, pending, count
    try:
        compare = client.compare_refs(owner, name, ref, production)
    except Exception:
        logger.warning("Could not compare %s to %s", ref, production, exc_info=True)
        return None, [], 0
    if compare_ahead_count(compare) <= 0:
        return False, [], 0
    pending, count = _pending_tuple(compare)
    return True, pending, count


def _staging_ahead(client: Any, key: str) -> tuple:
    from bigas.plugins.gpw import staging_envs
    from bigas.resources.devops.prepare import compare_ahead_count

    env = staging_envs().get(key)
    if not env or "/" not in (getattr(env, "repo", "") or ""):
        return None, "", [], 0
    owner, name = env.repo.split("/", 1)
    try:
        compare = client.compare_refs(owner, name, env.production_branch, env.candidate_branch)
    except Exception:
        logger.warning("Could not compare staging for %s", key, exc_info=True)
        return None, env.repo, [], 0
    if compare_ahead_count(compare) <= 0:
        return False, env.repo, [], 0
    pending, count = _pending_tuple(compare)
    return True, env.repo, pending, count


def _client() -> Any:
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        return None
    from bigas.resources.devops.github_actions import GitHubActionsClient

    try:
        return GitHubActionsClient(token)
    except ValueError:
        return None


def _cache_key(spec: Dict[str, Any]) -> str:
    return "|".join(
        [
            (spec.get("key") or "").upper(),
            str(spec.get("mode") or ""),
            str(spec.get("release_mode") or ""),
            str(spec.get("version") or ""),
            "1" if spec.get("need_latest") else "0",
        ]
    )


def _cache_get(key: str) -> Optional[Dict[str, Any]]:
    with _lock:
        hit = _cache.get(key)
        if not hit:
            return None
        stored_at, value = hit
        if time.monotonic() - stored_at > _TTL_SEC:
            return None
        return value


def _cache_set(key: str, value: Dict[str, Any]) -> None:
    with _lock:
        _cache[key] = (time.monotonic(), value)
