"""Bounded text extraction for documents, run in a disposable subprocess."""

import io
import json
import logging
import os
import re

try:
    import resource
except ImportError:
    resource = None
import subprocess
import sys
import unicodedata
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring
from pypdf import PdfReader, apply_configuration
from pypdf.errors import PyPdfError

MAX_FILE = 5 * 1024 * 1024
MAX_TEXT = 100_000
MAX_PDF_PAGES = 80
MAX_DOCX_PARTS = 256
MAX_DOCX_EXPANDED = 16 * 1024 * 1024
MAX_DOCX_XML = 2 * 1024 * 1024
MAX_SEGMENTS = 2000

WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
WORD_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


@dataclass(frozen=True)
class Extraction:
    status: str
    text: str = ""
    segments: list[dict] = field(default_factory=list)
    unreadable_pages: list[int] = field(default_factory=list)
    error: str | None = None


class DocumentError(Exception):
    pass


def normalized(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def valid_text(text: str) -> bool:
    return all(char in "\n\r\t" or unicodedata.category(char) not in {"Cc", "Cs"} for char in text)


def combine(parts, kind: str) -> Extraction:
    output = []
    segments = []
    unreadable = []
    cursor = 0
    for index, raw in enumerate(parts, 1):
        if index > MAX_SEGMENTS:
            raise DocumentError("too_many_segments")
        raw = normalized(raw)
        if not valid_text(raw):
            raise DocumentError("invalid_characters")
        text = raw.strip()
        if not text:
            if kind == "page":
                unreadable.append(index)
            continue
        if output:
            cursor += 2
        end = cursor + len(text)
        if end > MAX_TEXT:
            raise DocumentError("text_too_large")
        output.append(text)
        segments.append({"kind": kind, "index": index, "start": cursor, "end": end})
        cursor = end
    if not output:
        return Extraction(
            "failed",
            error="no_text_layer" if kind == "page" else "empty_document",
            unreadable_pages=unreadable,
        )
    return Extraction("ready", "\n\n".join(output), segments, unreadable)


def _paragraphs(data: bytes):
    if not data.startswith(b"PK\x03\x04"):
        raise DocumentError("format_mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_DOCX_PARTS or sum(e.file_size for e in entries) > MAX_DOCX_EXPANDED:
            raise DocumentError("archive_limit")
        names = set()
        for entry in entries:
            path = PurePosixPath(entry.filename)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in entry.filename
                or ":" in entry.filename
                or entry.filename in names
                or entry.flag_bits & 1
            ):
                raise DocumentError("invalid_archive")
            if entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                raise DocumentError("invalid_archive")
            names.add(entry.filename)
        if not {"[Content_Types].xml", "word/document.xml"} <= names:
            raise DocumentError("format_mismatch")

        def xml(name: str):
            if archive.getinfo(name).file_size > MAX_DOCX_XML:
                raise DocumentError("archive_limit")
            with archive.open(name) as part:
                raw = part.read(MAX_DOCX_XML + 1)
            if len(raw) > MAX_DOCX_XML:
                raise DocumentError("archive_limit")
            return fromstring(raw, forbid_dtd=True, forbid_entities=True, forbid_external=True)

        types = xml("[Content_Types].xml")
        if not any(
            t.get("PartName") == "/word/document.xml" and t.get("ContentType") == WORD_MIME
            for t in types.findall(CT + "Override")
        ):
            raise DocumentError("format_mismatch")
        root = xml("word/document.xml")
        if root.tag != WORD + "document":
            raise DocumentError("format_mismatch")
        for paragraph in root.iter(WORD + "p"):
            yield "".join(
                (node.text or "")
                if node.tag == WORD + "t"
                else "\t"
                if node.tag == WORD + "tab"
                else "\n"
                if node.tag == WORD + "br"
                else ""
                for node in paragraph.iter()
            )


def _pdf(data: bytes) -> Extraction:
    if not re.match(rb"%PDF-[12]\.\d(?:\r|\n)", data):
        raise DocumentError("format_mismatch")
    with apply_configuration(
        maximum_declared_stream_length=8 * 1024**2,
        zlib_maximum_output_length=8 * 1024**2,
        lzw_maximum_output_length=8 * 1024**2,
        brotli_maximum_output_length=8 * 1024**2,
        run_length_maximum_output_length=8 * 1024**2,
        jbig2_maximum_output_length=8 * 1024**2,
        array_based_stream_maximum_output_length=8 * 1024**2,
        stream_decoding_work_maximum_length=24 * 1024**2,
        stream_parsing_work_maximum_count=100_000,
        page_tree_maximum_page_entries=250,
        page_tree_maximum_entries=500,
        xform_maximum_invocations_per_extraction=100,
        jbig2dec_binary=None,
        disable_legacy_handling=True,
    ):
        reader = PdfReader(io.BytesIO(data), strict=True, xref_stream_maximum_entries=50_000)
        if reader.is_encrypted:
            raise DocumentError("encrypted_pdf")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise DocumentError("too_many_pages")
        return combine((page.extract_text() for page in reader.pages), "page")


def extract_bytes(source_type: str, data: bytes) -> Extraction:
    try:
        if not data:
            return Extraction("failed", error="empty_document")
        if source_type == "pdf":
            return _pdf(data)
        if source_type == "docx":
            return combine(_paragraphs(data), "paragraph")
        if data.startswith((b"%PDF-", b"PK\x03\x04")):
            raise DocumentError("format_mismatch")
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        return combine(iter([data.decode(encoding)]), "text")
    except DocumentError as exc:
        return Extraction("failed", error=str(exc))
    except UnicodeError:
        return Extraction("failed", error="unsupported_encoding")
    except (zipfile.BadZipFile, ParseError, DefusedXmlException, PyPdfError, ValueError):
        return Extraction("failed", error="invalid_document")


def _subprocess_env() -> dict[str, str]:
    if sys.platform == "win32":
        env = {"PYTHONIOENCODING": "utf-8"}
        for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
            if value := os.environ.get(key):
                env[key] = value
        return env
    return {"PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8"}


def extract(source_type: str, data: bytes) -> Extraction:
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-m", "backend.services.case_documents", source_type],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=8,
            cwd=str(Path(__file__).resolve().parents[2]),
            env=_subprocess_env(),
            check=False,
        )
        if result.returncode == 0:
            return Extraction(**json.loads(result.stdout))
        error = "processing_limit" if result.returncode < 0 else "processing_failed"
        return Extraction("failed", error=error)
    except subprocess.TimeoutExpired:
        return Extraction("failed", error="processing_limit")


def _block_external_effects(event: str, args: tuple) -> None:
    if event.startswith(("socket.", "subprocess.")) or event in {"os.system", "os.exec"}:
        raise PermissionError("External document actions are disabled")


def _worker() -> None:
    sys.addaudithook(_block_external_effects)
    if resource is not None:
        resource.setrlimit(resource.RLIMIT_CPU, (4, 5))
        if sys.platform.startswith("linux"):
            cap = 384 * 1024**2
            resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    logging.disable(logging.CRITICAL)
    raw = sys.stdin.buffer.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        result = Extraction("failed", error="file_too_large")
    else:
        result = extract_bytes(sys.argv[1], raw)
    print(json.dumps(asdict(result), ensure_ascii=True))


if __name__ == "__main__":
    _worker()
