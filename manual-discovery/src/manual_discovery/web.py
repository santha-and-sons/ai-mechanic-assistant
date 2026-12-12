"""Bounded, text-only public-web reader; never downloads document bodies.

Offline seams: ``resolver(host, port) -> iterable[str]`` returns IP addresses;
``transport(url, validated_ip, timeout)`` returns an object with ``status``,
``headers``, ``read(size) -> bytes`` and ``close()``. The default transport pins
the checked IP while retaining the original HTTP Host and TLS server name.
"""

from __future__ import annotations

import ipaddress
import math
import queue
import re
import socket
import ssl
import threading
import time
from collections import OrderedDict
from typing import Callable, Iterable, Mapping, Protocol
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import certifi
import urllib3
from bs4 import BeautifulSoup

_BINARY_SUFFIXES = (
    ".pdf",
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".bz2",
    ".xz",
    ".exe",
    ".msi",
    ".dmg",
    ".iso",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".epub",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".mp3",
    ".mp4",
    ".mov",
    ".avi",
    ".sqlite",
    ".db",
)
_TEXT_TYPES = {
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "text/xml",
    "application/xml",
    "application/json",
}
_REDIRECTS = {301, 302, 303, 307, 308}
_UNSAFE_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".invalid", ".test", ".onion")
_SITE_CHROME_MARKERS = {"topnav", "navbar", "global-nav", "site-nav", "site-header", "site-footer"}
_BLOCKED_GUIDANCE = (
    "This page was not read. Do not retry this URL in this run, solve CAPTCHAs, sign in, "
    "or bypass access controls. Search for its title, quoted search snippet, or the "
    "manual/vehicle name on independent public sources. Keep this blocked source as "
    "an unverified lead, not evidence that no manual exists."
)


class UnsafeURL(ValueError):
    """A URL or its DNS result is not an allowed public HTTP destination."""


def _robots_denial(text: str) -> bool:
    normalized = " ".join(text.split())
    return len(normalized) <= 1200 and bool(
        re.match(
            r"^(?:error:\s*)?(?:blocked|disallowed|denied) (?:by|due to) robots\.txt\b",
            normalized,
            re.I,
        )
    )


def _access_interstitial(soup, title: str, url: str) -> str | None:
    """Recognise gate pages, not incidental mentions in ordinary discussions."""
    heading = next(
        (
            tag
            for tag in soup.find_all("h1")
            if not tag.find_parent(["header", "footer", "nav", "aside", "form", "dialog"])
            and not any(
                parent.get("role") == "dialog"
                or parent.get("aria-hidden") == "true"
                or parent.has_attr("hidden")
                for parent in tag.parents
            )
        ),
        None,
    )
    labels = [title, heading.get_text(" ", strip=True) if heading else ""]
    labels = [" ".join(label.casefold().split()).strip(" .!?:") for label in labels]
    body_text = (soup.body or soup).get_text(" ", strip=True)
    if _robots_denial(body_text) or any(_robots_denial(label) for label in labels):
        return "robots_restriction"
    if (
        len(body_text) <= 4000
        and any(label in {"access denied", "request blocked", "forbidden"} for label in labels)
        and re.search(
            r"\b(?:you do not have permission|not authorized to (?:view|access)|"
            r"your (?:request|access) (?:has been |was )?blocked)\b",
            body_text,
            re.I,
        )
    ):
        return "access_denied"
    if any(
        label
        in {
            "just a moment",
            "verify you are human",
            "verify you are a human",
            "are you a robot",
            "checking your browser",
            "checking your browser before accessing",
        }
        for label in labels
    ):
        return "challenge"
    has_password = soup.find("input", attrs={"type": re.compile(r"^password$", re.I)})
    if has_password and (
        any(
            re.match(r"^(?:log\s*in|sign\s*in|member login)(?:$|\s*[|:\-])", label)
            for label in labels
        )
        or re.search(
            r"/(?:login|log-in|signin|sign-in)(?:\.php|\.html)?/?$", urlsplit(url).path, re.I
        )
    ):
        return "authentication_required"
    return None


