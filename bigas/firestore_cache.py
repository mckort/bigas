"""Thread-safe in-memory TTL cache for Google Cloud Firestore reads.

Reduces billed document reads on hot paths (agent gateway auth, board polling).
Per-instance only; safe on Cloud Run because TTLs are short and writes invalidate.

cfo-saving-id: optimize-firestore-reads
"""
from __future__ import annotations

import copy
import logging
import threading
from typing import Callable, Dict, TypeVar

from cachetools import TTLCache

logger = logging.getLogger(__name__)

CFO_SAVING_ID = "optimize-firestore-reads"

T = TypeVar("T")

# TTL policies (seconds)
TTL_GATEWAY_TOKEN = 90
TTL_GATEWAY_AGENT = 90
TTL_GATEWAY_SETTINGS = 300
TTL_GATEWAY_APPROVAL = 60
TTL_TICKET_DOC = 30
TTL_TICKET_BOARD = 30
TTL_TICKET_LIST = 30
TTL_TICKET_BY_KEY = 30
TTL_TICKET_BOARDS_LIST = 60

_caches: Dict[str, TTLCache] = {}
_cache_locks: Dict[str, threading.RLock] = {}
_registry_lock = threading.Lock()
_MISSING = object()


def _cache_for(namespace: str, *, maxsize: int, ttl: float) -> TTLCache:
    with _registry_lock:
        cache = _caches.get(namespace)
        if cache is None or cache.ttl != ttl or cache.maxsize != maxsize:
            cache = TTLCache(maxsize=maxsize, ttl=ttl)
            _caches[namespace] = cache
        # One lock per namespace for the process lifetime. Replacing it when
        # the cache is reset would let holders of the old lock race writers
        # that fetch the new one.
        if namespace not in _cache_locks:
            _cache_locks[namespace] = threading.RLock()
        return cache


def _lock_for(namespace: str) -> threading.RLock:
    with _registry_lock:
        if namespace not in _cache_locks:
            _cache_locks[namespace] = threading.RLock()
        return _cache_locks[namespace]


def cached_firestore_read(
    namespace: str,
    key: str,
    loader: Callable[[], T],
    *,
    ttl: float,
    maxsize: int = 4096,
    deep_copy: bool = True,
) -> T:
    """Return a cached value for ``namespace`` + ``key``, or load and store it."""
    cache = _cache_for(namespace, maxsize=maxsize, ttl=ttl)
    lock = _lock_for(namespace)
    with lock:
        # ``in`` and ``__getitem__`` are not atomic against the TTL clock:
        # an entry can expire between them and ``TTLCache.__getitem__``
        # raises KeyError. ``get`` swallows that miss.
        value = cache.get(key, _MISSING)
        if value is not _MISSING:
            logger.debug(
                "firestore_cache hit namespace=%s key=%s cfo-saving-id=%s",
                namespace,
                key,
                CFO_SAVING_ID,
            )
            return copy.deepcopy(value) if deep_copy and value is not None else value

    logger.debug(
        "firestore_cache miss namespace=%s key=%s cfo-saving-id=%s",
        namespace,
        key,
        CFO_SAVING_ID,
    )
    value = loader()
    store = copy.deepcopy(value) if deep_copy and value is not None else value
    with lock:
        cache[key] = store
    return copy.deepcopy(store) if deep_copy and store is not None else store


def invalidate_firestore_cache(namespace: str, *keys: str) -> None:
    if namespace not in _caches:
        return
    cache = _caches[namespace]
    lock = _lock_for(namespace)
    with lock:
        for key in keys:
            cache.pop(key, None)


def invalidate_firestore_prefix(namespace: str, prefix: str) -> None:
    if namespace not in _caches:
        return
    cache = _caches[namespace]
    lock = _lock_for(namespace)
    with lock:
        for key in list(cache):
            if str(key).startswith(prefix):
                # pop tolerates a key that expired or was evicted while
                # iterating; ``del`` would raise KeyError and fail the write.
                cache.pop(key, None)


def reset_firestore_caches_for_tests() -> None:
    with _registry_lock:
        for cache in _caches.values():
            cache.clear()
