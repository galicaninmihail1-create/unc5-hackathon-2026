"""Allowlisted attachment validation with bounded in-memory storage."""

import re
from hashlib import sha256
from pathlib import PurePosixPath
from zlib import crc32

from backend.services.errors import DomainError

MEDIA_TYPES = {
    ".txt": "text/plain",
    ".log": "text/plain",
    ".png": "image/png",
    ".pdf": "application/pdf",
}


def _png(content: bytes) -> bool:
    if not content.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    offset = 8
    has_data = False
    while offset + 12 <= len(content):
        size = int.from_bytes(content[offset : offset + 4])
        end = offset + size + 12
        if end > len(content):
            return False
        kind = content[offset + 4 : offset + 8]
        if offset == 8 and (kind != b"IHDR" or size != 13):
            return False
        if crc32(content[offset + 4 : end - 4]) != int.from_bytes(content[end - 4 : end]):
            return False
        has_data |= kind == b"IDAT" and size > 0
        if kind == b"IEND":
            return size == 0 and end == len(content) and has_data
        offset = end
    return False


def _text(content: bytes) -> bool:
    try:
        value = content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return bool(value.strip()) and all(
        symbol.isprintable() or symbol in "\r\n\t" for symbol in value
    )


def checked_file(name: str, content: bytes) -> tuple[dict, bytes]:
    basename = PurePosixPath(name.replace("\\", "/")).name
    stem, suffix = PurePosixPath(basename).stem, PurePosixPath(basename).suffix.lower()
    if suffix not in MEDIA_TYPES:
        raise DomainError("attachment_format", "Разрешены TXT, LOG, PNG и PDF.", 415)
    if suffix == ".png":
        valid = _png(content)
    elif suffix == ".pdf":
        valid = bool(re.match(rb"%PDF-(?:1\.[0-7]|2\.0)[\r\n]", content))
        valid = valid and bool(re.search(rb"startxref\s+[0-9]+\s+%%EOF\s*$", content[-1024:]))
    else:
        valid = _text(content)
    if not valid:
        raise DomainError("attachment_signature", "Содержимое не соответствует формату файла.", 415)
    safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "_", stem).strip("._-")[:100]
    return {
        "filename": (safe_stem or "evidence") + suffix,
        "size": len(content),
        "sha256": sha256(content).hexdigest(),
        "media_type": MEDIA_TYPES[suffix],
    }, content
