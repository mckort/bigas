"""Resolve the Bigas reusable workflow pin (fork @ commit SHA).

Setup scripts run in a git clone, detect ``origin``, and persist
``BIGAS_WORKFLOW_SOURCE`` in ``.env``. Runtime reads that variable; this module
also supports ``DEPLOY_GIT_SHA`` when the ref is missing but the repo slug is known.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Mapping, Optional, Tuple

from bigas.setup_portfolio import github_repo

_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_MUTABLE_REFS = frozenset({"main", "master", "HEAD"})
_INSTALL_ROOT = Path(__file__).resolve().parents[1]
_PR_REVIEW_USES_RE = re.compile(
    r"""uses:\s*['"]?(?P<repo>[\w.-]+/[\w.-]+)/\.github/workflows/pr-review\.yml@(?P<ref>[^\s#'"]+)"""
)


class WorkflowSourceError(ValueError):
    """Could not resolve a pinned workflow source (never falls back to @main)."""


def parse_github_remote(url: str) -> Tuple[str, str]:
    """Parse a GitHub remote URL into ``(owner, repo_name)``.

    Raises ``ValueError`` when the URL is not a recognized GitHub remote.
    """
    slug = github_repo(url)
    if not slug or "/" not in slug:
        raise ValueError(f"not a GitHub remote: {url!r}")
    owner, name = slug.split("/", 1)
    return owner, name


def is_commit_sha(ref: str) -> bool:
    return bool(_SHA_RE.match((ref or "").strip()))


def is_mutable_workflow_ref(ref: str) -> bool:
    text = (ref or "").strip()
    if not text:
        return True
    if text in _MUTABLE_REFS:
        return True
    if is_commit_sha(text):
        return False
    # tags and branch names
    return True


def split_workflow_source(source: str) -> Tuple[str, str]:
    """Return ``(owner/repo, ref)`` from ``owner/repo@ref``."""
    raw = (source or "").strip()
    if not raw:
        return "", ""
    if "/.github/workflows/pr-review.yml@" in raw:
        repo_part, _, ref = raw.partition("/.github/workflows/pr-review.yml@")
        return repo_part.strip(), ref.strip()
    repo, _, ref = raw.partition("@")
    return repo.strip(), ref.strip()


def format_workflow_source(owner_repo: str, sha: str) -> str:
    owner_repo = (owner_repo or "").strip().strip("/")
    sha = (sha or "").strip()
    if not owner_repo or not sha:
        raise WorkflowSourceError("workflow source needs owner/repo and a full commit SHA")
    if not is_commit_sha(sha):
        raise WorkflowSourceError(f"workflow ref must be a 40-character commit SHA, got {sha!r}")
    return f"{owner_repo}@{sha.lower()}"


