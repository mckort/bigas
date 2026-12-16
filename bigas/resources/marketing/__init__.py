"""Marketing resource package; HTTP routes live in ``endpoints``.

Import ``utils`` (and other submodules) without pulling the Flask blueprint so
Python 3.9 test imports of product tools stay light.
"""

from typing import Any

__all__ = ["get_manifest", "marketing_bp"]


def __getattr__(name: str) -> Any:
    if name in {"get_manifest", "marketing_bp"}:
        from bigas.resources.marketing.endpoints import get_manifest, marketing_bp

        return get_manifest if name == "get_manifest" else marketing_bp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