def _global_navigation(anchor, target: str) -> bool:
    # Err towards retaining a research lead when site menus contain actual
    # documentation or attachments. This is structural filtering, not relevance
    # judging or a domain-specific exclusion list.
    if (
        anchor.has_attr("download")
        or urlsplit(target).path.lower().endswith(_BINARY_SUFFIXES)
        or re.search(
            r"\b(?:manuals?|downloads?|workshop|repair|attachments?)\b",
            anchor.get_text(" ", strip=True) + " " + unquote(target),
            re.I,
        )
    ):
        return False
    label = anchor.get_text(" ", strip=True)
    if (
        {str(value).lower() for value in anchor.get("rel", [])} & {"next", "prev", "previous"}
        or label.isdigit()
        or re.search(r"\b(?:next|prev|previous)\b", label, re.I)
        or re.search(r"[?&](?:page|pageno|start|offset)=\d+\b", target, re.I)
    ):
        return False
    if any(
        parent.name in {"main", "article"} or parent.get("role") in {"main", "article"}
        for parent in anchor.parents
    ):
        return False
    return any(
        parent.name in {"nav", "header", "footer"}
        or parent.get("role") in {"navigation", "banner", "contentinfo"}
        or str(parent.get("id", "")).lower() in _SITE_CHROME_MARKERS
        or _SITE_CHROME_MARKERS.intersection(
            str(value).lower() for value in parent.get("class", [])
        )
        for parent in anchor.parents
    )


def normalize_url(url: str, base: str | None = None) -> str:
    """Resolve/canonicalize a URL without DNS or fetching it.

    This is syntactic filtering only; PageReader rechecks DNS before fetching.
    """
    if not isinstance(url, str) or not url or any(ord(c) < 32 or ord(c) == 127 for c in url):
        raise UnsafeURL("URL must be nonempty and contain no control characters")
    try:
        value = urljoin(base, url) if base else url
        parts = urlsplit(value)
        scheme = parts.scheme.lower()
        if scheme not in {"http", "https"}:
            raise UnsafeURL("Only HTTP(S) URLs are allowed")
        if parts.username is not None or parts.password is not None:
            raise UnsafeURL("URL credentials are not allowed")
        host = (parts.hostname or "").rstrip(".").lower()
        if not host or "%" in host or "\\" in host or any(c.isspace() for c in host):
            raise UnsafeURL("Invalid hostname")
        if (
            host == "localhost"
            or host.endswith(_UNSAFE_HOST_SUFFIXES)
            or "." not in host
            and ":" not in host
        ):
            raise UnsafeURL("Local hostnames are not allowed")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            host = host.encode("idna").decode("ascii")
            if not re.fullmatch(r"[a-z0-9.-]+", host):
                raise UnsafeURL("Invalid hostname")
        else:
            if not address.is_global or address.is_multicast:
                raise UnsafeURL("Non-public IP addresses are not allowed")
            host = address.compressed
        port = parts.port if parts.port is not None else (443 if scheme == "https" else 80)
        if port not in {80, 443}:
            raise UnsafeURL("Only ports 80 and 443 are allowed")
        authority = f"[{host}]" if ":" in host else host
        if port != (443 if scheme == "https" else 80):
            authority += f":{port}"
        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        query = quote(parts.query, safe="/%?:@!$&'()*+,;=-._~[]")
        return urlunsplit((scheme, authority, path, query, ""))
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, UnsafeURL):
            raise
        raise UnsafeURL("Malformed URL") from exc


class Response(Protocol):
    status: int
    headers: Mapping[str, str]

    def read(self, size: int) -> bytes: ...

    def close(self) -> None: ...