def parse_pr_review_uses(caller_yaml: str) -> Optional[Tuple[str, str]]:
    """Parse the active reusable ``uses:`` line from a product-repo caller workflow.

    Commented-out examples are ignored, and optional quotes around the value
    are not part of the repo or ref.
    """
    for line in (caller_yaml or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        code = stripped.split("#", 1)[0]
        match = _PR_REVIEW_USES_RE.search(code)
        if match:
            ref = match.group("ref").strip().strip("'\"")
            if ref:
                return match.group("repo"), ref
    return None


def get_git_origin_url(repo_dir: str | os.PathLike[str] = ".") -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        # Cloud Run / slim images often omit the git binary.
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def get_current_commit_sha(repo_dir: str | os.PathLike[str] = ".") -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip().lower()


def resolve_workflow_source(
    *,
    repo_dir: str | os.PathLike[str] = ".",
    env: Optional[Mapping[str, str]] = None,
    allow_mutable_ref: bool = False,
) -> str:
    """Return ``owner/repo@<full_sha>`` for reusable workflow wiring.

    Order: ``BIGAS_WORKFLOW_SOURCE`` env → git ``origin`` + ``HEAD`` →
    ``owner/repo`` from origin with ``DEPLOY_GIT_SHA``. A mutable
    ``@main`` / ``@master`` / ``@HEAD`` is replaced by ``DEPLOY_GIT_SHA`` when
    that value is a full commit, including when ``allow_mutable_ref`` is set.
    ``@main`` is returned only when ``allow_mutable_ref`` is set and no deploy
    SHA is available.
    """
    source_env = env if env is not None else os.environ
    explicit = (source_env.get("BIGAS_WORKFLOW_SOURCE") or "").strip()
    deploy_sha = (source_env.get("DEPLOY_GIT_SHA") or "").strip().lower()

    if explicit:
        repo, ref = split_workflow_source(explicit)
        if not repo:
            raise WorkflowSourceError(f"invalid BIGAS_WORKFLOW_SOURCE: {explicit!r}")
        if not ref:
            sha = get_current_commit_sha(repo_dir) or deploy_sha
            if not sha:
                raise WorkflowSourceError(
                    "BIGAS_WORKFLOW_SOURCE has no @ref and HEAD/DEPLOY_GIT_SHA is unavailable"
                )
            return format_workflow_source(repo, sha)
        if is_commit_sha(ref):
            return format_workflow_source(repo, ref)
        # Pin main/master/HEAD to the deployed commit before honoring a
        # mutable ref. Otherwise BIGAS_WORKFLOW_SOURCE=you/bigas@main wins
        # over DEPLOY_GIT_SHA whenever allow_mutable_ref is set.
        if ref in _MUTABLE_REFS and is_commit_sha(deploy_sha):
            return format_workflow_source(repo, deploy_sha)
        if allow_mutable_ref:
            return f"{repo}@{ref}"
        sha = deploy_sha if ref in _MUTABLE_REFS and deploy_sha else ""
        if sha:
            return format_workflow_source(repo, sha)
        raise WorkflowSourceError(
            f"BIGAS_WORKFLOW_SOURCE uses mutable ref @{ref}; pin a 40-character commit SHA"
        )

    origin = get_git_origin_url(repo_dir)
    if origin:
        slug = github_repo(origin)
        sha = get_current_commit_sha(repo_dir)
        if slug and sha:
            return format_workflow_source(slug, sha)

    if deploy_sha:
        origin = origin or get_git_origin_url(repo_dir)
        slug = github_repo(origin) if origin else ""
        if slug:
            return format_workflow_source(slug, deploy_sha)

    raise WorkflowSourceError(
        "cannot resolve workflow source: set BIGAS_WORKFLOW_SOURCE or run from a git clone with origin"
    )


def workflow_source_for_config(
    env: Mapping[str, str],
    *,
    repo_dir: str | os.PathLike[str] | None = None,
) -> str:
    """Best-effort source for CoreConfig when env may omit BIGAS_WORKFLOW_SOURCE.

    Git lookups use this install's directory, not the process cwd. An empty
    string means neither env, git, nor ``DEPLOY_GIT_SHA`` could produce
    ``owner/repo@<sha>`` (typical of a container image with the variable unset).
    """
    root = _INSTALL_ROOT if repo_dir is None else repo_dir
    explicit = (env.get("BIGAS_WORKFLOW_SOURCE") or "").strip()
    try:
        return resolve_workflow_source(repo_dir=root, env=env)
    except WorkflowSourceError:
        if explicit:
            return explicit
        return ""


def connected_product_repos(env: Mapping[str, str]) -> list[str]:
    """Unique GitHub slugs from portfolio env maps (product + deploy repos)."""
    from bigas.core.config_utils import env_text, parse_mapping_env

    repos: set[str] = set()
    for var in ("BIGAS_JIRA_PROJECT_REPO_MAP", "BIGAS_DEPLOY_REPO_MAP"):
        for _key, slug in parse_mapping_env(
            env_text(env, var),
            module="core",
            var_name=var,
            strict=bool(str(env.get(var) or "").strip()),
        ).items():
            text = (slug or "").strip()
            if "/" in text:
                repos.add(text)
    return sorted(repos)