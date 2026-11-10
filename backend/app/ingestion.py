"""Knowledge ingestion from uploads and public URLs.

Everything the knowledge base indexes comes through this module so the same
size limits, content-type checks, and SSRF protections apply to every source.
"""

from __future__ import annotations

import io
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import httpx

from app.core.config import Settings, get_settings
from app.net import UrlPolicyError, ensure_allowed_url

_TEXT_TYPES = {
    "text/plain",
    "text/markdown",
    "text/x-markdown",
    "text/csv",
    "text/html",
    "application/json",
    "application/xhtml+xml",
}
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_EXTENSIONS: dict[str, str] = {
    ".txt": "Text",
    ".text": "Text",
    ".log": "Text",
    ".md": "Markdown",
    ".markdown": "Markdown",
    ".csv": "CSV",
    ".json": "Text",
    ".html": "HTML",
    ".htm": "HTML",
    ".pdf": "PDF",
}
_MAX_REDIRECTS = 5


class IngestionError(ValueError):
    """The source could not be read or is not supported."""


class UrlFetchError(IngestionError):
    """The remote URL could not be fetched."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class _HtmlTextExtractor(HTMLParser):
    _BLOCK_TAGS = {
        "br",
        "div",
        "p",
        "li",
        "tr",
        "section",
        "article",
        "header",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
    }
    _SKIP_TAGS = {"script", "style", "noscript", "template", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        elif tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts)
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def html_to_text(html: str) -> str:
    parser = _HtmlTextExtractor()
    parser.feed(html)
    parser.close()
    return parser.text()


def _decode(data: bytes, label: str) -> str:
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise IngestionError(f"{label} is not valid UTF-8 or UTF-16 text")


def _pdf_text(data: bytes, label: str) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise IngestionError("PDF ingestion is not installed") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise IngestionError(f"{label} is password-protected")
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except IngestionError:
        raise
    except Exception as exc:  # noqa: BLE001 - pypdf raises several parser errors
        raise IngestionError(f"Could not read {label} as a PDF: {exc}") from exc
    text = "\n\n".join(page for page in pages if page)
    if not text.strip():
        raise IngestionError(f"{label} contains no extractable text")
    return text


def validate_upload(filename: str, data: bytes) -> str:
    """Validate an upload's size/type without extracting its text.

    Extraction runs in the worker. Rejecting unsupported input before a job is
    accepted keeps permanent input errors out of the retry path.
    """

    settings = get_settings()
    if not data:
        raise IngestionError("The uploaded file is empty")
    if len(data) > settings.knowledge_max_upload_bytes:
        raise IngestionError(
            f"The uploaded file exceeds the {settings.knowledge_max_upload_bytes} byte limit"
        )

    suffix = Path(filename or "").suffix.lower()
    document_type = _EXTENSIONS.get(suffix)
    if document_type is None:
        supported = ", ".join(sorted(_EXTENSIONS))
        raise IngestionError(f"Unsupported file type '{suffix or 'unknown'}'. Use {supported}.")
    return document_type


def extract_upload(filename: str, data: bytes) -> tuple[str, str]:
    """Return ``(text, document_type)`` for an uploaded file."""
    document_type = validate_upload(filename, data)
    suffix = Path(filename or "").suffix.lower()

    if suffix == ".pdf":
        return _pdf_text(data, filename), document_type

    text = _decode(data, filename)
    if suffix in {".html", ".htm"}:
        text = html_to_text(text)
    if not text.strip():
        raise IngestionError("The uploaded file contains no text")
    return text, document_type


def _read_limited(response: httpx.Response, limit: int) -> bytes:
    data = bytearray()
    for chunk in response.iter_bytes():
        data.extend(chunk)
        if len(data) > limit:
            raise IngestionError(f"The page exceeds the {limit} byte limit")
    return bytes(data)


def _fetch_once(url: str, settings: Settings) -> tuple[bytes, str, str]:
    with httpx.Client(timeout=settings.knowledge_fetch_timeout_seconds) as client:
        with client.stream(
            "GET",
            url,
            headers={"User-Agent": "OneOneLabsKnowledge/1.0"},
        ) as response:
            if response.is_redirect:
                location = response.headers.get("location", "")
                if not location:
                    raise IngestionError("The URL redirected without a destination")
                return b"", "", urljoin(url, location)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if content_type and content_type not in _TEXT_TYPES:
                raise IngestionError(
                    f"Unsupported content type '{content_type}'. "
                    "Only text, HTML, CSV, JSON, and Markdown pages can be indexed."
                )
            return _read_limited(response, settings.knowledge_fetch_max_bytes), content_type, ""


def validate_url(url: str) -> str:
    """Validate URL shape and host policy without fetching it.

    The worker still applies the same checks (and re-checks every redirect)
    immediately before fetching. This early check keeps obviously unsafe input
    from becoming an accepted job.
    """

    settings = get_settings()
    current = url.strip()
    if not current.lower().startswith(("http://", "https://")):
        raise IngestionError("Knowledge URLs must start with http:// or https://")
    try:
        ensure_allowed_url(
            current,
            allow_private=settings.allow_private_webhooks,
            label="Knowledge URL",
        )
    except UrlPolicyError as exc:
        raise IngestionError(str(exc)) from exc
    return current


def fetch_url_text(url: str) -> str:
    """Fetch a public URL and return indexable text."""
    settings = get_settings()
    current = validate_url(url)

    for _ in range(_MAX_REDIRECTS + 1):
        try:
            data, content_type, redirect = _fetch_once(current, settings)
        except httpx.HTTPStatusError as exc:
            raise UrlFetchError(
                f"The URL returned HTTP {exc.response.status_code}",
                status_code=exc.response.status_code,
            ) from exc
        except httpx.HTTPError as exc:
            # Do not surface the transport exception: it can include the full
            # URL, including userinfo or query credentials.
            raise UrlFetchError("Could not fetch the URL") from exc
        if redirect:
            current = redirect
            try:
                ensure_allowed_url(
                    current,
                    allow_private=settings.allow_private_webhooks,
                    label="Knowledge URL",
                )
            except UrlPolicyError as exc:
                raise IngestionError(str(exc)) from exc
            continue

        text = _decode(data, "The URL response")
        if content_type in _HTML_TYPES or "<html" in text[:1000].lower():
            text = html_to_text(text)
        if not text.strip():
            raise IngestionError("The URL contains no indexable text")
        return text

    raise IngestionError("The URL redirected too many times")