def _resolve_dns(host: str, port: int) -> Iterable[str]:
    return [entry[4][0] for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


class _PooledResponse:
    def __init__(self, response, pool):
        self._response, self._pool = response, pool
        self.status, self.headers = response.status, response.headers

    def read(self, size: int) -> bytes:
        return self._response.read(size, decode_content=False)

    def close(self) -> None:
        self._response.close()
        self._pool.close()


def _pinned_transport(url: str, validated_ip: str, timeout: float) -> Response:
    parts = urlsplit(url)
    host = parts.hostname
    port = parts.port or (443 if parts.scheme == "https" else 80)
    options = {
        "port": port,
        "maxsize": 1,
        "retries": False,
        "timeout": urllib3.Timeout(
            connect=min(5.0, timeout), read=min(5.0, timeout), total=timeout
        ),
    }
    if parts.scheme == "https":
        pool = urllib3.HTTPSConnectionPool(
            validated_ip,
            server_hostname=host,
            assert_hostname=host,
            cert_reqs=ssl.CERT_REQUIRED,
            ca_certs=certifi.where(),
            **options,
        )
    else:
        pool = urllib3.HTTPConnectionPool(validated_ip, **options)
    try:
        response = pool.request(
            "GET",
            urlunsplit(("", "", parts.path or "/", parts.query, "")),
            headers={
                "Host": parts.netloc,
                "User-Agent": "ManualDiscovery/0.1 (text-only research agent)",
                "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.8",
                "Accept-Encoding": "identity",
            },
            redirect=False,
            preload_content=False,
            decode_content=False,
        )
        return _PooledResponse(response, pool)
    except Exception:
        pool.close()
        raise


class PageReader:
    """Read public pages, returning paginated text AND every observed safe link.

    ``page_size`` is characters per page and ``links_per_page`` is links per
    page. A next page exists while either stream has more data. At most four
    bounded page bodies are cached so pagination need not re-fetch the site.
    Links in structural site chrome carry ``context="navigation"`` and appear
    after content links, while preserving order within both groups. No links
    are silently discarded by that classification.
    """

    def __init__(
        self,
        *,
        page_size: int = 16000,
        links_per_page: int = 100,
        max_bytes: int = 2_000_000,
        max_redirects: int = 5,
        timeout: float = 20.0,
        resolver: Callable[[str, int], Iterable[str]] = _resolve_dns,
        transport: Callable[[str, str, float], Response] = _pinned_transport,
    ):
        if min(page_size, links_per_page, max_bytes) <= 0 or timeout <= 0 or max_redirects < 0:
            raise ValueError("Reader limits must be positive (redirects may be zero)")
        self.page_size, self.links_per_page, self.max_bytes = page_size, links_per_page, max_bytes
        self.max_redirects, self.timeout = max_redirects, timeout
        self.resolver, self.transport = resolver, transport
        self._cache: OrderedDict[str, dict] = OrderedDict()

    def _public_ips(self, url: str, remaining: float) -> list[str]:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        # A daemon thread bounds even an operating-system DNS resolver stall.
        results: queue.Queue = queue.Queue(maxsize=1)

        def resolve():
            try:
                results.put((True, list(self.resolver(parts.hostname, port))))
            except Exception as exc:
                results.put((False, exc))

        threading.Thread(target=resolve, daemon=True).start()
        try:
            success, addresses = results.get(timeout=max(0.001, remaining))
        except queue.Empty as exc:
            raise TimeoutError("DNS lookup timed out") from exc
        if not success:
            raise OSError("DNS lookup failed")
        if not addresses:
            raise OSError("DNS returned no addresses")
        checked = []
        for raw in addresses:
            try:
                address = ipaddress.ip_address(raw)
            except ValueError as exc:
                raise UnsafeURL("DNS returned an invalid IP address") from exc
            if not address.is_global or address.is_multicast:
                raise UnsafeURL("DNS resolved to a non-public address")
            if address.compressed not in checked:
                checked.append(address.compressed)
        return sorted(checked, key=lambda item: ":" in item)

    def read(self, url: str, page: int = 0) -> dict:
        result = {
            "url": "",
            "requested_url": "",
            "title": "",
            "status": "error",
            "text": "",
            "links": [],
            "page": page,
            "next_page": None,
        }
        if not isinstance(page, int) or isinstance(page, bool) or page < 0:
            return dict(result, error="page must be a nonnegative integer")
        try:
            requested = normalize_url(url)
            result.update(url=requested, requested_url=requested)
            if requested not in self._cache:
                self._cache[requested] = self._fetch(requested)
                if len(self._cache) > 4:
                    self._cache.popitem(last=False)
            self._cache.move_to_end(requested)
            document = self._cache[requested]
            result.update({k: v for k, v in document.items() if k not in {"text", "links"}})
            text, links = document.get("text", ""), document.get("links", [])
            result["text"] = text[page * self.page_size : (page + 1) * self.page_size]
            result["links"] = links[page * self.links_per_page : (page + 1) * self.links_per_page]
            pages = max(
                1,
                math.ceil(len(text) / self.page_size),
                math.ceil(len(links) / self.links_per_page),
            )
            if page + 1 < pages:
                result["next_page"] = page + 1
            elif page >= pages:
                result.update(status="error", error="Requested page is out of range")
            return result
        except UnsafeURL as exc:
            return dict(result, status="blocked", error=str(exc))
        except Exception as exc:
            # Do not echo HTTP-library exception strings (they can contain URLs
            # with private query tokens or transport configuration).
            return dict(result, status="error", error=f"Page read failed ({type(exc).__name__})")

    def _fetch(self, requested: str) -> dict:
        current, visited = requested, set()
        deadline = time.monotonic() + self.timeout
        for redirect_count in range(self.max_redirects + 1):
            if current in visited:
                return {"url": current, "status": "error", "error": "Redirect loop"}
            visited.add(current)
            if urlsplit(current).path.lower().endswith(_BINARY_SUFFIXES):
                return {
                    "url": current,
                    "status": "binary_link",
                    "content_type": None,
                    "text": "Document/file destination; its body was not downloaded.",
                }
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Page read deadline exceeded")
            ips = self._public_ips(current, remaining)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Page read deadline exceeded")
            response = self.transport(current, ips[0], remaining)
            try:
                headers = {key.lower(): value for key, value in response.headers.items()}
                content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if response.status in _REDIRECTS:
                    location = headers.get("location")
                    if not location:
                        return {
                            "url": current,
                            "status": "error",
                            "error": "Redirect has no Location",
                        }
                    if redirect_count == self.max_redirects:
                        return {
                            "url": current,
                            "status": "error",
                            "error": "Redirect limit reached",
                        }
                    current = normalize_url(location, current)
                    continue
                common = {
                    "url": current,
                    "content_type": content_type or None,
                    "http_status": response.status,
                }
                if response.status < 200 or response.status >= 300:
                    if response.status in {401, 403, 429}:
                        return dict(
                            common,
                            status="blocked",
                            error=f"HTTP {response.status}",
                            block_reason={
                                401: "authentication_required",
                                403: "access_denied",
                                429: "rate_limited",
                            }[response.status],
                            guidance=_BLOCKED_GUIDANCE,
                        )
                    return dict(
                        common,
                        status="error",
                        error=f"HTTP {response.status}",
                    )
                if content_type not in _TEXT_TYPES:
                    return dict(
                        common,
                        status="binary_link" if content_type else "blocked",
                        error=None if content_type else "Missing Content-Type; body not read",
                    )
                if headers.get("content-encoding", "identity").lower() not in {"", "identity"}:
                    return dict(
                        common,
                        status="blocked",
                        error="Compressed response ignored to enforce byte limit",
                    )
                try:
                    length = int(headers.get("content-length", "0"))
                except ValueError:
                    length = 0
                if length > self.max_bytes:
                    return dict(common, status="blocked", error="Page exceeds byte limit")
                body = bytearray()
                while len(body) <= self.max_bytes:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Page read deadline exceeded")
                    # Sniff a small prefix first: a lying Content-Type must not cause
                    # us to read the rest of a PDF/archive before rejecting it.
                    chunk_size = 512 if not body else 65536
                    part = response.read(min(chunk_size, self.max_bytes + 1 - len(body)))
                    if not part:
                        break
                    body.extend(part)
                    if (
                        body.lstrip().startswith(
                            (b"%PDF-", b"PK\x03\x04", b"Rar!", b"\x7fELF", b"MZ", b"7z\xbc\xaf")
                        )
                        or b"\x00" in part
                    ):
                        return dict(
                            common, status="blocked", error="Binary content mislabelled as text"
                        )
                if len(body) > self.max_bytes:
                    return dict(common, status="blocked", error="Page exceeds byte limit")
                # Defend against a server mislabelling common binary documents.
                if (
                    body.startswith((b"%PDF-", b"PK\x03\x04", b"Rar!", b"\x7fELF", b"MZ"))
                    or b"\x00" in body
                ):
                    return dict(
                        common, status="blocked", error="Binary content mislabelled as text"
                    )
                charset = re.search(
                    r"charset\s*=\s*['\"]?([^\s;'\"]+)", headers.get("content-type", ""), re.I
                )
                encoding = charset.group(1) if charset else "utf-8"
                try:
                    decoded = body.decode(encoding, errors="replace")
                except LookupError:
                    decoded = body.decode("utf-8", errors="replace")
                if content_type not in {"text/html", "application/xhtml+xml"}:
                    if not decoded.strip():
                        return dict(common, status="blocked", error="No readable content")
                    if _robots_denial(decoded):
                        return dict(
                            common,
                            status="blocked",
                            block_reason="robots_restriction",
                            error="Explicit robots.txt access denial",
                            guidance=_BLOCKED_GUIDANCE,
                        )
                    return dict(common, status="ok", title="", text=decoded, links=[])
                soup = BeautifulSoup(decoded, "html.parser")
                title = soup.title.get_text(" ", strip=True) if soup.title else ""
                if block_reason := _access_interstitial(soup, title, current):
                    return dict(
                        common,
                        status="blocked",
                        title=title,
                        block_reason=block_reason,
                        error="Access interstitial; requested page content was not available",
                        guidance=_BLOCKED_GUIDANCE,
                    )
                link_base = current
                base_tag = soup.find("base", href=True)
                if base_tag:
                    try:
                        link_base = normalize_url(base_tag["href"], current)
                    except UnsafeURL:
                        pass
                for tag in soup.find_all(
                    ["script", "style", "form", "noscript", "template", "head"]
                ):
                    tag.decompose()
                links, seen = [], {}
                for anchor in soup.find_all("a", href=True):
                    href = anchor.get("href", "")
                    if not href or href.startswith("#"):
                        continue
                    try:
                        target = normalize_url(href, link_base)
                    except UnsafeURL:
                        continue
                    if target not in seen:
                        link = {"url": target, "text": anchor.get_text(" ", strip=True)[:500]}
                        if _global_navigation(anchor, target):
                            link["context"] = "navigation"
                        links.append(link)
                        seen[target] = link
                    elif not _global_navigation(anchor, target):
                        # A site-menu URL mentioned in the actual discussion is
                        # a real lead even if the menu occurred first in HTML.
                        seen[target].pop("context", None)
                links.sort(key=lambda link: link.get("context") == "navigation")
                text = soup.get_text("\n", strip=True)
                if not text and not links:
                    return dict(
                        common,
                        status="blocked",
                        title=title,
                        error="No readable content or links; page may require JavaScript or access",
                        block_reason="javascript_or_access_required",
                        guidance=_BLOCKED_GUIDANCE,
                    )
                return dict(
                    common,
                    status="ok",
                    title=title,
                    text=text,
                    links=links,
                )
            finally:
                response.close()
        raise RuntimeError("Unreachable redirect state")
