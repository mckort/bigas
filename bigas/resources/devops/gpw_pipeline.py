"""Rehearsal on a real staging environment, then production deploy.

This is separate from versioned ``prepare deploy PROJECT VERSION`` (a git
branch such as ``staging-0.2.3`` merged to ``main``). A staging environment
is a stack the chat can build, update, and tear down.

Projects are listed in ``DEFAULT_STAGING_ENVS``. ``BIGAS_STAGING_ENV_MAP``
(JSON object) adds or replaces entries. With one configured project,
``prepare staging`` is enough. With several, name the key:
``prepare staging KEY`` where KEY is a portfolio ``staging_environments`` entry.

Each entry reviews a candidate branch against ``production``,
build staging from the live production image plus a database copy, then
deploy only after a green rehearsal. Maintenance stays on until the
post-deploy check is green.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_POLL_TIMEOUT_SEC = 90 * 60
_WORKFLOW_PHASES = (
    "prepare_staging",
    "update_staging",
    "teardown",
    "backup",
    "deploy_production",
)
_STAGING_VERB_RE = re.compile(
    r"\b(?P<verb>prepare\s+staging|update\s+staging|teardown\s+staging)\b"
    r"(?:\s+(?P<key>[A-Za-z][A-Za-z0-9_-]*))?",
    re.I,
)
_PREPARE_DEPLOY_RE = re.compile(
    r"\bprepare\s+deploy(?:\s+(?P<key>[A-Za-z][A-Za-z0-9_-]*))?(?:\s+(?P<rest>\S+))?",
    re.I,
)
_PROJECT_KEY_RE = re.compile(r"[A-Z0-9]+(?:[-_][A-Z0-9]+)*")


@dataclass(frozen=True)
class StagingEnv:
    project_key: str
    repo: str
    candidate_branch: str
    production_branch: str
    staging_url: str
    production_url: str
    workflows: Dict[str, str]


def _gpw_workflows() -> Dict[str, str]:
    return {
        "prepare_staging": "prepare-staging.yml",
        "update_staging": "update-staging.yml",
        "teardown": "teardown-staging.yml",
        "backup": "backup-production.yml",
        "deploy_production": "deploy-production.yml",
    }


_AUTOFIX_PHASES = {"update_staging", "deploy_production"}


def _staging_env_from_spec(key: str, spec: Dict[str, Any]) -> Optional[StagingEnv]:
    repo = str(spec.get("repo") or "").strip()
    if not repo:
        return None
    workflows = spec.get("workflows")
    if isinstance(workflows, dict) and workflows:
        wf = {str(k): str(v) for k, v in workflows.items() if v}
    else:
        wf = _gpw_workflows()
    return StagingEnv(
        project_key=key,
        repo=repo,
        candidate_branch=str(spec.get("candidate_branch") or "develop").strip() or "develop",
        production_branch=str(spec.get("production_branch") or "production").strip()
        or "production",
        staging_url=str(spec.get("staging_url") or "").strip(),
        production_url=str(spec.get("production_url") or "").strip(),
        workflows=wf,
    )


def default_staging_envs() -> Dict[str, StagingEnv]:
    from bigas.portfolio import staging_environment_specs

    configured: Dict[str, StagingEnv] = {}
    for key, spec in staging_environment_specs().items():
        env = _staging_env_from_spec(key, spec)
        if env:
            configured[key] = env
    return configured


_VERB_TO_COMMAND = {
    "prepare staging": "prepare_staging",
    "update staging": "update_staging",
    "teardown staging": "teardown",
}


def keep_maintenance(*, health_ok: bool) -> bool:
    """Maintenance stays up until the post-deploy check is green."""
    return not health_ok


def _normalize_key(value: str) -> str:
    return (value or "").strip().upper()


def _key_token(token: str) -> str:
    key = _normalize_key(token)
    if key and _PROJECT_KEY_RE.fullmatch(key):
        return key
    return ""


def _env_from_mapping(key: str, item: Any) -> Optional[StagingEnv]:
    project_key = _normalize_key(key)
    if not isinstance(item, dict) or not project_key:
        return None
    if not _key_token(project_key):
        logger.warning("Staging env %s has an invalid project key", project_key)
        return None
    workflows_raw = item.get("workflows") if isinstance(item.get("workflows"), dict) else {}
    workflows: Dict[str, str] = {}
    for phase in _WORKFLOW_PHASES:
        raw_val = workflows_raw.get(phase)
        if not isinstance(raw_val, str):
            logger.warning(
                "Staging env %s has invalid workflow mapping for %s", project_key, phase
            )
            return None
        name = raw_val.strip()
        if not name:
            logger.warning("Staging env %s is missing workflow filename for %s", project_key, phase)
            return None
        workflows[phase] = name
    repo = str(item.get("repo") or "").strip()
    if "/" not in repo:
        logger.warning("Staging env %s needs repo owner/name", project_key)
        return None
    return StagingEnv(
        project_key=project_key,
        repo=repo,
        candidate_branch=str(item.get("candidate_branch") or "develop").strip(),
        production_branch=str(item.get("production_branch") or "main").strip(),
        staging_url=str(item.get("staging_url") or "").strip(),
        production_url=str(item.get("production_url") or "").strip(),
        workflows=workflows,
    )


def staging_envs() -> Dict[str, StagingEnv]:
    """Portfolio staging environments, plus JSON overrides from BIGAS_STAGING_ENV_MAP."""
    out = dict(default_staging_envs())
    raw = (os.environ.get("BIGAS_STAGING_ENV_MAP") or "").strip()
    if not raw:
        return out
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("BIGAS_STAGING_ENV_MAP is not valid JSON")
        return out
    if not isinstance(parsed, dict):
        logger.warning("BIGAS_STAGING_ENV_MAP must be a JSON object")
        return out
    for key, item in parsed.items():
        env = _env_from_mapping(str(key), item)
        if env:
            out[env.project_key] = env
    return out


def _default_staging_project_key() -> str:
    envs = staging_envs()
    if not envs:
        return ""
    if len(envs) == 1:
        return next(iter(envs.keys()))
    return next(iter(sorted(envs.keys())), "")


def _owner_name(env: StagingEnv) -> tuple:
    owner, name = env.repo.split("/", 1)
    return owner, name


def parse_staging_command(text: str) -> tuple:
    """Return ``(command, project_key)``. Command is empty when this is not a staging-env request."""
    blob = text or ""
    deploy = _PREPARE_DEPLOY_RE.search(blob)
    if deploy:
        key = _key_token(deploy.group("key") or "")
        rest = (deploy.group("rest") or "").strip().rstrip(".,!?;:")
        if rest or not key or key not in staging_envs():
            return "", ""
        return "prepare_deploy", key
    match = _STAGING_VERB_RE.search(blob)
    if not match:
        return "", ""
    command = _VERB_TO_COMMAND[re.sub(r"\s+", " ", match.group("verb").lower())]
    return command, _key_token(match.group("key") or "")


def resolve_staging_env(project_key: str) -> tuple:
    """Return ``(env, error)``. A missing key uses the only configured environment."""
    envs = staging_envs()
    key = _normalize_key(project_key)
    if key:
        env = envs.get(key)
        if env:
            return env, ""
        known = ", ".join(f"**{name}**" for name in envs) or "none"
        return None, f"**{key}** has no staging environment. Configured: {known}."
    if len(envs) == 1:
        return next(iter(envs.values())), ""
    if not envs:
        return None, "No staging environments are configured."
    known = ", ".join(f"**{name}**" for name in envs)
    example = next(iter(envs))
    return None, (
        "Which project? Name it, for example **prepare staging "
        f"{example}**. Configured: {known}."
    )


def is_gpw_command(text: str) -> bool:
    command, _key = parse_staging_command(text)
    return bool(command)


def list_gpw_command_shortcuts() -> list:
    """One composer group per configured staging environment."""
    from bigas.portfolio import brand_name

    groups = []
    for env in staging_envs().values():
        key = env.project_key
        groups.append(
            {
                "key": key,
                "name": brand_name(key) or key,
                "commands": [
                    {"label": "Prepare staging", "prompt": f"prepare staging {key}"},
                    {"label": "Update staging", "prompt": f"update staging {key}"},
                    {"label": "Teardown staging", "prompt": f"teardown staging {key}"},
                    {"label": "Prepare deploy", "prompt": f"prepare deploy {key}"},
                ],
            }
        )
    return groups


def parse_gpw_command(text: str) -> str:
    command, _key = parse_staging_command(text)
    return command


def _store():
    from bigas.chat.db import get_chat_store

    return get_chat_store()


def post_staging_status(message: str) -> None:
    """Discord devops channel and the Activity feed. Not the devops chat thread."""
    import os

    from bigas.discord_webhook import post_to_discord

    text = (message or "").strip()
    if not text:
        return
    url = (
        (os.environ.get("DISCORD_WEBHOOK_URL_DEVOPS") or "").strip()
        or (os.environ.get("DISCORD_WEBHOOK_URL_CTO") or "").strip()
    )
    post_to_discord(url, text, chat_agent_id="devops", mirror_thread=False)


def _post(
    thread_id: Optional[str],
    content: str,
    *,
    status: Optional[str] = None,
    project_key: Optional[str] = None,
) -> None:
    if not thread_id or not (content or "").strip():
        return
    from bigas.resources.devops.progress_messages import pipeline_metadata

    _store().add_message(
        thread_id,
        role="assistant",
        content=content.strip(),
        metadata=pipeline_metadata(
            status=status, project_key=project_key or _default_staging_project_key()
        ),
    )


def _complete_progress(
    thread_id: Optional[str], *, project_key: Optional[str] = None
) -> None:
    if not thread_id:
        return
    from bigas.resources.devops.progress_messages import complete_pipeline_progress

    complete_pipeline_progress(
        _store(), thread_id, project_key=project_key or _default_staging_project_key()
    )


def _thread(thread_id: Optional[str]) -> Dict[str, Any]:
    if not thread_id:
        return {}
    return _store().get_thread(thread_id) or {}


def _patch(thread_id: Optional[str], **fields: Any) -> None:
    if not thread_id or not hasattr(_store(), "patch_thread"):
        return
    _store().patch_thread(thread_id, **fields)


def pending_gpw_action(thread_id: Optional[str]) -> Optional[Dict[str, Any]]:
    from bigas.resources.devops.pipeline import _all_pendings

    for pending in _all_pendings(thread_id).values():
        if isinstance(pending, dict) and pending.get("kind") == "gpw":
            return pending
    return None


def _rehearsal(thread_id: Optional[str]) -> Dict[str, Any]:
    data = _thread(thread_id).get("gpw_rehearsal")
    return dict(data) if isinstance(data, dict) else {}


def _set_rehearsal(thread_id: Optional[str], payload: Dict[str, Any]) -> None:
    _patch(thread_id, gpw_rehearsal=payload)


def _github():
    from bigas.resources.devops.service import _github_client

    return _github_client()


def _require_staging_env(env: Optional[StagingEnv]) -> StagingEnv:
    if env is not None:
        return env
    configured = staging_envs()
    if len(configured) == 1:
        return next(iter(configured.values()))
    if len(configured) == 0:
        raise ValueError("No staging environments are configured.")
    default_key = _default_staging_project_key()
    if default_key and default_key in configured:
        return configured[default_key]
    raise ValueError(
        "Staging environment is required when multiple projects are configured."
    )


def review_candidate(
    env: Optional[StagingEnv] = None,
    *,
    phase: str = "initial",
    previous_review: Optional[str] = None,
) -> Dict[str, Any]:
    """Review the candidate branch against production. Returns shas and whether it may proceed.

    The first pass is a release gate. After an autofix merges, pass phase=\"post_autofix\"
    and the previous review so the next pass only checks those blockers and
    important findings.
    """
    from bigas.resources.cto.autofix.heuristics import review_is_ready_to_merge
    from bigas.resources.cto.pr_review.chunks import review_compare_diff
    from bigas.resources.cto.pr_review.service import PRReviewService

    env = _require_staging_env(env)
    prior = (previous_review or "").strip() or None
    if phase in {"post_autofix", "prepare_staging_post"} and prior is not None:
        review_phase = "prepare_staging_post"
    else:
        review_phase = "prepare_staging"
    client = _github()
    owner, name = _owner_name(env)
    compare = client.compare_refs(owner, name, env.production_branch, env.candidate_branch)
    ahead = int(compare.get("ahead_by") or 0)
    production_sha = client.get_ref_sha(owner, name, env.production_branch)
    candidate_sha = client.get_ref_sha(owner, name, env.candidate_branch)
    if ahead <= 0:
        return {
            "ok": False,
            "reason": (
                f"`{env.candidate_branch}` is not ahead of `{env.production_branch}`. "
                "Nothing new to stage."
            ),
            "production_sha": production_sha,
            "candidate_sha": candidate_sha,
        }
    diff = client.get_compare_diff(owner, name, env.production_branch, env.candidate_branch)
    service = PRReviewService()
    review_repo = env.repo
    body = review_compare_diff(
        diff,
        phase=review_phase,
        review_slice=lambda slice_diff, instructions: service.review(
            slice_diff,
            instructions=instructions,
            phase=review_phase,
            previous_review=prior if review_phase == "prepare_staging_post" else None,
            repo=review_repo,
        ).text,
    ).strip()
    ready = review_is_ready_to_merge(staging_fix_review(body))
    pr = client.find_open_pull_request(
        owner, name, head=env.candidate_branch, base=env.production_branch
    )
    return {
        "ok": ready,
        "review": body,
        "production_sha": production_sha,
        "candidate_sha": candidate_sha,
        "pr_number": (pr or {}).get("number"),
        "pr_url": (pr or {}).get("html_url") or "",
    }


# Safety valve for the fix-agent prompt. A merged slice review stays far below this.
_REVIEW_EXCERPT_MAX = 100_000


def _review_excerpt(body: str) -> str:
    text = (body or "").strip() or "(empty review)"
    if len(text) <= _REVIEW_EXCERPT_MAX:
        return text
    return text[:_REVIEW_EXCERPT_MAX] + "\n\n... (review truncated for the fix agent)\n"


def staging_fix_review(body: str) -> str:
    """Keep Blockers and Important. Prepare staging does not autofix Minor."""
    from bigas.resources.cto.autofix.heuristics import (
        _section_bodies,
        _section_has_findings,
    )

    sections = _section_bodies(body or "")
    if not sections:
        return (body or "").strip()

    def _kept(name: str) -> str:
        text = sections.get(name, "")
        if not _section_has_findings(text):
            return "None."
        return text.strip()

    return (
        "### Blockers\n"
        + _kept("blockers")
        + "\n\n### Important\n"
        + _kept("important")
        + "\n\n### Minor\nNone."
    )


def _prepare_staging_fix_instructions(env: StagingEnv) -> str:
    return (
        f"This is a release-gate review of {env.candidate_branch} against "
        f"{env.production_branch} for {env.project_key}, not a failed deploy log. "
        "Fix the Blockers and Important items in the excerpt. Do not fix Minor, and "
        "do not search for extra issues.\n"
        "Do not add a second enum member that repeats an existing value "
        "(COMMITTED next to COMMITED crashes import). If an alias is needed, "
        "assign it after the class.\n"
        "Do not change a third-party script or stylesheet URL unless the diff "
        "shows the current URL is gone.\n"
        "Open a normal pull request, not a draft. Do not merge it. "
        "Do not deploy and do not touch production."
    )


def _launch_note(launched: Dict[str, Any], *, on_branch: str = "") -> str:
    url = (launched.get("agent_url") or launched.get("pr_url") or "").strip()
    if on_branch:
        return f"Autofix started on `{on_branch}`{(': ' + url) if url else '.'}"
    return f"Autofix started on the open PR{(': ' + url) if url else '.'}"


def _launch_review_autofix(env: StagingEnv, result: Dict[str, Any]) -> Dict[str, Any]:
    """Start one autofix round. A skipped launch is not reported as started."""
    repo = env.repo
    pr_number = _safe_pr_number(result.get("pr_number"))
    body = staging_fix_review(result.get("review") or "")
    if pr_number:
        from bigas.resources.cto.autofix.service import AutofixService

        launched = AutofixService().run(
            repo=repo,
            pr_number=pr_number,
            review_body=body,
        )
        launched = dict(launched or {})
        started = bool(launched.get("launched")) and not launched.get("skipped")
        note = _launch_note(launched) if started else ""
        return {
            **launched,
            "launched": started,
            "note": note,
            "pr_number": pr_number,
            "follows_new_pr": False,
        }
    from bigas.resources.cto.deploy_hotfix import launch_failed_deploy_fix

    launched = launch_failed_deploy_fix(
        repo=repo,
        failures=[
            {
                "workflow": "prepare-staging review",
                "run_id": "",
                "conclusion": "review",
                "excerpt": _review_excerpt(body),
            }
        ],
        starting_ref=env.candidate_branch,
        extra_instructions=_prepare_staging_fix_instructions(env),
    )
    launched = dict(launched or {})
    if "launched" in launched:
        started = bool(launched.get("launched")) and not launched.get("skipped")
    else:
        started = bool(launched.get("agent_id") or launched.get("agent_url"))
    return {
        **launched,
        "launched": started,
        "note": _launch_note(launched, on_branch=env.candidate_branch) if started else "",
        "pr_number": None,
        "follows_new_pr": True,
    }


def dispatch_gpw_workflow(
    phase: str,
    inputs: Optional[Dict[str, str]] = None,
    *,
    env: Optional[StagingEnv] = None,
) -> Dict[str, Any]:
    from bigas.resources.devops.service import dispatch_workflow

    env = _require_staging_env(env)
    workflow = env.workflows[phase]
    client = _github()
    owner, name = _owner_name(env)
    ref = client.get_default_branch(owner, name)
    return dispatch_workflow(repo=env.repo, workflow=workflow, ref=ref, inputs=inputs or None)


def _set_gpw_deploy_poll(
    thread_id: Optional[str],
    payload: Optional[Dict[str, Any]],
    *,
    project_key: Optional[str] = None,
) -> None:
    """Write one GPW poll into the shared deploy-poll map."""
    from bigas.resources.devops.pipeline import _set_deploy_poll

    if payload is None:
        slot = (project_key or "").strip() or "_"
        _set_deploy_poll(thread_id, None, project_key=slot)
        return
    _set_deploy_poll(
        thread_id,
        payload,
        project_key=project_key or payload.get("project_key"),
    )


def _load_thread_deploy_poll(
    thread_id: Optional[str], project_key: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    from bigas.resources.devops.pipeline import _all_deploy_polls, _deploy_poll

    if project_key:
        found = _deploy_poll(thread_id, project_key)
        return found if isinstance(found, dict) else None
    polls = _all_deploy_polls(thread_id)
    for value in polls.values():
        if isinstance(value, dict) and value.get("kind") == "gpw":
            return value
    if len(polls) == 1:
        only = next(iter(polls.values()))
        return only if isinstance(only, dict) else None
    legacy = _thread(thread_id).get("pending_deploy_poll")
    return legacy if isinstance(legacy, dict) else None


def _begin_poll(
    thread_id: Optional[str],
    *,
    env: StagingEnv,
    phase: str,
    run: Dict[str, Any],
    production_sha: str = "",
    candidate_sha: str = "",
) -> Dict[str, Any]:
    _set_gpw_deploy_poll(
        thread_id,
        {
            "kind": "gpw",
            "phase": phase,
            "project_key": env.project_key,
            "repo": env.repo,
            "triggered": [
                {
                    "workflow": run.get("workflow") or env.workflows.get(phase) or phase,
                    "run_id": run.get("run_id"),
                    "html_url": run.get("html_url") or "",
                }
            ],
            "production_sha": production_sha,
            "candidate_sha": candidate_sha,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_lines": [],
            "failed_runs": [],
            "done_run_ids": [],
        },
    )
    url = run.get("html_url") or ""
    run_id = run.get("run_id") or "?"
    _post(
        thread_id,
        f"Workflow `{run.get('workflow') or phase}` run #{run_id} is running"
        + (f" — {url}" if url else ".")
        + "\n\nI'll post here when it finishes.",
        status="in_progress",
    )
    return {
        "status": "in_progress",
        "active": True,
        "summary": f"{phase} started",
        "deploy_poll_active": True,
    }


def _safe_pr_number(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    try:
        text = str(value).strip()
        if not text.isdigit():
            return None
        number = int(text)
        return number if number > 0 else None
    except (ValueError, TypeError):
        return None


def _pr_number_from_url(url: str) -> Optional[int]:
    match = re.search(r"/pull/(\d+)", url or "")
    if not match:
        return None
    return _safe_pr_number(match.group(1))


def _gpw_in_progress_poll(**extra: Any) -> Dict[str, Any]:
    return {
        "status": "in_progress",
        "active": True,
        "deploy_poll_active": True,
        **extra,
    }


def _clear_gpw_poll(
    thread_id: Optional[str], project_key: Optional[str] = None
) -> None:
    """Drop GPW poll slots. Product deploy polls on the same thread stay."""
    from bigas.resources.devops.pipeline import _all_deploy_polls

    from bigas.portfolio import normalize_project_key

    wanted = normalize_project_key(project_key) if (project_key or "").strip() else ""
    polls = _all_deploy_polls(thread_id) if thread_id else {}
    slots = []
    for map_key, value in polls.items():
        if not isinstance(value, dict) or value.get("kind") != "gpw":
            continue
        slot = normalize_project_key(value.get("project_key") or map_key) or str(map_key or "_")
        map_slot = normalize_project_key(map_key) or str(map_key or "_")
        if wanted and slot != wanted and map_slot != wanted:
            continue
        if slot not in slots:
            slots.append(slot)
    if not slots:
        if not wanted or wanted == "_":
            _set_gpw_deploy_poll(thread_id, None, project_key="_")
        return
    for slot in slots:
        _set_gpw_deploy_poll(thread_id, None, project_key=slot)


_GPW_FOLLOWUP_PHASES = ("review_autofix_followup", "review_after_fix_merge")


def _claim_gpw_followup(thread_id: str, poll: Dict[str, Any], phase: str) -> bool:
    """Claim a finished poll before slow review work.

    Later polls, including after the chat is reopened, wait on this claim
    instead of repeating the same message.
    """
    slot = (poll.get("project_key") or "").strip() or "_"
    current = _load_thread_deploy_poll(thread_id, slot)
    if not isinstance(current, dict):
        legacy = _thread(thread_id).get("pending_deploy_poll")
        current = legacy if isinstance(legacy, dict) else None
    if not isinstance(current, dict):
        return False
    if (current.get("phase") or "") != (poll.get("phase") or ""):
        return False
    if (current.get("started_at") or "") != (poll.get("started_at") or ""):
        return False
    if (current.get("agent_id") or "") != (poll.get("agent_id") or ""):
        return False
    claimed = dict(current)
    claimed["phase"] = phase
    _set_gpw_deploy_poll(thread_id, claimed, project_key=slot)
    return True


def _stop_staging_review(
    thread_id: Optional[str],
    message: str,
    *,
    project_key: Optional[str] = None,
) -> Dict[str, Any]:
    _complete_progress(thread_id)
    _clear_gpw_poll(thread_id, project_key=project_key)
    _post(thread_id, message)
    return {"status": "complete", "active": False, "summary": message}


def _review_preview(env: StagingEnv, reviewed: Dict[str, Any], *, final: bool = False) -> str:
    preview = (reviewed.get("review") or "").strip()
    if len(preview) > 1200:
        preview = preview[:1200] + "…"
    pr_url = (reviewed.get("pr_url") or "").strip()
    if pr_url:
        review_link = f"Full review: {pr_url}"
    else:
        owner, name = _owner_name(env)
        compare_url = (
            f"https://github.com/{owner}/{name}/compare/"
            f"{env.production_branch}...{env.candidate_branch}"
        )
        review_link = f"Full diff: {compare_url}"
    built = "was not built." if final else "was not built yet."
    parts = [f"Review is not clean, so staging {built}"]
    if preview:
        parts.append(preview)
    parts.append(review_link)
    return "\n\n".join(parts)


def _post_staging_review_comment(repo: str, pr_number: int, body: str) -> None:
    text = (body or "").strip()
    if not pr_number or not text or "/" not in repo:
        return
    try:
        from bigas.resources.cto.pr_review.github_client import (
            BIGAS_REVIEW_MARKER,
            GitHubPRCommentClient,
        )

        owner, name = repo.split("/", 1)
        GitHubPRCommentClient(token=(os.environ.get("GITHUB_TOKEN") or "").strip()).post_or_update_pr_comment(
            owner=owner,
            repo=name,
            pr_number=pr_number,
            body=text,
            marker=BIGAS_REVIEW_MARKER,
        )
    except Exception:
        logger.warning(
            "Could not post prepare-staging review on %s#%s",
            repo,
            pr_number,
            exc_info=True,
        )


def _autofix_counts(repo: str, pr_number: Optional[Any]) -> tuple:
    pr_number = _safe_pr_number(pr_number)
    if not pr_number or "/" not in (repo or ""):
        return 0, 0
    try:
        from bigas.resources.cto.pr_review.github_client import GitHubPRCommentClient

        owner, name = repo.split("/", 1)
        client = GitHubPRCommentClient(token=(os.environ.get("GITHUB_TOKEN") or "").strip())
        return client.count_autofix_rounds(owner, name, pr_number)
    except Exception:
        logger.warning(
            "Could not count autofix rounds for %s#%s",
            repo,
            pr_number,
            exc_info=True,
        )
        return 0, 0


def _review_allows_staging(
    env: StagingEnv,
    reviewed: Dict[str, Any],
    *,
    rounds_started: int = 0,
) -> bool:
    """Clean review, or leftover nits after the same autofix budget prepare deploy uses.

    Branch compares often have no open pull request, so the agent-start log stays
    at zero. rounds_started is the prepare-staging round counter and counts
    toward that same budget.
    """
    if reviewed.get("merged"):
        return False
    if reviewed.get("ok"):
        return True
    body = (reviewed.get("review") or "").strip()
    if not body or (reviewed.get("reason") or "").strip():
        return False
    from bigas.resources.cto.autofix.heuristics import review_is_ready_to_merge

    autofix_count, minor_count = _autofix_counts(env.repo, reviewed.get("pr_number"))
    try:
        rounds = max(0, int(rounds_started or 0))
    except (TypeError, ValueError):
        rounds = 0
    return review_is_ready_to_merge(
        body,
        autofix_count=max(autofix_count, rounds),
        minor_autofix_count=minor_count,
    )


def _dispatch_after_clean_review(
    thread_id: Optional[str], env: StagingEnv, reviewed: Dict[str, Any]
) -> Dict[str, Any]:
    production_sha = reviewed.get("production_sha") or ""
    candidate_sha = reviewed.get("candidate_sha") or ""
    _set_rehearsal(
        thread_id,
        {
            "project_key": env.project_key,
            "candidate_sha": candidate_sha,
            "production_sha": production_sha,
            "staging_ready": False,
            "updated_ok": False,
            "updated_sha": "",
        },
    )
    try:
        run = dispatch_gpw_workflow(
            "prepare_staging",
            {"production_sha": production_sha, "candidate_sha": candidate_sha},
            env=env,
        )
    except Exception as exc:
        logger.exception("Prepare-staging dispatch failed for %s", env.project_key)
        return _stop_staging_review(
            thread_id,
            f"Could not start prepare-staging: {exc}",
            project_key=env.project_key,
        )
    _post(
        thread_id,
        "Review is clean. Building a full staging environment from production "
        f"`{production_sha[:7]}`, including a copy of the production database.",
    )
    return _begin_poll(
        thread_id,
        env=env,
        phase="prepare_staging",
        run=run,
        production_sha=production_sha,
        candidate_sha=candidate_sha,
    )


def _begin_review_autofix_poll(
    thread_id: Optional[str],
    env: StagingEnv,
    launched: Dict[str, Any],
    *,
    follows_new_pr: bool,
    rounds_started: int,
    review_body: str = "",
    cooldown_until: str = "",
) -> Dict[str, Any]:
    pr_number = _safe_pr_number(launched.get("pr_number"))
    started_at = datetime.now(timezone.utc).isoformat()
    if cooldown_until and thread_id:
        current = _load_thread_deploy_poll(thread_id, env.project_key) or {}
        if not (isinstance(current, dict) and current.get("kind") == "gpw"):
            legacy = _thread(thread_id).get("pending_deploy_poll") or {}
            if isinstance(legacy, dict) and legacy.get("kind") == "gpw":
                current = legacy
        if isinstance(current, dict) and current.get("started_at"):
            started_at = current["started_at"]
    _set_gpw_deploy_poll(
        thread_id,
        {
            "kind": "gpw",
            "phase": "review_autofix",
            "project_key": env.project_key,
            "repo": env.repo,
            "agent_id": (launched.get("agent_id") or "").strip(),
            "run_id": launched.get("run_id") or "",
            "pr_number": pr_number,
            "pr_url": (launched.get("pr_url") or "").strip(),
            "follows_new_pr": bool(follows_new_pr),
            "rounds_started": rounds_started,
            "pending_review_body": review_body or "",
            "cooldown_until": cooldown_until,
            "started_at": started_at,
            "triggered": [],
        },
    )
    return {
        "status": "in_progress",
        "active": True,
        "summary": "Review autofix started",
        "deploy_poll_active": True,
    }


def _handle_dirty_staging_review(
    thread_id: Optional[str],
    env: StagingEnv,
    reviewed: Dict[str, Any],
    *,
    rounds_started: int = 0,
    follows_new_pr: bool = False,
    announce: bool = True,
) -> Dict[str, Any]:
    from bigas.resources.cto.autofix.heuristics import autofix_max_iterations

    reason = (reviewed.get("reason") or "").strip()
    if reason and not (reviewed.get("review") or "").strip():
        return _stop_staging_review(thread_id, reason, project_key=env.project_key)
    if _review_allows_staging(env, reviewed, rounds_started=rounds_started):
        return _dispatch_after_clean_review(thread_id, env, reviewed)

    max_iters = autofix_max_iterations()
    if rounds_started >= max_iters:
        return _stop_staging_review(
            thread_id,
            _review_preview(env, reviewed, final=True)
            + "\n\n"
            + (
                f"Autofix stopped after {max_iters} rounds. "
                "Remaining findings need manual handling. Staging was not built."
            ),
            project_key=env.project_key,
        )
    preview = _review_preview(env, reviewed)

    pr_number = _safe_pr_number(reviewed.get("pr_number"))
    if pr_number:
        _post_staging_review_comment(env.repo, pr_number, reviewed.get("review") or "")
    try:
        launched = _launch_review_autofix(env, reviewed)
    except Exception as exc:
        logger.exception("Review autofix failed for %s", env.project_key)
        return _stop_staging_review(
            thread_id,
            _review_preview(env, reviewed, final=True)
            + f"\n\nCould not start autofix ({exc}).",
            project_key=env.project_key,
        )

    if launched.get("cooldown"):
        seconds = int(launched.get("cooldown_seconds") or 120)
        until = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
        _post(
            thread_id,
            f"Autofix is in a short cooldown. I'll try again in about {seconds}s.",
            status="in_progress",
        )
        return _begin_review_autofix_poll(
            thread_id,
            env,
            {
                "pr_number": pr_number,
                "pr_url": (reviewed.get("pr_url") or launched.get("pr_url") or ""),
            },
            follows_new_pr=follows_new_pr,
            rounds_started=rounds_started,
            review_body=reviewed.get("review") or "",
            cooldown_until=until,
        )

    if not launched.get("launched"):
        if launched.get("loop_protection"):
            loop_reason = (launched.get("reason") or "").strip() or format_loop_protection_message(
                autofix_count=int(launched.get("autofix_count") or rounds_started),
                max_iterations=int(launched.get("max_iterations") or max_iters),
            )
            return _stop_staging_review(
                thread_id,
                _review_preview(env, reviewed, final=True)
                + f"\n\nAutofix did not start ({loop_reason}).",
                project_key=env.project_key,
            )
        if launched.get("review_clean"):
            fix_pr_number = _safe_pr_number(reviewed.get("pr_number"))
            if follows_new_pr and fix_pr_number:
                return _merge_fix_pr_then_stage(
                    thread_id or "",
                    env,
                    {
                        "kind": "gpw",
                        "project_key": env.project_key,
                        "repo": env.repo,
                        "rounds_started": rounds_started,
                        "pr_number": fix_pr_number,
                        "pr_url": reviewed.get("pr_url") or "",
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    },
                    fix_pr_number,
                    (reviewed.get("pr_url") or "").strip(),
                )
            if not reviewed.get("candidate_sha"):
                try:
                    reviewed = review_candidate(env)
                except Exception as exc:
                    logger.exception("Prepare-staging re-review failed for %s", env.project_key)
                    return _stop_staging_review(
                        thread_id, f"Review failed: {exc}", project_key=env.project_key
                    )
            return _dispatch_after_clean_review(thread_id, env, reviewed)
        skip_reason = (launched.get("reason") or "skipped").strip()
        return _stop_staging_review(
            thread_id,
            _review_preview(env, reviewed, final=True)
            + f"\n\nAutofix did not start ({skip_reason}).",
            project_key=env.project_key,
        )

    next_round = rounds_started + 1
    target = (launched.get("note") or "Autofix started.").strip()
    if announce:
        message = (
            f"{preview}\n\n{target}\n"
            f"I'll review the updated pull request and continue, up to {max_iters} rounds."
        )
    else:
        message = (
            f"Review still has findings. Autofix round {next_round}/{max_iters}. {target}\n"
            "I'll review again when it finishes."
        )
    _post(thread_id, message, status="in_progress")
    sticky_new_pr = follows_new_pr or bool(launched.get("follows_new_pr"))
    return _begin_review_autofix_poll(
        thread_id,
        env,
        launched,
        follows_new_pr=sticky_new_pr,
        rounds_started=next_round,
        review_body=reviewed.get("review") or "",
    )


def _start_prepare_staging(thread_id: Optional[str], env: StagingEnv) -> Dict[str, Any]:
    _post(
        thread_id,
        f"Reviewing `{env.candidate_branch}` against `{env.production_branch}` "
        f"for **{env.project_key}** before building staging.",
        status="in_progress",
    )
    try:
        reviewed = review_candidate(env)
    except Exception as exc:
        logger.exception("Prepare-staging review failed for %s", env.project_key)
        return _stop_staging_review(
            thread_id, f"Review failed: {exc}", project_key=env.project_key
        )
    if not reviewed.get("ok"):
        return _handle_dirty_staging_review(thread_id, env, reviewed)
    return _dispatch_after_clean_review(thread_id, env, reviewed)


def _same_rehearsal(rehearsal: Dict[str, Any], env: StagingEnv) -> bool:
    stored = _normalize_key(str(rehearsal.get("project_key") or ""))
    if stored:
        return stored == env.project_key
    if len(staging_envs()) == 1:
        return True
    default_key = _default_staging_project_key()
    return bool(default_key and env.project_key == default_key)


def staging_stack_answers(env: StagingEnv) -> bool:
    """True when the staging URL is being served, including a maintenance page.

    A connection failure means the stack is gone. An HTTP status, even 503,
    means update can deploy onto it without copying the production database.
    """
    url = (env.staging_url or "").strip()
    if not url:
        return False
    from bigas.resources.devops.service import check_website_health

    try:
        result = check_website_health(url)
        if not isinstance(result, dict):
            return False
        if result.get("is_healthy"):
            return True
        return result.get("http_status") is not None
    except Exception:
        logger.warning(
            "Staging reachability check failed for %s", env.project_key, exc_info=True
        )
        return False


def _remember_live_staging(thread_id: Optional[str], env: StagingEnv) -> Dict[str, Any]:
    """Record the live stack so this chat can update it without a new prepare."""
    client = _github()
    owner, name = _owner_name(env)
    candidate = client.get_ref_sha(owner, name, env.candidate_branch)
    try:
        production = client.get_ref_sha(owner, name, env.production_branch)
    except Exception:
        logger.warning(
            "Could not read %s while adopting live staging for %s",
            env.production_branch,
            env.project_key,
            exc_info=True,
        )
        production = ""
    rehearsal = {
        "project_key": env.project_key,
        "candidate_sha": candidate,
        "production_sha": production,
        "staging_ready": True,
        "updated_ok": False,
        "updated_sha": "",
    }
    _set_rehearsal(thread_id, rehearsal)
    return rehearsal


def _start_update_staging(thread_id: Optional[str], env: StagingEnv) -> Dict[str, Any]:
    rehearsal = _rehearsal(thread_id)
    adopted_live = False
    if not rehearsal.get("staging_ready") or not _same_rehearsal(rehearsal, env):
        if not staging_stack_answers(env):
            _post(
                thread_id,
                f"Staging for **{env.project_key}** is not ready. Run **prepare staging {env.project_key}** "
                "first so the environment matches production, including the database copy.",
            )
            return {"status": "complete", "summary": "Staging not prepared."}
        try:
            rehearsal = _remember_live_staging(thread_id, env)
        except Exception as exc:
            _post(
                thread_id,
                f"Could not adopt live staging for **{env.project_key}**: {exc}",
            )
            return {"status": "complete", "summary": str(exc)}
        adopted_live = True
    candidate_sha = rehearsal.get("candidate_sha") or ""
    if adopted_live:
        _post(
            thread_id,
            f"Staging is already up at {env.staging_url}. "
            f"Updating `{candidate_sha[:7]}` without copying the database again.",
        )
    else:
        try:
            client = _github()
            owner, name = _owner_name(env)
            current = client.get_ref_sha(owner, name, env.candidate_branch)
        except Exception as exc:
            _post(thread_id, f"Could not read `{env.candidate_branch}`: {exc}")
            return {"status": "complete", "summary": str(exc)}
        if current != candidate_sha:
            _post(
                thread_id,
                f"`{env.candidate_branch}` moved (`{candidate_sha[:7]}` → `{current[:7]}`). "
                "Staging stays up. Updating it to the new tip instead of copying the database again.",
            )
            candidate_sha = current
            rehearsal["candidate_sha"] = current
            _set_rehearsal(thread_id, rehearsal)
    try:
        run = dispatch_gpw_workflow("update_staging", {"image_sha": candidate_sha}, env=env)
    except Exception as exc:
        logger.exception("Update-staging dispatch failed for %s", env.project_key)
        _post(thread_id, f"Could not start update-staging: {exc}")
        return {"status": "complete", "summary": str(exc)}
    _post(
        thread_id,
        f"Updating staging to `{candidate_sha[:7]}`, including migrations. "
        "Maintenance is on until the post-deploy check is green.",
        status="in_progress",
    )
    return _begin_poll(
        thread_id,
        env=env,
        phase="update_staging",
        run=run,
        production_sha=rehearsal.get("production_sha") or "",
        candidate_sha=candidate_sha,
    )


def _ask(
    thread_id: Optional[str],
    action: str,
    *,
    env: StagingEnv,
    candidate_sha: str = "",
) -> Dict[str, Any]:
    from bigas.resources.devops.pipeline import _set_pending

    _set_pending(
        thread_id,
        {
            "kind": "gpw",
            "action": action,
            "project_key": env.project_key,
            "candidate_sha": candidate_sha,
        },
    )
    return {"status": "complete", "summary": f"Waiting to confirm {action}."}


def _start_teardown(thread_id: Optional[str], env: StagingEnv) -> Dict[str, Any]:
    where = f" ({env.staging_url})" if env.staging_url else ""
    _post(
        thread_id,
        f"This destroys the staging stack for **{env.project_key}**{where}. "
        "Production is not touched. State and manual secrets stay, "
        f"so the next **prepare staging {env.project_key}** can build it again.\n\n"
        "Reply **yes** to tear staging down.",
    )
    return _ask(thread_id, "teardown", env=env)


def _start_prepare_deploy(thread_id: Optional[str], env: StagingEnv) -> Dict[str, Any]:
    rehearsal = _rehearsal(thread_id)
    if not rehearsal.get("updated_ok") or not _same_rehearsal(rehearsal, env):
        _post(
            thread_id,
            f"There is no green staging rehearsal for **{env.project_key}**. "
            f"Run **prepare staging {env.project_key}**, then **update staging {env.project_key}**, "
            "and log in on staging before preparing a production deploy.",
        )
        return {"status": "complete", "summary": "No rehearsal."}
    candidate_sha = rehearsal.get("updated_sha") or ""
    try:
        client = _github()
        owner, name = _owner_name(env)
        current = client.get_ref_sha(owner, name, env.candidate_branch)
    except Exception as exc:
        _post(thread_id, f"Could not read `{env.candidate_branch}`: {exc}")
        return {"status": "complete", "summary": str(exc)}
    if current != candidate_sha:
        _post(
            thread_id,
            f"`{env.candidate_branch}` moved after the rehearsal "
            f"(`{candidate_sha[:7]}` → `{current[:7]}`). "
            f"Run **update staging {env.project_key}** again before production.",
        )
        return {"status": "complete", "summary": "candidate branch moved"}
    try:
        run = dispatch_gpw_workflow("backup", {"candidate_sha": candidate_sha}, env=env)
    except Exception as exc:
        logger.exception("Production backup dispatch failed for %s", env.project_key)
        _post(thread_id, f"Could not start the production backup: {exc}")
        return {"status": "complete", "summary": str(exc)}
    _post(
        thread_id,
        f"Rehearsal for `{candidate_sha[:7]}` is green. Taking a production database backup "
        "before I ask you to deploy.",
        status="in_progress",
    )
    return _begin_poll(
        thread_id,
        env=env,
        phase="backup",
        run=run,
        production_sha=rehearsal.get("production_sha") or "",
        candidate_sha=candidate_sha,
    )


def _env_from_record(record: Dict[str, Any]) -> Optional[StagingEnv]:
    key = _normalize_key(str(record.get("project_key") or ""))
    if not key:
        return None
    return staging_envs().get(key)


def _confirm(thread_id: Optional[str], pending: Dict[str, Any]) -> Dict[str, Any]:
    action = pending.get("action") or ""
    env = _env_from_record(pending) or _env_from_record(_rehearsal(thread_id))
    if env is None:
        only = list(staging_envs().values())
        env = only[0] if len(only) == 1 else None
    from bigas.resources.devops.pipeline import _set_pending

    if env is None:
        _set_pending(thread_id, None, project_key=pending.get("project_key"))
        _post(thread_id, "That confirmation is not tied to a staging environment anymore.")
        return {"status": "complete", "summary": "Missing staging environment."}
    _set_pending(thread_id, None, project_key=env.project_key)
    if action == "teardown":
        try:
            run = dispatch_gpw_workflow("teardown", {"confirm": "yes"}, env=env)
        except Exception as exc:
            _post(thread_id, f"Could not start teardown: {exc}")
            return {"status": "complete", "summary": str(exc)}
        _post(thread_id, "Tearing down staging.", status="in_progress")
        return _begin_poll(thread_id, env=env, phase="teardown", run=run)
    if action == "deploy":
        candidate_sha = pending.get("candidate_sha") or _rehearsal(thread_id).get("updated_sha") or ""
        try:
            run = dispatch_gpw_workflow(
                "deploy_production",
                {"image_sha": candidate_sha},
                env=env,
            )
        except Exception as exc:
            _post(thread_id, f"Could not start the production deploy: {exc}")
            return {"status": "complete", "summary": str(exc)}
        _post(
            thread_id,
            f"Maintenance is on for **{env.project_key}**. Deploying, migrating, then running the "
            "post-deploy check. Maintenance comes off only if that check is green.",
            status="in_progress",
        )
        return _begin_poll(
            thread_id,
            env=env,
            phase="deploy_production",
            run=run,
            candidate_sha=candidate_sha,
            production_sha=_rehearsal(thread_id).get("production_sha") or "",
        )
    _post(thread_id, "Nothing is waiting for a confirmation.")
    return {"status": "complete", "summary": "No pending staging action."}


def run_gpw_pipeline(*, thread_id: Optional[str], user_message: str) -> Dict[str, Any]:
    from bigas.resources.devops.pipeline import is_cancel, is_confirm

    from bigas.resources.devops.pipeline import (
        _resolve_pending_for_reply,
        _set_pending,
        run_chat_deploy_pipeline,
    )

    if is_cancel(user_message) or is_confirm(user_message):
        resolved, err = _resolve_pending_for_reply(
            thread_id, user_message, confirm=is_confirm(user_message)
        )
        if err:
            _post(thread_id, err)
            return {"status": "complete", "summary": err}
        if resolved and resolved.get("kind") == "gpw":
            if is_cancel(user_message):
                _set_pending(thread_id, None, project_key=resolved.get("project_key"))
                _complete_progress(thread_id)
                _post(thread_id, "Cancelled. Nothing was changed.")
                return {"status": "complete", "summary": "Cancelled."}
            return _confirm(thread_id, resolved)
        if resolved:
            return run_chat_deploy_pipeline(
                thread_id=thread_id,
                user_message=user_message,
                _from_gpw=True,
            )

    command, project_key = parse_staging_command(user_message)
    if not command:
        names = ", ".join(f"**{key}**" for key in staging_envs()) or "none"
        _post(
            thread_id,
            "Say **prepare staging**, **update staging**, **teardown staging**, "
            f"or **prepare deploy** plus a project. Configured: {names}.",
        )
        return {"status": "complete", "summary": "Unknown staging command."}
    env, error = resolve_staging_env(project_key)
    if error or env is None:
        _post(thread_id, error or "No staging environment.")
        return {"status": "complete", "summary": error or "No staging environment."}
    if command == "prepare_staging":
        return _start_prepare_staging(thread_id, env)
    if command == "update_staging":
        return _start_update_staging(thread_id, env)
    if command == "teardown":
        return _start_teardown(thread_id, env)
    if command == "prepare_deploy":
        return _start_prepare_deploy(thread_id, env)
    return {"status": "complete", "summary": "Unknown staging command."}


def _env_for_poll(poll: Dict[str, Any]) -> Optional[StagingEnv]:
    env = _env_from_record(poll)
    if env is None and len(staging_envs()) == 1:
        env = next(iter(staging_envs().values()))
    if env is None:
        repo = str(poll.get("repo") or "").strip()
        matches = [item for item in staging_envs().values() if item.repo == repo]
        if len(matches) == 1:
            env = matches[0]
    return env


def _env_for_finish(poll: Dict[str, Any], rehearsal: Dict[str, Any]) -> Optional[StagingEnv]:
    env = _env_for_poll(poll)
    if env is None:
        env = _env_from_record(rehearsal)
    return env


def _resolve_missing_gpw_run_id(poll: Dict[str, Any]) -> Optional[int]:
    """Find a workflow run id when dispatch returned before GitHub registered the run."""
    triggered = poll.get("triggered") or []
    item = triggered[0] if triggered else {}
    phase = (poll.get("phase") or "").strip()
    env = _env_for_poll(poll)
    workflow = (item.get("workflow") or (env.workflows.get(phase) if env else "") or "").strip()
    if not workflow or env is None:
        return None
    started = _parse_started(poll.get("started_at") or "")
    slack = timedelta(seconds=30)
    try:
        client = _github()
        owner, name = _owner_name(env)
        branch = client.get_default_branch(owner, name)
        runs = client.list_workflow_runs(owner, name, workflow, branch=branch, limit=10)
    except Exception as exc:
        logger.warning("Could not list workflow runs for %s: %s", workflow, exc)
        return None
    for run in runs:
        created = _parse_started(run.get("created_at") or "")
        if created + slack < started:
            continue
        run_id = run.get("id")
        if run_id:
            return int(run_id)
    return None


def _parse_started(value: str) -> datetime:
    text = (value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _finish_success(thread_id: str, poll: Dict[str, Any]) -> None:
    phase = poll.get("phase") or ""
    candidate = (poll.get("candidate_sha") or "").strip()
    production = (poll.get("production_sha") or "").strip()
    rehearsal = _rehearsal(thread_id)
    env = _env_for_finish(poll, rehearsal)
    staging_url = env.staging_url if env else ""
    production_url = env.production_url if env else ""
    production_branch = env.production_branch if env else "production"
    project_key = env.project_key if env else str(poll.get("project_key") or "")
    if phase == "prepare_staging":
        rehearsal.update(
            {
                "project_key": project_key or rehearsal.get("project_key") or "",
                "staging_ready": True,
                "production_sha": production or rehearsal.get("production_sha") or "",
                "candidate_sha": candidate or rehearsal.get("candidate_sha") or "",
                "updated_ok": False,
                "updated_sha": "",
            }
        )
        _set_rehearsal(thread_id, rehearsal)
        _post(
            thread_id,
            "Staging is up as a copy of production, including the database. "
            "DNS is set. The certificate can take up to 30 minutes before the site answers. "
            f"New code is not applied yet.\n\n{staging_url}",
        )
        return
    if phase == "update_staging":
        rehearsal.update(
            {
                "project_key": project_key or rehearsal.get("project_key") or "",
                "staging_ready": True,
                "updated_ok": True,
                "updated_sha": candidate or rehearsal.get("candidate_sha") or "",
                "candidate_sha": candidate or rehearsal.get("candidate_sha") or "",
            }
        )
        _set_rehearsal(thread_id, rehearsal)
        _post(
            thread_id,
            "Staging updated and the post-deploy check passed. Maintenance is off.\n\n"
            f"Log in at {staging_url}. The staging admin password is `ADMIN_PASSWORD` "
            "in Secret Manager for the staging project (it is not posted here). "
            "Accounts from the production database copy can also sign in.",
        )
        return
    if phase == "teardown":
        rehearsal.update({"staging_ready": False, "updated_ok": False, "updated_sha": ""})
        _set_rehearsal(thread_id, rehearsal)
        _post(thread_id, "Staging is torn down. Production was not changed.")
        return
    if phase == "backup":
        _post(
            thread_id,
            "Production database backup is done.\n\n"
            f"Deploy `{candidate[:7]}` to {production_url}? "
            "Maintenance goes on at the start and comes off only after a green post-deploy check.\n\n"
            "Reply **yes** to deploy, or **no** to stop.",
        )
        from bigas.resources.devops.pipeline import _set_pending

        _set_pending(
            thread_id,
            {
                "kind": "gpw",
                "action": "deploy",
                "project_key": project_key,
                "candidate_sha": candidate,
            },
        )
        return
    if phase == "deploy_production":
        if env is None:
            rehearsal.update({"staging_ready": False, "updated_ok": False, "updated_sha": ""})
            _set_rehearsal(thread_id, rehearsal)
            _post(
                thread_id,
                "Production deploy finished, but the target repository could not be determined "
                "from this poll (missing project key and repo). Rehearsal state was cleared. "
                "Check production manually and verify whether maintenance is still on.",
            )
            return
        note = ""
        try:
            client = _github()
            owner, name = _owner_name(env)
            if candidate:
                client.update_branch_ref(owner, name, production_branch, candidate, force=False)
                note = f"\n\nFast-forwarded `{production_branch}` to `{candidate[:7]}`."
        except Exception as exc:
            logger.exception("Production branch fast-forward failed for %s", project_key)
            note = (
                f"\n\nProduction is updated, but `{production_branch}` was not fast-forwarded: {exc}"
            )
        rehearsal.update({"staging_ready": False, "updated_ok": False, "updated_sha": ""})
        _set_rehearsal(thread_id, rehearsal)
        _post(
            thread_id,
            "Production deploy and post-deploy check passed. Maintenance is off.\n\n"
            f"{production_url}{note}",
        )
        return
    _post(thread_id, "Staging workflow finished.")


def _finish_failure(thread_id: str, poll: Dict[str, Any], failed_runs: list) -> None:
    phase = poll.get("phase") or ""
    lines = [f"The {poll.get('project_key') or 'staging'} workflow failed."]
    for item in failed_runs:
        url = item.get("html_url") or ""
        lines.append(
            f"- {item.get('workflow') or phase} #{item.get('run_id')} "
            f"{item.get('conclusion') or 'failure'}"
            + (f" — {url}" if url else "")
        )
    if phase in {"deploy_production", "update_staging"}:
        lines.append(
            "Maintenance stays on because the post-deploy check did not pass."
            if phase == "deploy_production"
            else "Staging maintenance stays on because the post-deploy check did not pass."
        )
    _post(thread_id, "\n".join(lines))
    if phase not in _AUTOFIX_PHASES:
        return
    env = _env_for_finish(poll, _rehearsal(thread_id))
    repo = (poll.get("repo") or (env.repo if env else "")).strip()
    branch = env.candidate_branch if env else "develop"
    project_key = env.project_key if env else str(poll.get("project_key") or "this project")
    if not repo:
        _post(thread_id, "Could not start autofix because the staging environment is unknown.")
        return
    try:
        from bigas.resources.cto.deploy_hotfix import launch_failed_deploy_fix
        from bigas.resources.devops.service import get_failed_run_excerpt

        enriched = []
        for item in failed_runs:
            row = dict(item)
            run_id = item.get("run_id")
            if run_id and not row.get("excerpt"):
                try:
                    fetched = get_failed_run_excerpt(repo=repo, run_id=int(run_id))
                    row["excerpt"] = (fetched.get("excerpt") or "")[:2500]
                except Exception as exc:
                    row["excerpt"] = f"(could not fetch logs: {exc})"
            enriched.append(row)
        launched = launch_failed_deploy_fix(
            repo=repo,
            failures=enriched or failed_runs,
            starting_ref=branch,
            extra_instructions=(
                f"This is {project_key}. "
                "Do not deploy, do not run terraform against production, and do not disable "
                f"maintenance mode. Open a pull request against {branch}."
            ),
        )
    except Exception as exc:
        logger.exception("Staging autofix launch failed")
        _post(thread_id, f"Could not start autofix ({exc}).")
        return
    url = (launched.get("agent_url") or "").strip()
    _post(
        thread_id,
        f"Autofix is looking at the failure and will open a PR on `{branch}`"
        + (f": {url}" if url else "."),
    )


def _poll_timed_out(poll: Dict[str, Any]) -> bool:
    started = _parse_started(poll.get("started_at") or "")
    return datetime.now(timezone.utc) >= started + timedelta(seconds=_POLL_TIMEOUT_SEC)


def _github_pr_client():
    from bigas.resources.cto.pr_review.github_client import GitHubPRCommentClient

    return GitHubPRCommentClient(token=(os.environ.get("GITHUB_TOKEN") or "").strip())


def _open_pr_for_branch(env: StagingEnv, branch: str) -> Optional[Dict[str, Any]]:
    head = (branch or "").strip()
    if not head:
        return None
    client = _github()
    owner, name = _owner_name(env)
    for base in (env.candidate_branch, env.production_branch):
        if not base or base == head:
            continue
        found = client.find_open_pull_request(owner, name, head=head, base=base)
        if found:
            return found
    return None


def _review_fix_pull_request(
    env: StagingEnv, pr_number: int, *, phase: str = "post_autofix"
) -> Dict[str, Any]:
    from bigas.resources.cto.autofix.heuristics import review_is_ready_to_merge
    from bigas.resources.cto.pr_review.service import PRReviewService

    owner, name = _owner_name(env)
    gh = _github_pr_client()
    pr = gh.get_pull_request(owner, name, pr_number)
    pr_url = (pr.get("html_url") or f"https://github.com/{env.repo}/pull/{pr_number}").strip()
    if pr.get("merged"):
        return {
            "ok": False,
            "merged": True,
            "review": "",
            "pr_number": pr_number,
            "pr_url": pr_url,
        }
    diff = gh.get_pr_diff(owner, name, pr_number)
    from bigas.resources.cto.pr_review.diff_context import expand_pr_diff

    diff = expand_pr_diff(gh, owner, name, pr_number, diff)
    body = PRReviewService().review(diff=diff, phase=phase, repo=env.repo).text
    autofix_count, minor_count = _autofix_counts(env.repo, pr_number)
    ready = review_is_ready_to_merge(
        body,
        autofix_count=autofix_count,
        minor_autofix_count=minor_count,
    )
    return {
        "ok": ready,
        "merged": False,
        "review": body,
        "pr_number": pr_number,
        "pr_url": pr_url,
        "production_sha": "",
        "candidate_sha": "",
    }


def _resolve_fix_pull_request(
    env: StagingEnv, poll: Dict[str, Any], status: Dict[str, Any]
) -> tuple:
    pr_url = (status.get("pr_url") or poll.get("pr_url") or "").strip()
    pr_number = _safe_pr_number(poll.get("pr_number")) or _pr_number_from_url(pr_url)
    if pr_number:
        return pr_number, pr_url
    branch = (status.get("branch_name") or "").strip()
    found = _open_pr_for_branch(env, branch)
    if not found:
        return None, pr_url
    number = _safe_pr_number(found.get("number"))
    url = (found.get("html_url") or pr_url).strip()
    return number, url


def _after_candidate_rereview(
    thread_id: str,
    env: StagingEnv,
    poll: Dict[str, Any],
    reviewed: Dict[str, Any],
) -> Dict[str, Any]:
    if (reviewed.get("reason") or "").strip() and not (reviewed.get("review") or "").strip():
        return _stop_staging_review(
            thread_id, reviewed["reason"], project_key=env.project_key
        )
    rounds_started = int(poll.get("rounds_started") or 0)
    if _review_allows_staging(env, reviewed, rounds_started=rounds_started):
        _clear_gpw_poll(thread_id, project_key=env.project_key)
        return _dispatch_after_clean_review(thread_id, env, reviewed)
    return _handle_dirty_staging_review(
        thread_id,
        env,
        reviewed,
        rounds_started=rounds_started,
        follows_new_pr=False,
        announce=False,
    )


def _merge_fix_pr_then_stage(
    thread_id: str, env: StagingEnv, poll: Dict[str, Any], pr_number: int, pr_url: str
) -> Dict[str, Any]:
    from bigas.resources.cto.pr_review.github_client import (
        GitHubMergeNotReadyError,
        GitHubPRCommentError,
    )

    owner, name = _owner_name(env)
    gh = _github_pr_client()
    try:
        current = gh.get_pull_request(owner, name, pr_number)
        if current.get("draft"):
            gh.mark_pull_request_ready_for_review(
                owner, name, pr_number, node_id=current.get("node_id")
            )
    except Exception:
        logger.warning(
            "Could not mark staging fix PR %s ready for review", pr_number, exc_info=True
        )
    try:
        gh.merge_pull_request(owner, name, pr_number, merge_method="squash")
    except GitHubMergeNotReadyError:
        try:
            gh.enable_pull_request_auto_merge(owner, name, pr_number, merge_method="squash")
        except Exception as exc:
            logger.warning("Could not enable auto-merge on staging fix PR: %s", exc)
        _post(
            thread_id,
            f"Fix PR is clean. Waiting for required checks, then GitHub will merge {pr_url}",
            status="in_progress",
        )
        _set_gpw_deploy_poll(
            thread_id,
            {
                **poll,
                "phase": "wait_fix_merge",
                "pr_number": pr_number,
                "pr_url": pr_url,
                "agent_id": "",
                "started_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        return _gpw_in_progress_poll()
    except GitHubPRCommentError as exc:
        return _stop_staging_review(
            thread_id, f"Could not merge the fix PR: {exc}", project_key=env.project_key
        )
    _post(thread_id, f"Merged the fix PR into `{env.candidate_branch}`: {pr_url}")
    return _review_candidate_after_fix_merge(thread_id, env, poll)


def _review_candidate_after_fix_merge(
    thread_id: str, env: StagingEnv, poll: Dict[str, Any]
) -> Dict[str, Any]:
    previous = (poll.get("pending_review_body") or "").strip()
    try:
        reviewed = review_candidate(
            env,
            phase="post_autofix",
            previous_review=previous or None,
        )
    except Exception as exc:
        logger.exception("Prepare-staging re-review failed for %s", env.project_key)
        return _stop_staging_review(
            thread_id, f"Review failed: {exc}", project_key=env.project_key
        )
    return _after_candidate_rereview(thread_id, env, poll, reviewed)


def _continue_after_review_autofix(
    thread_id: str, poll: Dict[str, Any], status: Dict[str, Any]
) -> Dict[str, Any]:
    env = _env_for_poll(poll)
    if env is None:
        return _stop_staging_review(
            thread_id,
            "Autofix finished, but the staging environment is unknown.",
            project_key=poll.get("project_key"),
        )
    follows_new_pr = bool(poll.get("follows_new_pr"))
    if follows_new_pr:
        pr_number, pr_url = _resolve_fix_pull_request(env, poll, status)
        if not pr_number:
            return _stop_staging_review(
                thread_id,
                "Autofix finished but did not open a pull request, so staging was not built.",
                project_key=poll.get("project_key"),
            )
        try:
            reviewed = _review_fix_pull_request(env, pr_number)
        except Exception as exc:
            logger.exception("Prepare-staging fix PR review failed for %s", env.project_key)
            return _stop_staging_review(
                thread_id, f"Review failed: {exc}", project_key=poll.get("project_key")
            )
        if reviewed.get("merged"):
            _post(thread_id, f"Fix PR already merged: {reviewed.get('pr_url') or pr_url}")
            return _review_candidate_after_fix_merge(thread_id, env, poll)
        _post_staging_review_comment(env.repo, pr_number, reviewed.get("review") or "")
        effective_pr_url = (pr_url or reviewed.get("pr_url") or "").strip()
        if _review_allows_staging(
            env,
            reviewed,
            rounds_started=int(poll.get("rounds_started") or 0),
        ):
            return _merge_fix_pr_then_stage(
                thread_id, env, poll, pr_number, effective_pr_url
            )
        reviewed["pr_number"] = pr_number
        reviewed["pr_url"] = effective_pr_url
        return _handle_dirty_staging_review(
            thread_id,
            env,
            reviewed,
            rounds_started=int(poll.get("rounds_started") or 0),
            follows_new_pr=True,
            announce=False,
        )

    return _review_candidate_after_fix_merge(thread_id, env, poll)


def _poll_review_autofix(thread_id: str, poll: Dict[str, Any]) -> Dict[str, Any]:
    if _poll_timed_out(poll):
        return _stop_staging_review(
            thread_id,
            "Prepare staging timed out waiting for autofix. "
            "Ask me to prepare staging again.",
            project_key=poll.get("project_key"),
        )
    agent_id = (poll.get("agent_id") or "").strip()
    if not agent_id:
        cooldown_until = (poll.get("cooldown_until") or "").strip()
        if cooldown_until and _parse_started(cooldown_until) > datetime.now(timezone.utc):
            return _gpw_in_progress_poll()
        env = _env_for_poll(poll)
        if env is None:
            return _stop_staging_review(
                thread_id,
                "Could not retry autofix because the staging environment is unknown.",
                project_key=poll.get("project_key"),
            )
        reviewed = {
            "review": poll.get("pending_review_body") or "",
            "pr_number": poll.get("pr_number"),
            "pr_url": poll.get("pr_url") or "",
        }
        return _handle_dirty_staging_review(
            thread_id,
            env,
            reviewed,
            rounds_started=int(poll.get("rounds_started") or 0),
            follows_new_pr=bool(poll.get("follows_new_pr")),
            announce=False,
        )

    from bigas.resources.cto.autofix.service import AutofixError, AutofixService

    try:
        status = AutofixService().poll_status(
            agent_id=agent_id, run_id=poll.get("run_id") or None
        )
    except AutofixError as exc:
        logger.warning("Prepare-staging autofix poll failed: %s", exc)
        return _gpw_in_progress_poll()
    if not status.get("done"):
        return _gpw_in_progress_poll()
    if not status.get("ok"):
        pr_url = (poll.get("pr_url") or status.get("pr_url") or "").strip()
        return _stop_staging_review(
            thread_id,
            f"Autofix failed ({status.get('status') or 'UNKNOWN'}). Staging was not built."
            + (f" {pr_url}" if pr_url else ""),
            project_key=poll.get("project_key"),
        )
    if not _claim_gpw_followup(thread_id, poll, "review_autofix_followup"):
        return {"status": "in_progress", "active": True}
    return _continue_after_review_autofix(thread_id, poll, status)


def _poll_wait_fix_merge(thread_id: str, poll: Dict[str, Any]) -> Dict[str, Any]:
    if _poll_timed_out(poll):
        return _stop_staging_review(
            thread_id,
            "Prepare staging timed out waiting for the fix PR to merge. "
            f"{poll.get('pr_url') or ''}".strip(),
            project_key=poll.get("project_key"),
        )
    env = _env_for_poll(poll)
    pr_number = _safe_pr_number(poll.get("pr_number"))
    if env is None or not pr_number:
        return _stop_staging_review(
            thread_id,
            "Could not keep waiting on the fix pull request.",
            project_key=poll.get("project_key"),
        )
    try:
        owner, name = _owner_name(env)
        pr = _github_pr_client().get_pull_request(owner, name, pr_number)
    except Exception as exc:
        logger.warning("Fix PR poll failed: %s", exc)
        return _gpw_in_progress_poll()
    if pr.get("merged"):
        if not _claim_gpw_followup(thread_id, poll, "review_after_fix_merge"):
            return {"status": "in_progress", "active": True}
        _post(thread_id, f"Fix PR merged: {poll.get('pr_url') or pr.get('html_url')}")
        return _review_candidate_after_fix_merge(thread_id, env, poll)
    if (pr.get("state") or "").lower() == "closed":
        return _stop_staging_review(
            thread_id,
            f"The fix PR was closed without merging. Staging was not built. {poll.get('pr_url') or ''}".strip(),
            project_key=poll.get("project_key"),
        )
    return _gpw_in_progress_poll()


def poll_gpw(thread_id: str, project_key: Optional[str] = None) -> Dict[str, Any]:
    """One client-driven poll step for a GPW workflow run."""
    from bigas.resources.devops.service import get_deployment_status

    poll = _load_thread_deploy_poll(thread_id, project_key)
    if not isinstance(poll, dict) or poll.get("kind") != "gpw":
        return {"status": "complete", "active": False}
    phase = (poll.get("phase") or "").strip()
    if phase in _GPW_FOLLOWUP_PHASES:
        if _poll_timed_out(poll):
            return _stop_staging_review(
                thread_id,
                "Prepare staging timed out during review follow-up. "
                "Ask me to prepare staging again.",
                project_key=poll.get("project_key"),
            )
        return {"status": "in_progress", "active": True}
    if phase == "review_autofix":
        return _poll_review_autofix(thread_id, poll)
    if phase == "wait_fix_merge":
        return _poll_wait_fix_merge(thread_id, poll)
    triggered = poll.get("triggered") or [{}]
    if not triggered[0].get("run_id"):
        resolved = _resolve_missing_gpw_run_id(poll)
        if resolved:
            item = dict(triggered[0])
            item["run_id"] = resolved
            if not item.get("workflow"):
                phase = (poll.get("phase") or "").strip()
                env = _env_for_poll(poll)
                item["workflow"] = (env.workflows.get(phase) if env else "") or phase
            triggered = [item]
            poll = {**poll, "triggered": triggered}
            _set_gpw_deploy_poll(thread_id, poll, project_key=poll.get("project_key") or "_")
        else:
            started = _parse_started(poll.get("started_at") or "")
            if datetime.now(timezone.utc) < started + timedelta(seconds=_POLL_TIMEOUT_SEC):
                return {"status": "in_progress", "active": True}
            _complete_progress(thread_id)
            _clear_gpw_poll(thread_id, project_key=poll.get("project_key"))
            _post(thread_id, "No GitHub Actions run id came back. Check the Actions tab.")
            return {"status": "complete", "active": False}

    item = triggered[0]
    run_id = int(item["run_id"])
    started = _parse_started(poll.get("started_at") or "")
    if datetime.now(timezone.utc) >= started + timedelta(seconds=_POLL_TIMEOUT_SEC):
        _complete_progress(thread_id)
        _clear_gpw_poll(thread_id, project_key=poll.get("project_key"))
        _post(thread_id, f"Timed out waiting for run #{run_id}. Check the Actions tab.")
        return {"status": "complete", "active": False}
    try:
        status = get_deployment_status(repo=poll.get("repo") or "", run_id=run_id)
    except Exception as exc:
        logger.warning("Staging workflow poll failed for run %s: %s", run_id, exc)
        return {"status": "in_progress", "active": True}
    if (status.get("workflow_status") or "").lower() != "completed":
        return {"status": "in_progress", "active": True}

    conclusion = (status.get("conclusion") or "unknown").lower()
    _complete_progress(thread_id)
    _clear_gpw_poll(thread_id, project_key=poll.get("project_key"))
    if conclusion == "success":
        _finish_success(thread_id, poll)
    else:
        failed = [
            {
                "workflow": item.get("workflow") or poll.get("phase"),
                "run_id": run_id,
                "conclusion": conclusion,
                "html_url": status.get("html_url") or item.get("html_url") or "",
            }
        ]
        _finish_failure(thread_id, poll, failed)
    return {"status": "complete", "active": False}
