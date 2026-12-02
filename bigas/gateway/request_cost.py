"""Request-scoped Bigas list-price accumulation for gateway tool calls.

When an outside agent runs a Bigas MCP tool, sync LLM usage inside that request
is attributed here (not the agent's own Grok/Cursor/Claude bill).
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional

_agent_id: ContextVar[Optional[str]] = ContextVar("gateway_cost_agent_id", default=None)
_usd: ContextVar[float] = ContextVar("gateway_cost_usd", default=0.0)

DEFAULT_USD_SEK = 10.0


def current_gateway_agent_id() -> Optional[str]:
    return _agent_id.get()


def add_bigas_cost_usd(amount: float) -> None:
    """Add list-price USD while a gateway agent tool call is in flight."""
    if _agent_id.get() is None:
        return
    try:
        n = float(amount)
    except (TypeError, ValueError):
        return
    if n <= 0:
        return
    _usd.set(float(_usd.get() or 0.0) + n)


def take_bigas_cost_usd() -> float:
    return round(float(_usd.get() or 0.0), 6)


@contextmanager
def track_gateway_agent_cost(agent_id: str) -> Iterator[None]:
    aid = (agent_id or "").strip()
    token_a = _agent_id.set(aid or None)
    token_u = _usd.set(0.0)
    try:
        yield
    finally:
        _agent_id.reset(token_a)
        _usd.reset(token_u)


def usd_sek_rate() -> float:
    raw = (os.environ.get("BIGAS_BUDGET_USD_SEK") or "").strip()
    if not raw:
        return DEFAULT_USD_SEK
    try:
        n = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_USD_SEK
    return n if n > 0 else DEFAULT_USD_SEK


def usd_to_budget_units(usd: float, currency: Optional[str]) -> float:
    """Map Bigas list-price USD into the agent's budget currency for the spend cap."""
    try:
        amount = float(usd)
    except (TypeError, ValueError):
        return 0.0
    if amount <= 0:
        return 0.0
    cur = (currency or "SEK").strip().upper() or "SEK"
    if cur == "USD":
        return round(amount, 6)
    return round(amount * usd_sek_rate(), 6)
