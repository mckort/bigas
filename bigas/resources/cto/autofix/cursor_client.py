"""Minimal Cursor Cloud Agents API client (HTTPS + Basic auth)."""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

import requests

logger = logging.getLogger(__name__)

CURSOR_API_BASE = "https://api.cursor.com/v1"
# Cursor sometimes returns HTTP 400 pr_resolution_failed when *its* GitHub
# fetch of the PR is rate-limited. Brief retries usually clear it.
_CURSOR_PR_RATE_LIMIT_RETRIES = 3
_CURSOR_PR_RATE_LIMIT_SLEEP_SECONDS = 20
# GET agent/run status can hit read timeouts; retry before failing autofix finalize.
# get_run_status issues two GETs (agent, then run). Worst case per call is
# retries * timeout + (retries - 1) * sleep. Both calls together must stay
# under the Actions finalize HTTP timeout (300s) so a client retry does not
# overlap a server retry that is still in flight.
_CURSOR_GET_RETRIES = 3
_CURSOR_GET_RETRY_SLEEP_SECONDS = 5
_CURSOR_GET_TIMEOUT_SECONDS = 30


class CursorCloudAgentError(RuntimeError):
    pass


def _is_pr_resolution_rate_limit(status_code: int, body: str) -> bool:
    if status_code != 400:
        return False
    text = (body or "").lower()
    return "pr_resolution_failed" in text or (
        "rate limited" in text and "pull request" in text
    )


