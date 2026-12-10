"""Image attachments for queued social posts.

X allows up to 4 photos (PNG or JPEG) or a single GIF. WebP is not supported.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from bigas.tickets.attachments import (
    AttachmentError,
    get_attachment_blob_store,
    guess_content_type,
    sanitize_filename,
)

SOCIAL_POST_IMAGE_PREFIX = "social_post_images/"
MAX_IMAGES_PER_POST = 4
# X photo upload limit is 5 MB; keep under that.
MAX_IMAGE_BYTES = 5 * 1024 * 1024
# X media metadata alt text limit.
MAX_ALT_TEXT_CHARS = 1000
# v1.1 media/upload accepts JPEG, PNG, and GIF. WebP is rejected.
X_IMAGE_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/gif"})


def image_blob_name(post_id: str, image_id: str, filename: str) -> str:
    return f"{SOCIAL_POST_IMAGE_PREFIX}{post_id}/{image_id}/{sanitize_filename(filename)}"


def clean_alt_text(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text[:MAX_ALT_TEXT_CHARS]


def is_gif(content_type: str, filename: str = "") -> bool:
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime == "image/jpg":
        mime = "image/jpeg"
    name = (filename or "").strip().lower()
    return mime == "image/gif" or name.endswith(".gif")


def is_webp(content_type: str, filename: str = "") -> bool:
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    name = (filename or "").strip().lower()
    return mime == "image/webp" or name.endswith(".webp")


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
        if is_webp(content_type, filename):
            continue
        if content_type not in X_IMAGE_MIME_TYPES and content_type != "image/jpg":
            try:
                content_type = guess_content_type(filename, content_type)
            except AttachmentError:
                continue
        if content_type == "image/jpg":
            content_type = "image/jpeg"
        if is_webp(content_type, filename) or content_type not in X_IMAGE_MIME_TYPES:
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
        alt_text = clean_alt_text(item.get("alt_text"))
        if alt_text:
            record["alt_text"] = alt_text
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
    existing_images: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, str]:
    images = list(existing_images or [])
    count = len(images) if existing_images is not None else existing_count
    if count >= MAX_IMAGES_PER_POST:
        raise AttachmentError(f"At most {MAX_IMAGES_PER_POST} images per post")
    if size_bytes <= 0:
        raise AttachmentError("File is empty")
    if size_bytes > MAX_IMAGE_BYTES:
        raise AttachmentError("Image is larger than 5 MB")
    safe_name = sanitize_filename(filename)
    mime = guess_content_type(safe_name, content_type)
    if is_webp(mime, safe_name):
        raise AttachmentError("WebP images are not supported on X. Use PNG, JPEG, or GIF.")
    if mime not in X_IMAGE_MIME_TYPES:
        raise AttachmentError("Only PNG, JPEG, or GIF images are allowed")
    incoming_gif = is_gif(mime, safe_name)
    existing_gif = any(
        is_gif(str(item.get("content_type") or ""), str(item.get("filename") or ""))
        for item in images
    )
    # X allows one animated GIF and does not allow mixing it with other media.
    if incoming_gif and count >= 1:
        raise AttachmentError("A GIF must be the only image on a post")
    if not incoming_gif and existing_gif:
        raise AttachmentError("A GIF cannot be combined with other images")
    return safe_name, mime


def build_image_record(
    *,
    filename: str,
    content_type: str,
    size_bytes: int,
    storage_path: str,
    uploaded_by: Optional[str] = None,
    alt_text: Optional[str] = None,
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
    cleaned_alt = clean_alt_text(alt_text)
    if cleaned_alt:
        record["alt_text"] = cleaned_alt
    return record


def store_image_bytes(path: str, data: bytes, content_type: str) -> None:
    get_attachment_blob_store().put(path, data, content_type)


def load_image_bytes(path: str) -> Optional[bytes]:
    return get_attachment_blob_store().get(path)


def delete_image_bytes(path: str) -> None:
    get_attachment_blob_store().delete(path)
