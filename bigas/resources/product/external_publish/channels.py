"""Channel capability checks and publish adapters."""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

CHANNEL_X = "x"
CHANNEL_DEVTO = "devto"
CHANNEL_HN = "hn"


def _env(*names: str) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def can_publish(channel: str) -> bool:
    name = (channel or "").strip().lower()
    if name == CHANNEL_X:
        try:
            from bigas.providers.notifications.x import XProvider

            return bool(XProvider().configured_accounts())
        except Exception:
            return False
    if name == CHANNEL_DEVTO:
        return bool(_env("DEVTO_API_KEY", "DEV_TO_API_KEY"))
    if name == CHANNEL_HN:
        # No stable official post API — human paste only.
        return False
    return False


def channel_status(channels: Optional[List[str]] = None) -> Dict[str, Dict[str, Any]]:
    wanted = [str(c).strip().lower() for c in (channels or []) if str(c).strip()]
    if not wanted:
        wanted = [CHANNEL_DEVTO, CHANNEL_HN, CHANNEL_X]
    out: Dict[str, Dict[str, Any]] = {}
    for channel in wanted:
        publishable = can_publish(channel)
        note = ""
        if channel == CHANNEL_HN:
            note = "Hacker News has no official post API — copy/paste from the deliverable."
        elif channel == CHANNEL_DEVTO and not publishable:
            note = "Set DEVTO_API_KEY to enable Discord-approved Dev.to publish."
        elif channel == CHANNEL_X and not publishable:
            note = "Configure X credentials to enable Discord-approved X publish."
        elif publishable:
            note = "Publishable via Discord Approve link."
        out[channel] = {"can_publish": publishable, "note": note}
    return out


def _section_body(deliverable: str, heading: str) -> str:
    pattern = re.compile(
        rf"(?im)^###\s+{re.escape(heading)}\s*$"
    )
    m = pattern.search(deliverable or "")
    if not m:
        return ""
    start = m.end()
    rest = (deliverable or "")[start:]
    nxt = re.search(r"(?im)^###\s+\S", rest)
    body = rest[: nxt.start()] if nxt else rest
    return body.strip()


def extract_channel_payloads(deliverable: str) -> Dict[str, Any]:
    """Pull channel-specific copy from an AI Deliverable markdown body."""
    text = (deliverable or "").strip()
    payloads: Dict[str, Any] = {"raw": text}

    title = ""
    title_m = re.search(r"(?im)^###\s+Title\s*$", text)
    if title_m:
        title = _section_body(text, "Title").split("\n", 1)[0].strip().strip("# ").strip()
    if not title:
        first = text.split("\n", 1)[0].strip().lstrip("#").strip()
        if first and not first.lower().startswith("###"):
            title = first

    devto = _section_body(text, "Dev.to") or _section_body(text, "devto")
    hn = _section_body(text, "Hacker News") or _section_body(text, "HN")
    x_body = _section_body(text, "X") or _section_body(text, "Twitter")

    if not devto and not hn and not x_body:
        # Whole deliverable is the article.
        payloads["devto"] = {"title": title or "Untitled", "body_markdown": text}
        payloads["hn"] = {
            "title": title or "Untitled",
            "text": text[:500],
            "url_hint": "",
        }
    else:
        if devto:
            payloads["devto"] = {
                "title": title or "Untitled",
                "body_markdown": devto,
            }
        if hn:
            hn_title = ""
            for line in hn.splitlines():
                if line.lower().startswith("title:"):
                    hn_title = line.split(":", 1)[1].strip()
                    break
            payloads["hn"] = {
                "title": hn_title or title or "Untitled",
                "text": hn,
                "url_hint": "",
            }
        if x_body:
            tweets = _tweets_from_x_body(x_body)
            if not tweets:
                tweets = [x_body.strip()]
            payloads["x"] = {"tweets": tweets}

    return payloads


_NUMBERED_TWEET_RE = re.compile(r"(?m)^\s*\d+\s*/\s*")


def _clean_tweet_chunk(chunk: str) -> str:
    lines = []
    for line in (chunk or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        cleaned = stripped.lstrip("-•").strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines).strip()


def _tweets_from_x_body(x_body: str) -> List[str]:
    """Split a thread on blank lines or numbered prefixes (1/, 2/), not every line."""
    text = (x_body or "").strip()
    if not text:
        return []
    if _NUMBERED_TWEET_RE.search(text):
        chunks = _NUMBERED_TWEET_RE.split(text)
        if chunks and not _NUMBERED_TWEET_RE.match(text):
            chunks = chunks[1:]
        tweets = [tweet for tweet in (_clean_tweet_chunk(chunk) for chunk in chunks) if tweet]
        if tweets:
            return tweets
    paragraphs = re.split(r"\n\s*\n", text)
    tweets = [tweet for tweet in (_clean_tweet_chunk(para) for para in paragraphs) if tweet]
    return tweets


def publish_channel(channel: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = (channel or "").strip().lower()
    if name == CHANNEL_X:
        return _publish_x(payload)
    if name == CHANNEL_DEVTO:
        return _publish_devto(payload)
    if name == CHANNEL_HN:
        raise RuntimeError(
            "Hacker News cannot be published via API — copy the HN pack from the ticket."
        )
    raise RuntimeError(f"Unknown channel: {channel}")


def _publish_x(payload: Dict[str, Any]) -> Dict[str, Any]:
    from bigas.providers.notifications.x import XProvider, clamp_tweet

    tweets_raw = payload.get("tweets") or []
    tweets = [clamp_tweet(str(t)) for t in tweets_raw if str(t or "").strip()]
    tweets = [t for t in tweets if t]
    if not tweets:
        raise RuntimeError("No X tweets in payload")
    provider = XProvider()
    accounts = provider.configured_accounts()
    if not accounts:
        raise RuntimeError("No X accounts configured")
    account = str(payload.get("account") or accounts[0]).strip() or accounts[0]
    posted = provider.post_thread(account_name=account, tweets=tweets)
    return {"channel": CHANNEL_X, "account": account, "posted": posted}


def _publish_devto(payload: Dict[str, Any]) -> Dict[str, Any]:
    api_key = _env("DEVTO_API_KEY", "DEV_TO_API_KEY")
    if not api_key:
        raise RuntimeError("DEVTO_API_KEY is not set")
    title = str(payload.get("title") or "Untitled").strip() or "Untitled"
    body = str(payload.get("body_markdown") or "").strip()
    if not body:
        raise RuntimeError("Dev.to body_markdown is empty")
    published = bool(payload.get("published", True))
    resp = requests.post(
        "https://dev.to/api/articles",
        headers={
            "api-key": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "bigas-external-publish/1.0",
        },
        json={
            "article": {
                "title": title,
                "body_markdown": body,
                "published": published,
            }
        },
        timeout=60,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Dev.to API error {resp.status_code}: {resp.text[:400]}")
    data = resp.json() if resp.content else {}
    return {
        "channel": CHANNEL_DEVTO,
        "url": data.get("url") or data.get("canonical_url") or "",
        "id": data.get("id"),
        "title": title,
    }
