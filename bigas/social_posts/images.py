"""Image attachments for queued social posts (X allows up to 4 photos)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from bigas.tickets.attachments import (
    IMAGE_MIME_TYPES,
    AttachmentError,
    get_attachment_blob_store,
    guess_content_type,
    sanitize_filename,
)

SOCIAL_POST_IMAGE_PREFIX = "social_post_images/"
MAX_IMAGES_PER_POST = 4
# X photo upload limit is 5 MB; keep under that.
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def image_blob_name(post_id: str, image_id: str, filename: str) -> str:
    return f"{SOCIAL_POST_IMAGE_PREFIX}{post_id}/{image_id}/{sanitize_filename(filename)}"


def normalize_images(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        image_id = str(item.get("id") or "").strip()
        filename = sanitize_filename(str(item.get("filename") or "image"))
        content_type = str(item.get("content_type") or "").strip().lower()
        storage_path = str(item.get("storage_path") or "").strip()
        if not image_id or not storage_path:
            continue
        if content_type not in IMAGE_MIME_TYPES and content_type != "image/jpg":
            try:
                content_type = guess_content_type(filename, content_type)
            except AttachmentError:
                continue
        if content_type == "image/jpg":
            content_type = "image/jpeg"
        if content_type not in IMAGE_MIME_TYPES:
            continue
        try:
            size_bytes = int(item.get("size_bytes") or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        record = {
            "id": image_id,
            "filename": filename,
            "content_type": content_type,
            "size_bytes": max(0, size_bytes),
            "storage_path": storage_path,
            "uploaded_at": str(item.get("uploaded_at") or "").strip()
            or datetime.now(timezone.utc).isoformat(),
        }
        uploaded_by = str(item.get("uploaded_by") or "").strip()
        if uploaded_by:
            record["uploaded_by"] = uploaded_by
        out.append(record)
        if len(out) >= MAX_IMAGES_PER_POST:
            break
    return out


def validate_social_image(
    *,
    filename: str,
    content_type: Optional[str],
    size_bytes: int,
    existing_count: int,
) -> Tuple[str, str]:
    if existing_count >= MAX_IMAGES_PER_POST:
        raise AttachmentError(f"At most {MAX_IMAGES_PER_POST} images per post")
    if size_bytes <= 0:
        raise AttachmentError("File is empty")
    if size_bytes > MAX_IMAGE_BYTES:
        raise AttachmentError("Image is larger than 5 MB")
    safe_name = sanitize_filename(filename)
    mime = guess_content_type(safe_name, content_type)
    if mime not in IMAGE_MIME_TYPES:
        raise AttachmentError("Only PNG, JPEG, WebP, or GIF images are allowed")
    return safe_name, mime


def build_image_record(
    *,
    filename: str,
    content_type: str,
    size_bytes: int,
    storage_path: str,
    uploaded_by: Optional[str] = None,
) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "filename": filename,
        "content_type": content_type,
        "size_bytes": int(size_bytes),
        "storage_path": storage_path,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    uid = (uploaded_by or "").strip()
    if uid:
        record["uploaded_by"] = uid
    return record


def store_image_bytes(path: str, data: bytes, content_type: str) -> None:
    get_attachment_blob_store().put(path, data, content_type)


def load_image_bytes(path: str) -> Optional[bytes]:
    return get_attachment_blob_store().get(path)


def delete_image_bytes(path: str) -> None:
    get_attachment_blob_store().delete(path)