class CursorCloudAgentClient:
    def __init__(self, api_key: str) -> None:
        key = (api_key or "").strip()
        if not key:
            raise ValueError("CURSOR_API_KEY is required")
        self._api_key = key

    def launch_pr_autofix(
        self,
        *,
        repo_url: str,
        pr_url: str,
        prompt_text: str,
        name: Optional[str] = None,
        model_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Launch a cloud agent against an existing PR head branch.

        Uses prUrl + workOnCurrentBranch so fixes land on the open PR.
        Does not auto-create a new PR and does not request reviewers.
        """
        payload: dict[str, Any] = {
            "prompt": {"text": prompt_text},
            "repos": [
                {
                    "url": repo_url,
                    "prUrl": pr_url,
                }
            ],
            "workOnCurrentBranch": True,
            "autoCreatePR": False,
            "skipReviewerRequest": True,
        }
        if name:
            payload["name"] = name[:100]
        if model_id:
            payload["model"] = {"id": model_id}

        return self._post_agent(payload, context=pr_url)

    def launch_implementation(
        self,
        *,
        repo_url: str,
        prompt_text: str,
        starting_ref: str = "main",
        name: Optional[str] = None,
        model_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Launch a cloud agent on a repo to implement work and open a new PR.

        Creates a Cursor-generated branch from starting_ref and sets autoCreatePR.
        """
        ref = (starting_ref or "main").strip() or "main"
        payload: dict[str, Any] = {
            "prompt": {"text": prompt_text},
            "repos": [
                {
                    "url": repo_url,
                    "startingRef": ref,
                }
            ],
            "workOnCurrentBranch": False,
            "autoCreatePR": True,
            "skipReviewerRequest": True,
        }
        if name:
            payload["name"] = name[:100]
        if model_id:
            payload["model"] = {"id": model_id}

        return self._post_agent(payload, context=repo_url)

    def _post_agent(self, payload: dict[str, Any], *, context: str) -> dict[str, Any]:
        last_error = ""
        for attempt in range(1, _CURSOR_PR_RATE_LIMIT_RETRIES + 1):
            try:
                resp = requests.post(
                    f"{CURSOR_API_BASE}/agents",
                    auth=(self._api_key, ""),
                    headers={"Content-Type": "application/json"},
                    json=payload,
                    timeout=60,
                )
            except requests.RequestException as e:
                raise CursorCloudAgentError(f"Cursor API request failed: {e}") from e

            if resp.status_code in (401, 403):
                raise CursorCloudAgentError(
                    f"Cursor API auth error {resp.status_code}: {resp.text[:300]}"
                )
            if resp.status_code >= 400:
                last_error = f"Cursor API error {resp.status_code}: {resp.text[:500]}"
                if (
                    _is_pr_resolution_rate_limit(resp.status_code, resp.text)
                    and attempt < _CURSOR_PR_RATE_LIMIT_RETRIES
                ):
                    logger.warning(
                        "Cursor PR resolution rate-limited for %s "
                        "(attempt %s/%s); retrying in %ss",
                        context,
                        attempt,
                        _CURSOR_PR_RATE_LIMIT_RETRIES,
                        _CURSOR_PR_RATE_LIMIT_SLEEP_SECONDS,
                    )
                    time.sleep(_CURSOR_PR_RATE_LIMIT_SLEEP_SECONDS)
                    continue
                raise CursorCloudAgentError(last_error)

            data = resp.json() if resp.text else {}
            agent = data.get("agent") or {}
            run = data.get("run") or {}
            agent_id = agent.get("id") or ""
            agent_url = agent.get("url") or (
                f"https://cursor.com/agents/{agent_id}" if agent_id else ""
            )
            logger.info(
                "Launched Cursor cloud agent %s for %s (run=%s)",
                agent_id,
                context,
                run.get("id"),
            )
            return {
                "agent_id": agent_id,
                "agent_url": agent_url,
                "run_id": run.get("id") or "",
                "raw": data,
            }

        raise CursorCloudAgentError(last_error or "Cursor API launch failed")

    def get_agent(self, agent_id: str) -> dict[str, Any]:
        aid = (agent_id or "").strip()
        if not aid:
            raise CursorCloudAgentError("agent_id is required")
        return self._get_json(f"{CURSOR_API_BASE}/agents/{aid}")

    def get_run(self, agent_id: str, run_id: str) -> dict[str, Any]:
        aid = (agent_id or "").strip()
        rid = (run_id or "").strip()
        if not aid or not rid:
            raise CursorCloudAgentError("agent_id and run_id are required")
        return self._get_json(f"{CURSOR_API_BASE}/agents/{aid}/runs/{rid}")

    def list_agents(
        self,
        *,
        limit: int = 100,
        cursor: Optional[str] = None,
        pr_url: Optional[str] = None,
        include_archived: bool = True,
    ) -> dict[str, Any]:
        """List cloud agents (newest first)."""
        params: dict[str, Any] = {
            "limit": max(1, min(int(limit or 100), 100)),
            "includeArchived": "true" if include_archived else "false",
        }
        if cursor:
            params["cursor"] = cursor
        if pr_url:
            params["prUrl"] = pr_url
        return self._get_json(f"{CURSOR_API_BASE}/agents", params=params)

    def get_usage(
        self,
        agent_id: str,
        *,
        run_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Token usage for an agent, optionally scoped to one run.

        GET /v1/agents/{id}/usage
        """
        aid = (agent_id or "").strip()
        if not aid:
            raise CursorCloudAgentError("agent_id is required")
        params: dict[str, Any] = {}
        if run_id:
            params["runId"] = (run_id or "").strip()
        return self._get_json(
            f"{CURSOR_API_BASE}/agents/{aid}/usage",
            params=params or None,
        )

    def get_run_status(
        self,
        *,
        agent_id: str,
        run_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Return normalized run status for polling.

        Terminal statuses: FINISHED, ERROR, CANCELLED, EXPIRED.
        """
        agent = self.get_agent(agent_id)
        rid = (run_id or "").strip() or (agent.get("latestRunId") or "").strip()
        if not rid:
            raise CursorCloudAgentError("No run_id available for agent")
        run = self.get_run(agent_id, rid)
        status = (run.get("status") or "").strip().upper()
        # Some Cursor API versions expose status on the agent, not the run.
        if not status:
            status = (agent.get("status") or "").strip().upper()
        terminal = status in {"FINISHED", "ERROR", "CANCELLED", "EXPIRED"}
        agent_url = agent.get("url") or f"https://cursor.com/agents/{agent_id}"
        pr_url, branch_name = extract_pr_and_branch(agent, run)
        return {
            "agent_id": agent_id,
            "run_id": rid,
            "status": status or "UNKNOWN",
            "done": terminal,
            "ok": status == "FINISHED",
            "agent_url": agent_url,
            "pr_url": pr_url,
            "branch_name": branch_name,
            "result_text": (run.get("result") or run.get("text") or "")
            if isinstance(run.get("result"), str)
            else (run.get("text") or ""),
            "run": run,
            "agent": agent,
        }

    def _get_json(
        self,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        last_error = ""
        for attempt in range(1, _CURSOR_GET_RETRIES + 1):
            try:
                resp = requests.get(
                    url,
                    auth=(self._api_key, ""),
                    params=params,
                    timeout=_CURSOR_GET_TIMEOUT_SECONDS,
                )
            except requests.RequestException as e:
                last_error = f"Cursor API request failed: {e}"
                if attempt < _CURSOR_GET_RETRIES:
                    logger.warning(
                        "Cursor GET timed out or failed for %s "
                        "(attempt %s/%s); retrying in %ss",
                        url,
                        attempt,
                        _CURSOR_GET_RETRIES,
                        _CURSOR_GET_RETRY_SLEEP_SECONDS,
                    )
                    time.sleep(_CURSOR_GET_RETRY_SLEEP_SECONDS)
                    continue
                raise CursorCloudAgentError(last_error) from e

            if resp.status_code in (401, 403):
                raise CursorCloudAgentError(
                    f"Cursor API auth error {resp.status_code}: {resp.text[:300]}"
                )
            if resp.status_code >= 500:
                last_error = (
                    f"Cursor API error {resp.status_code}: {resp.text[:500]}"
                )
                if attempt < _CURSOR_GET_RETRIES:
                    logger.warning(
                        "Cursor GET 5xx for %s (attempt %s/%s); retrying in %ss",
                        url,
                        attempt,
                        _CURSOR_GET_RETRIES,
                        _CURSOR_GET_RETRY_SLEEP_SECONDS,
                    )
                    time.sleep(_CURSOR_GET_RETRY_SLEEP_SECONDS)
                    continue
                raise CursorCloudAgentError(last_error)
            if resp.status_code >= 400:
                raise CursorCloudAgentError(
                    f"Cursor API error {resp.status_code}: {resp.text[:500]}"
                )
            data = resp.json() if resp.text else {}
            if not isinstance(data, dict):
                raise CursorCloudAgentError("Cursor API returned unexpected payload")
            return data
        raise CursorCloudAgentError(last_error or "Cursor API GET failed")


def extract_pr_and_branch(*payloads: Any) -> tuple[str, str]:
    """Best-effort PR URL + branch from Cursor agent/run payloads."""
    pr_url = ""
    branch_name = ""

    def walk(obj: Any, depth: int = 0) -> None:
        nonlocal pr_url, branch_name
        if depth > 6 or obj is None:
            return
        if isinstance(obj, dict):
            for key, val in obj.items():
                lk = str(key).lower()
                if isinstance(val, str) and val.strip():
                    s = val.strip()
                    if not pr_url and (
                        lk in {"prurl", "pr_url", "pullrequesturl"}
                        or ("github.com" in s and "/pull/" in s)
                    ):
                        pr_url = s
                    if not branch_name and lk in {
                        "branchname",
                        "branch_name",
                        "branch",
                        "headref",
                        "head_ref",
                    }:
                        branch_name = s
                elif isinstance(val, (dict, list)):
                    walk(val, depth + 1)
        elif isinstance(obj, list):
            for item in obj[:50]:
                walk(item, depth + 1)

    for payload in payloads:
        walk(payload)
        if pr_url and branch_name:
            break
    return pr_url, branch_name
