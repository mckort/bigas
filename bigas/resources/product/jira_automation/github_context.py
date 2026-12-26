"""Fetch lightweight GitHub repo context for research prompts."""

from __future__ import annotations

import base64
import logging
import os
from typing import List, Optional

import requests

logger = logging.getLogger(__name__)

MAX_AGENT_FILE_CHARS = 24_000


def safe_repo_path(path: str) -> str:
    """Return a relative repo path, or empty when the path is unsafe."""
    raw = (path or "").strip().lstrip("/")
    if not raw or raw.startswith("~"):
        return ""
    parts = [part for part in raw.replace("\\", "/").split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts):
        return ""
    return "/".join(parts)


class GitHubContextError(RuntimeError):
    pass


class GitHubRepoContext:
    def __init__(self, token: Optional[str] = None, *, timeout_s: int = 30):
        self._token = (token or os.environ.get("GITHUB_TOKEN") or "").strip()
        self._timeout_s = timeout_s
        self._session = requests.Session()
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "bigas-jira-automation",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        self._session.headers.update(headers)

    def fetch_context(self, repo: str, *, query_hints: Optional[List[str]] = None) -> str:
        """
        Return a text bundle: README excerpt + top-level tree + optional code search hits.
        Soft-fails into a short note if GitHub is unavailable.
        """
        repo = (repo or "").strip().strip("/")
        if not repo or "/" not in repo:
            return "(No GitHub repo configured for this Jira project.)"

        parts: List[str] = [f"Repository: {repo}"]
        try:
            readme = self._get_readme(repo)
            if readme:
                parts.append("## README (excerpt)\n" + readme[:6000])
        except Exception as e:
            logger.warning("GitHub README fetch failed for %s: %s", repo, e)
            parts.append(f"(README unavailable: {e})")

        try:
            tree = self._get_top_level_paths(repo)
            if tree:
                parts.append("## Top-level paths\n" + "\n".join(f"- {p}" for p in tree[:80]))
        except Exception as e:
            logger.warning("GitHub tree fetch failed for %s: %s", repo, e)

        hints = [h.strip() for h in (query_hints or []) if (h or "").strip()]
        if hints and self._token:
            try:
                hits = self._code_search(repo, hints[:3])
                if hits:
                    parts.append("## Code search hits\n" + "\n".join(hits))
            except Exception as e:
                logger.warning("GitHub code search failed for %s: %s", repo, e)

        if not self._token:
            parts.append(
                "(GITHUB_TOKEN not set — private repos and code search may be unavailable.)"
            )
        return "\n\n".join(parts)

    def search_code(self, repo: str, query: str) -> str:
        """Code-search hits as markdown paths the agent can open with read_file."""
        repo = (repo or "").strip().strip("/")
        hint = (query or "").strip()
        if not repo or "/" not in repo:
            return "(No GitHub repo configured.)"
        if not hint:
            return "(empty search query)"
        if not self._token:
            return "(GITHUB_TOKEN not set — code search unavailable.)"
        try:
            hits = self._code_search(repo, [hint])
        except Exception as e:
            logger.warning("GitHub code search failed for %s: %s", repo, e)
            return f"(code search failed: {e})"
        if not hits:
            return "(no code search hits)"
        return "\n".join(hits)

    def read_file(self, repo: str, path: str, *, ref: str = "") -> str:
        """UTF-8 file text at ref (default branch when omitted), or a short error note."""
        repo = (repo or "").strip().strip("/")
        safe = safe_repo_path(path)
        if not repo or "/" not in repo:
            return "(No GitHub repo configured.)"
        if not safe:
            return "(invalid path)"
        if not self._token:
            return "(GITHUB_TOKEN not set — cannot read private files.)"
        from urllib.parse import quote

        url = f"https://api.github.com/repos/{repo}/contents/{quote(safe, safe='/')}"
        try:
            branch = (ref or "").strip() or self._get_default_branch(repo)
            resp = self._session.get(url, params={"ref": branch}, timeout=self._timeout_s)
            if resp.status_code == 404:
                return f"(file not found: {safe})"
            if resp.status_code >= 400:
                return f"(read failed HTTP {resp.status_code})"
            data = resp.json() if resp.text else {}
        except Exception as e:
            logger.warning("GitHub read_file failed for %s:%s: %s", repo, safe, e)
            return f"(read failed: {e})"
        if isinstance(data, list):
            return f"(path is a directory: {safe})"
        if not isinstance(data, dict):
            return "(not a file)"
        if data.get("type") == "dir":
            return f"(path is a directory: {safe})"
        encoding = (data.get("encoding") or "").lower()
        content = data.get("content") or ""
        try:
            size = int(data.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if size > 200_000:
            return f"(file too large: {safe})"
        if encoding == "base64":
            try:
                raw = base64.b64decode(content).decode("utf-8", errors="replace")
            except Exception:
                return f"(could not decode {safe})"
        else:
            raw = str(content)
        text = raw if len(raw) <= MAX_AGENT_FILE_CHARS else raw[:MAX_AGENT_FILE_CHARS] + "\n…(truncated)"
        return f"File: {safe} @ {branch}\n\n{text}"

    def list_paths(self, repo: str, prefix: str = "") -> str:
        """Top-level paths, or children of prefix when GitHub returns a directory listing."""
        repo = (repo or "").strip().strip("/")
        if not repo or "/" not in repo:
            return "(No GitHub repo configured.)"
        safe = safe_repo_path(prefix) if prefix else ""
        if prefix and not safe:
            return "(invalid path)"
        if not safe:
            try:
                paths = self._get_top_level_paths(repo)
            except Exception as e:
                return f"(list failed: {e})"
            return "\n".join(f"- {p}" for p in paths[:80]) or "(empty tree)"
        if not self._token:
            return "(GITHUB_TOKEN not set — cannot list private paths.)"
        from urllib.parse import quote

        url = f"https://api.github.com/repos/{repo}/contents/{quote(safe, safe='/')}"
        try:
            branch = self._get_default_branch(repo)
            resp = self._session.get(url, params={"ref": branch}, timeout=self._timeout_s)
            if resp.status_code >= 400:
                return f"(list failed HTTP {resp.status_code})"
            data = resp.json() if resp.text else []
        except Exception as e:
            return f"(list failed: {e})"
        if isinstance(data, dict):
            return f"(path is a file: {safe})"
        if not isinstance(data, list):
            return "(empty listing)"
        lines = []
        for item in data[:80]:
            if not isinstance(item, dict):
                continue
            name = item.get("path") or item.get("name") or ""
            kind = item.get("type") or ""
            if name:
                lines.append(f"- {name}/" if kind == "dir" else f"- {name}")
        return "\n".join(lines) or "(empty listing)"

    def _get_readme(self, repo: str) -> str:
        url = f"https://api.github.com/repos/{repo}/readme"
        resp = self._session.get(url, timeout=self._timeout_s)
        if resp.status_code == 404:
            return ""
        if resp.status_code >= 400:
            raise GitHubContextError(f"readme {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        content = data.get("content") or ""
        encoding = (data.get("encoding") or "base64").lower()
        if encoding == "base64":
            raw = base64.b64decode(content).decode("utf-8", errors="replace")
        else:
            raw = str(content)
        return raw.strip()

    def _get_default_branch(self, repo: str) -> str:
        url = f"https://api.github.com/repos/{repo}"
        try:
            resp = self._session.get(url, timeout=self._timeout_s)
            if resp.status_code >= 400:
                return "main"
            data = resp.json() if resp.text else {}
        except Exception:
            return "main"
        if not isinstance(data, dict):
            return "main"
        return (data.get("default_branch") or "main").strip() or "main"

    def _get_top_level_paths(self, repo: str) -> List[str]:
        branch = self._get_default_branch(repo)
        url = f"https://api.github.com/repos/{repo}/git/trees/{branch}"
        resp = self._session.get(url, params={"recursive": "0"}, timeout=self._timeout_s)
        if resp.status_code >= 400:
            # try without recursive / alternate
            raise GitHubContextError(f"tree {resp.status_code}: {resp.text[:200]}")
        tree = resp.json().get("tree") or []
        paths = []
        for item in tree:
            path = item.get("path") or ""
            if path and "/" not in path:
                kind = item.get("type") or ""
                paths.append(f"{path}/" if kind == "tree" else path)
        return sorted(paths)

    def _code_search(self, repo: str, hints: List[str]) -> List[str]:
        lines: List[str] = []
        for hint in hints:
            q = f"{hint} repo:{repo}"
            resp = self._session.get(
                "https://api.github.com/search/code",
                params={"q": q, "per_page": 5},
                timeout=self._timeout_s,
            )
            if resp.status_code >= 400:
                continue
            items = resp.json().get("items") or []
            for it in items[:5]:
                path = it.get("path") or ""
                html = it.get("html_url") or ""
                lines.append(f"- `{path}` ({html})")
        return lines[:15]
