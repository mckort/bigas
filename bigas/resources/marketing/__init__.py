"""Marketing resource package; HTTP routes live in ``endpoints``."""

from bigas.resources.marketing.endpoints import get_manifest, marketing_bp

__all__ = ["get_manifest", "marketing_bp"]