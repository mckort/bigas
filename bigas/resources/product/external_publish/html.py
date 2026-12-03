"""HTML for Discord-approved external publish."""

from __future__ import annotations

import html
from typing import Any, Dict, List
from urllib.parse import urlencode


def _page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      margin: 0; background: #0f1419; color: #e7e9ea; }}
    .wrap {{ max-width: 40rem; margin: 0 auto; padding: 1.5rem 1.25rem 2.5rem; }}
    .card {{ background: #15202b; border: 1px solid #38444d; border-radius: 12px;
      padding: 1rem 1.1rem; margin: 1rem 0; white-space: pre-wrap; }}
    .muted {{ color: #8b98a5; }}
    .row {{ display: flex; flex-wrap: wrap; gap: 0.75rem; margin-top: 1rem; }}
    button, .btn {{ appearance: none; border: 0; border-radius: 999px; padding: 0.7rem 1.1rem;
      font: inherit; cursor: pointer; text-decoration: none; display: inline-block; }}
    .approve {{ background: #1d9bf0; color: #fff; }}
    .decline {{ background: #38444d; color: #e7e9ea; }}
  </style>
</head>
<body><div class="wrap">{body}</div></body>
</html>"""


def error_page(*, title: str, message: str) -> str:
    return _page(title, f"<h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>")


def success_page(
    *,
    title: str,
    message: str,
    details: str = "",
    review_url: str = "",
) -> str:
    extra = f'<div class="card">{html.escape(details)}</div>' if details else ""
    link = ""
    if review_url:
        href = html.escape(review_url, quote=True)
        link = (
            f'<p><a class="btn approve" href="{href}">Review remaining channels</a></p>'
        )
    return _page(
        title,
        f"<h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>{extra}{link}",
    )


def _pending_channels(draft: Dict[str, Any]) -> List[str]:
    """Channels still waiting for approval. Fall back when remaining is unset."""
    if draft.get("remaining_channels") is not None:
        raw = draft.get("remaining_channels") or []
    else:
        raw = draft.get("publishable_channels") or []
    return [str(c).strip() for c in raw if str(c).strip()]


def preview_page(draft: Dict[str, Any], *, action_base: str, token: str) -> str:
    issue = html.escape(str(draft.get("issue_key") or ""))
    summary = html.escape(str(draft.get("summary") or ""))
    channels: List[str] = _pending_channels(draft)
    deliverable = html.escape(str(draft.get("deliverable") or "")[:8000])
    q = urlencode({"token": token})
    channel_bits = ", ".join(html.escape(c) for c in channels) or "(none publishable)"
    manual = draft.get("manual_channels") or []
    manual_note = ""
    if manual:
        manual_note = (
            "<p class='muted'>Manual paste only: "
            + ", ".join(html.escape(str(c)) for c in manual)
            + "</p>"
        )
    forms = ""
    for channel in channels:
        forms += f"""
<form method="post" action="{html.escape(action_base)}/approve?{q}">
  <input type="hidden" name="channel" value="{html.escape(channel)}">
  <button class="approve" type="submit">Approve {html.escape(channel)}</button>
</form>
"""
    return _page(
        f"Publish {issue}",
        f"""
<h1>{issue}</h1>
<p>{summary}</p>
<p class="muted">Publishable: {channel_bits}</p>
{manual_note}
<div class="card">{deliverable}</div>
<div class="row">
{forms}
<form method="post" action="{html.escape(action_base)}/decline?{q}">
  <button class="decline" type="submit">Decline all</button>
</form>
</div>
""",
    )
