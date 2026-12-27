#!/usr/bin/env python3
"""Backend service for the wwang.library-shelf Omarchy shell plugin.

Integrates with BiblioCommons Gateway v2 and Innovative/Clarivate Vega Discover
public library portals worldwide, OverDrive Thunder public catalog metadata for
Libby availability, and Goodreads public profiles / shelf RSS feeds / CSV exports.

Credentials are stored exclusively in the system keyring and passed over stdin
as a single JSON line; never stored in shell.json, state.json, argv, or logs.
"""

from __future__ import annotations

import argparse
import base64
import collections.abc
from concurrent.futures import ThreadPoolExecutor, as_completed
import contextlib
import copy
import csv
from datetime import date, datetime, timedelta, timezone
import fcntl
import hashlib
import hmac
from html import unescape
from html.parser import HTMLParser
import http.client
import http.cookiejar
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zlib


KEYRING_SERVICE = "omarchy.wwang.library-shelf"
USER_AGENT = "OmarchyLibraryShelf/1.0 (+https://omarchy.org)"
CONNECT_TIMEOUT = 8
READ_TIMEOUT = 15
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_CSV_BYTES = 10 * 1024 * 1024
MAX_ITEMS = 200
MAX_TOPICS = 50
MAX_LIBRARIES = 20
MAX_SEARCH_RESULTS = 40
MAX_REDIRECTS = 4
GOODREADS_SYNC_INTERVAL_SECONDS = 24 * 3600
GOODREADS_WAF_COOLDOWN_HOURS = 72

SLUG_RE = re.compile(r"^[a-z0-9-]{2,32}$")
GOODREADS_USER_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
ISO_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
TAG_RE = re.compile(r"<[a-zA-Z!/][^>]*>")
CAPTCHA_RE = re.compile(r"g-recaptcha|cf-turnstile|h-captcha|hcaptcha|captcha_form", re.IGNORECASE)
_DNS_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_RESERVED_HOST_SUFFIXES = (
    ".local",
    ".internal",
    ".localhost",
    ".lan",
    ".home",
    ".arpa",
    ".localdomain",
    ".invalid",
)

ALLOWED_HTTPS_HOSTS = {
    "gateway.bibliocommons.com",
    "thunder.api.overdrive.com",
    "www.goodreads.com",
    "libbyapp.com",
}
ALLOWED_HTTPS_SUFFIXES = (
    ".bibliocommons.com",
    ".overdrive.com",
    ".iiivega.com",
)

DEFAULT_LIBRARIES: list[dict] = []

DEFAULT_PREFS = {
    "goodreadsUser": "",
    "goodreadsRss": "",
    "returnWarnDays": 3,
    "pickupWarnDays": 2,
    "autoSync": True,
    "syncIntervalMinutes": 60,
    "notificationsEnabled": True,
}


def now_utc_iso() -> str:
    """Return current UTC ISO-8601 timestamp without fractional seconds."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_local() -> date:
    """Return current local calendar date."""
    return datetime.now().date()


def neutralize_markup(value: object, max_len: int = 200) -> str:
    """Strip HTML/XML markup and control chars so strings are inert plain text."""
    if value is None:
        return ""
    text = str(value)
    if max_len > 0 and len(text) > max_len * 4:
        text = text[: max_len * 4]
    for _ in range(3):
        decoded = unescape(text)
        if decoded == text:
            break
        text = decoded
    text = re.sub(r"(?is)<\s*(script|style)[^>]*>.*?<\s*/\s*\1\s*>", " ", text)
    text = TAG_RE.sub(" ", text)
    text = text.replace("<", "\u2039").replace(">", "\u203a")
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if max_len > 0 and len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def validate_slug(value: str) -> str:
    """Validate and return a lowercase BiblioCommons or OverDrive library slug."""
    slug = str(value or "").strip().lower()
    if not SLUG_RE.match(slug):
        raise ValueError(f"Invalid library slug: {neutralize_markup(slug, 40)}")
    return slug


def parse_library_slug(value: str) -> str:
    """Extract and validate a BiblioCommons subdomain from a URL, host, or slug."""
    raw = str(value or "").strip().lower()
    if not raw:
        raise ValueError("Library URL or slug is required")
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").lower().rstrip(".")
        if host.endswith(".bibliocommons.com") and len(host) > len(".bibliocommons.com"):
            sub = host[: -len(".bibliocommons.com")]
            if "." not in sub and sub not in ("gateway", "www", "cor-cdn-static"):
                return validate_slug(sub)
        raise ValueError("Enter a *.bibliocommons.com URL or library subdomain slug")
    if "." in raw:
        host = raw.split("/", 1)[0].rstrip(".")
        if host.endswith(".bibliocommons.com") and len(host) > len(".bibliocommons.com"):
            sub = host[: -len(".bibliocommons.com")]
            if "." not in sub and sub not in ("gateway", "www", "cor-cdn-static"):
                return validate_slug(sub)
        raise ValueError("Enter a *.bibliocommons.com URL or library subdomain slug")
    return validate_slug(raw)


def validate_custom_https_host(host: str) -> str:
    """Validate a public custom catalog hostname (rejects IPs, localhost, and private suffixes)."""
    h = str(host or "").strip().lower().rstrip(".")
    if not h or len(h) > 253 or any(ch.isspace() or ch in ":@/?#" for ch in h):
        raise ValueError("Invalid library catalog host")
    if h == "localhost" or any(h.endswith(suf) for suf in _RESERVED_HOST_SUFFIXES):
        raise ValueError("Invalid library catalog host")
    try:
        ipaddress.ip_address(h)
        raise ValueError("IP addresses are not permitted")
    except ValueError as exc:
        if "IP addresses" in str(exc):
            raise
    if not _DNS_HOST_RE.match(h):
        raise ValueError("Invalid library catalog host")
    tld = h.rsplit(".", 1)[-1]
    if len(tld) < 2 or not tld.isalpha():
        raise ValueError("Invalid library catalog host")
    return h


def parse_library_input(value: str) -> tuple[str, str]:
    """Detect whether user input refers to a BiblioCommons slug/host or Vega Discover host."""
    raw = str(value or "").strip().lower()
    if not raw:
        raise ValueError("Library URL or slug is required")
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError("Only HTTPS library URLs are permitted")
        if parsed.username is not None or parsed.password is not None or parsed.port is not None:
            raise ValueError("URL credentials and custom ports are not permitted")
        host = parsed.hostname.lower().rstrip(".")
        if host.endswith(".bibliocommons.com") or host == "bibliocommons.com":
            return "bibliocommons", parse_library_slug(raw)
        return "vega", validate_custom_https_host(host)
    if ":" in raw and raw.split(":", 1)[0].isalpha():
        raise ValueError("Only HTTPS library URLs or domain names are permitted")
    if "." in raw:
        host = raw.split("/", 1)[0].rstrip(".")
        if host.endswith(".bibliocommons.com") or host == "bibliocommons.com":
            return "bibliocommons", parse_library_slug(raw)
        return "vega", validate_custom_https_host(host)
    return "bibliocommons", validate_slug(raw)


def library_provider(lib: dict | None) -> str:
    """Return normalized provider identifier ('bibliocommons' or 'vega')."""
    if isinstance(lib, dict) and str(lib.get("provider") or "").strip().lower() == "vega":
        return "vega"
    return "bibliocommons"


def _is_library_disconnected(lib: dict | None) -> bool:
    """Return True when a library entry is explicitly marked disconnected."""
    if not isinstance(lib, dict):
        return True
    return str(lib.get("accountState") or "").strip().lower() == "disconnected"


def _is_library_connected(lib: dict | None) -> bool:
    """Return True only when a library is not disconnected and has keyring credentials."""
    if _is_library_disconnected(lib):
        return False
    return KeyringStore.has_credentials(lib["slug"], provider=library_provider(lib))  # type: ignore[index]


def validate_goodreads_user(value: str) -> str:
    """Validate Goodreads user ID or slug."""
    raw = str(value or "").strip()
    if raw.startswith("https://"):
        parsed = urllib.parse.urlsplit(raw)
        if parsed.netloc.lower() == "www.goodreads.com":
            m = re.match(r"^/user/show/([0-9A-Za-z_-]{1,64})", parsed.path)
            if m:
                raw = m.group(1)
    if not GOODREADS_USER_RE.match(raw):
        raise ValueError("Invalid Goodreads profile ID or slug")
    return raw


def is_allowed_host(host: str) -> bool:
    """Return True if host is explicitly allowlisted for outbound HTTPS."""
    h = host.lower().rstrip(".")
    if not h or h == "localhost" or re.match(r"^\d+\.\d+\.\d+\.\d+$", h) or ":" in h:
        return False
    if h in ALLOWED_HTTPS_HOSTS:
        return True
    return any(h.endswith(suffix) and len(h) > len(suffix) for suffix in ALLOWED_HTTPS_SUFFIXES)


def validate_https_url(
    url: str,
    extra_hosts: set[str] | None = None,
    additional_hosts: set[str] | None = None,
) -> str:
    """Ensure URL is strict HTTPS on an allowlisted host without userinfo/ports."""
    raw = str(url or "").strip()
    if not raw or any(ch.isspace() or ord(ch) < 32 for ch in raw):
        raise ValueError("Invalid URL")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Only HTTPS URLs are permitted")
    if parsed.username is not None or parsed.password is not None or (parsed.port not in (None, 443)):
        raise ValueError("URL credentials and custom ports are not permitted")
    host = parsed.hostname.lower().rstrip(".")
    if extra_hosts is not None:
        if host not in {h.lower().rstrip(".") for h in extra_hosts}:
            raise ValueError(f"Host not allowed: {host}")
    else:
        add_set = {h.lower().rstrip(".") for h in additional_hosts} if additional_hosts else set()
        if not is_allowed_host(host) and host not in add_set:
            raise ValueError(f"Host not allowed: {host}")
    return urllib.parse.urlunsplit(("https", host, parsed.path, parsed.query, ""))


def parse_iso_date(value: object) -> str:
    """Extract YYYY-MM-DD from an ISO date/datetime string, or return empty string."""
    if not value:
        return ""
    m = ISO_DATE_RE.match(str(value).strip())
    if not m:
        return ""
    try:
        date.fromisoformat(m.group(1))
        return m.group(1)
    except ValueError:
        return ""


def days_until(iso_date: str, ref: date | None = None) -> int | None:
    """Compute signed calendar days from today until iso_date."""
    clean = parse_iso_date(iso_date)
    if not clean:
        return None
    base = ref or today_local()
    return (date.fromisoformat(clean) - base).days


def state_dir_path() -> Path:
    """Return per-user state directory outside the Omarchy plugin folder."""
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return base / "omarchy-library-shelf"


def state_file_path() -> Path:
    """Return path to persisted library state JSON."""
    return state_dir_path() / "state.json"


def default_state() -> dict:
    """Create clean initial state for a fresh marketplace installation."""
    return {
        "version": 1,
        "stateRevision": 0,
        "libraries": [],
        "loans": [],
        "holds": [],
        "manualItems": [],
        "goodreadsBooks": [],
        "goodreadsToReadCount": 0,
        "bookAvailability": {},
        "researchTopics": [],
        "prefs": dict(DEFAULT_PREFS),
        "lastSync": "",
        "lastGoodreadsSync": "",
        "goodreadsError": "",
        "goodreadsBlockedUntil": "",
        "lastError": "",
        "notified": {},
    }


def load_state() -> dict:
    """Load persisted state JSON and merge missing default fields safely."""
    path = state_file_path()
    base = default_state()
    if not path.is_file():
        return base
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return base
    except (OSError, ValueError):
        return base

    for key in ("loans", "holds", "manualItems", "goodreadsBooks", "researchTopics"):
        if isinstance(data.get(key), list):
            base[key] = data[key][:MAX_ITEMS]

    if isinstance(data.get("bookAvailability"), dict):
        avail_map = {}
        for k, v in list(data["bookAvailability"].items())[:100]:
            if isinstance(v, dict):
                avail_map[str(k)[:120]] = v
        base["bookAvailability"] = avail_map

    if isinstance(data.get("goodreadsToReadCount"), (int, float)):
        base["goodreadsToReadCount"] = max(0, int(data["goodreadsToReadCount"]))

    if isinstance(data.get("libraries"), list):
        seen = set()
        libs = []
        for entry in data["libraries"][:MAX_LIBRARIES]:
            if isinstance(entry, dict) and SLUG_RE.match(str(entry.get("slug", ""))):
                slug = entry["slug"]
                if slug not in seen:
                    seen.add(slug)
                    libs.append(entry)
        base["libraries"] = libs

    if isinstance(data.get("prefs"), dict):
        merged_prefs = dict(DEFAULT_PREFS)
        for k, v in data["prefs"].items():
            if k in merged_prefs:
                merged_prefs[k] = v
        base["prefs"] = merged_prefs

    raw_rev = data.get("stateRevision")
    if isinstance(raw_rev, int) and not isinstance(raw_rev, bool) and raw_rev >= 0:
        base["stateRevision"] = raw_rev

    for key in ("lastSync", "lastGoodreadsSync", "goodreadsError", "goodreadsBlockedUntil", "lastError"):
        if isinstance(data.get(key), str):
            base[key] = data[key]

    if isinstance(data.get("notified"), dict):
        base["notified"] = {
            str(k)[:120]: str(v)[:32]
            for k, v in list(data["notified"].items())[:400]
            if isinstance(v, str)
        }
    return base


def save_state(state: dict) -> None:
    """Persist state JSON atomically with 0600 permissions."""
    directory = state_dir_path()
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    target = state_file_path()
    fd, tmp_name = tempfile.mkstemp(prefix=".state.", suffix=".tmp", dir=str(directory))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def state_lock_path() -> Path:
    """Return path to the inter-process state lock file."""
    return state_dir_path() / ".state.lock"


@contextlib.contextmanager
def state_lock():
    """Serialize state.json read-modify-write transactions across processes."""
    directory = state_dir_path()
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    lock_path = state_lock_path()
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.chmod(lock_path, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def commit_state_update(mutate_fn, *, fallback_state: dict | None = None) -> dict:
    """Reload freshest state under lock, apply field-scoped mutate_fn, bump stateRevision, and persist atomically."""
    with state_lock():
        if state_file_path().is_file():
            fresh = load_state()
        elif fallback_state is not None:
            fresh = copy.deepcopy(fallback_state)
        else:
            fresh = default_state()
        result = mutate_fn(fresh)
        if result is False:
            if fallback_state is not None:
                fallback_state.clear()
                fallback_state.update(fresh)
            return fresh
        fresh["stateRevision"] = int(fresh.get("stateRevision") or 0) + 1
        save_state(fresh)
        if fallback_state is not None:
            fallback_state.clear()
            fallback_state.update(fresh)
        return fresh


class HttpError(Exception):
    """Base network error for stdlib HTTP transport."""


class HttpTimeoutError(HttpError):
    """Raised on socket connect/read timeout."""


class HttpConnectionError(HttpError):
    """Raised on DNS/TLS/HTTP connection failure."""


class CaseInsensitiveDict(collections.abc.MutableMapping):
    """HTTP header mapping with case-insensitive lookup and original-key iteration."""

    def __init__(self, initial=None, **kwargs) -> None:
        self._store: dict[str, tuple[str, str]] = {}
        if initial is not None:
            self.update(initial)
        if kwargs:
            self.update(kwargs)

    def __getitem__(self, key: str) -> str:
        return self._store[str(key).lower()][1]

    def __setitem__(self, key: str, value: object) -> None:
        k = str(key)
        self._store[k.lower()] = (k, str(value))

    def __delitem__(self, key: str) -> None:
        del self._store[str(key).lower()]

    def __iter__(self):
        return (orig for orig, _ in self._store.values())

    def __len__(self) -> int:
        return len(self._store)

    def copy(self) -> CaseInsensitiveDict:
        return CaseInsensitiveDict(self)


def validate_public_dns(host: str) -> None:
    """Guard against DNS rebinding to loopback, RFC1918, or link-local addresses."""
    if os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"):
        return
    clean_host = str(host or "").strip().lower().rstrip(".")
    if not clean_host:
        raise ValueError("Invalid host")
    if is_allowed_host(clean_host):
        return
    try:
        infos = socket.getaddrinfo(clean_host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise HttpConnectionError(f"DNS lookup failed for {clean_host}: {exc}") from exc
    if not infos:
        raise HttpConnectionError(f"DNS lookup returned no addresses for {clean_host}")
    for _fam, _kind, _proto, _canon, sockaddr in infos:
        ip_raw = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(ip_raw)
        except ValueError as exc:
            raise ValueError(f"Host resolves to invalid IP address: {clean_host}") from exc
        if not ip_obj.is_global:
            raise ValueError(f"Host resolves to non-public IP: {clean_host}")


class HttpResponse:
    """Requests-compatible bounded HTTP response backed by urllib/http.client."""

    def __init__(
        self,
        status_code: int,
        headers=None,
        url: str = "",
        raw=None,
        content: bytes | None = None,
    ) -> None:
        self.status_code = int(status_code)
        self.headers = headers if isinstance(headers, CaseInsensitiveDict) else CaseInsensitiveDict(headers or {})
        self.url = url
        self._raw = raw
        self._content = content

    def iter_content(self, chunk_size: int = 16384):
        if self._raw is None:
            buf = self._content or b""
            for i in range(0, len(buf), chunk_size):
                yield buf[i : i + chunk_size]
            return

        enc = str(self.headers.get("Content-Encoding") or "").strip().lower()
        decomp = None
        raw_deflate_retry = False
        if "gzip" in enc:
            decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif "deflate" in enc:
            decomp = zlib.decompressobj()
            raw_deflate_retry = True

        comp_total = 0
        decomp_total = 0
        try:
            while True:
                raw_chunk = self._raw.read(chunk_size)
                if not raw_chunk:
                    break
                comp_total += len(raw_chunk)
                if comp_total > MAX_RESPONSE_BYTES:
                    raise ValueError("Response exceeded maximum allowed size")
                if decomp is None:
                    decomp_total += len(raw_chunk)
                    if decomp_total > MAX_RESPONSE_BYTES:
                        raise ValueError("Response exceeded maximum allowed size")
                    yield raw_chunk
                    continue

                budget = MAX_RESPONSE_BYTES - decomp_total + 1
                try:
                    out = decomp.decompress(raw_chunk, budget)
                    raw_deflate_retry = False
                except zlib.error:
                    if not raw_deflate_retry:
                        raise
                    decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                    raw_deflate_retry = False
                    out = decomp.decompress(raw_chunk, budget)

                decomp_total += len(out)
                if decomp_total > MAX_RESPONSE_BYTES:
                    raise ValueError("Response exceeded maximum allowed size")
                if out:
                    yield out

            if decomp is not None:
                budget = MAX_RESPONSE_BYTES - decomp_total + 1
                tail = decomp.flush(budget)
                decomp_total += len(tail)
                if decomp_total > MAX_RESPONSE_BYTES:
                    raise ValueError("Response exceeded maximum allowed size")
                if tail:
                    yield tail
        except (TimeoutError, socket.timeout) as exc:
            raise HttpTimeoutError(f"Timed out reading response from {self.url}") from exc
        except (http.client.HTTPException, OSError, zlib.error) as exc:
            raise HttpConnectionError(f"Stream read failed for {self.url}: {exc}") from exc

    @property
    def content(self) -> bytes:
        if self._content is None:
            chunks = list(self.iter_content())
            self._content = b"".join(chunks)
            self.close()
        return self._content

    @property
    def text(self) -> str:
        ctype = str(self.headers.get("Content-Type") or "")
        charset = "utf-8"
        m = re.search(r"charset=([A-Za-z0-9._-]+)", ctype, re.IGNORECASE)
        if m:
            charset = m.group(1).strip("\"'")
        try:
            return self.content.decode(charset, "replace")
        except LookupError:
            return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)

    def close(self) -> None:
        raw = self._raw
        self._raw = None
        if raw is not None:
            try:
                raw.close()
            except Exception:
                pass


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disable urllib automatic redirect following so safe_request validates each hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpSession:
    """Stdlib HTTPS session with cookie jar, TLS verification, and manual redirect control."""

    def __init__(self) -> None:
        self.headers = CaseInsensitiveDict(
            {
                "User-Agent": USER_AGENT,
                "Accept-Encoding": "gzip, deflate",
            }
        )
        self.cookies = http.cookiejar.CookieJar()
        ctx = ssl.create_default_context()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ctx),
            urllib.request.HTTPCookieProcessor(self.cookies),
            _NoRedirectHandler(),
        )
        self._opener.addheaders = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | collections.abc.Mapping | None = None,
        json: dict | list | None = None,
        data: dict | str | bytes | None = None,
        params: dict | list | None = None,
        timeout: float | tuple[float, float] = READ_TIMEOUT,
        allow_redirects: bool = False,
        stream: bool = True,
    ) -> HttpResponse:
        del allow_redirects, stream
        req_url = str(url)
        if params:
            split = urllib.parse.urlsplit(req_url)
            existing = urllib.parse.parse_qsl(split.query, keep_blank_values=True)
            extra = list(params.items()) if isinstance(params, collections.abc.Mapping) else list(params)
            merged_q = existing + [(str(k), "" if v is None else str(v)) for k, v in extra]
            req_url = urllib.parse.urlunsplit(
                (split.scheme, split.netloc, split.path, urllib.parse.urlencode(merged_q, doseq=True), split.fragment)
            )

        parsed = urllib.parse.urlsplit(req_url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError("Only HTTPS URLs are permitted")
        validate_public_dns(parsed.hostname)

        merged_headers = CaseInsensitiveDict(self.headers)
        if headers:
            merged_headers.update(headers)

        method_upper = method.upper()
        body: bytes | None = None
        if json is not None:
            import json as _json

            body = _json.dumps(json).encode("utf-8")
            if "content-type" not in merged_headers:
                merged_headers["Content-Type"] = "application/json"
        elif data is not None:
            if isinstance(data, bytes):
                body = data
            elif isinstance(data, str):
                body = data.encode("utf-8")
            else:
                body = urllib.parse.urlencode(data, doseq=True).encode("utf-8")
                if "content-type" not in merged_headers:
                    merged_headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif method_upper in ("POST", "PUT", "PATCH"):
            body = b""

        req = urllib.request.Request(req_url, data=body, method=method_upper)
        for k, v in merged_headers.items():
            req.add_header(str(k), str(v))

        eff_timeout = max(float(timeout[0]), float(timeout[1])) if isinstance(timeout, tuple) else float(timeout)
        try:
            fp = self._opener.open(req, timeout=eff_timeout)
            return HttpResponse(
                status_code=getattr(fp, "status", None) or getattr(fp, "code", 200),
                headers=CaseInsensitiveDict(fp.headers.items() if fp.headers else []),
                url=req_url,
                raw=fp,
            )
        except urllib.error.HTTPError as err:
            return HttpResponse(
                status_code=int(err.code),
                headers=CaseInsensitiveDict(err.headers.items() if err.headers else []),
                url=req_url,
                raw=err,
            )
        except (TimeoutError, socket.timeout) as exc:
            raise HttpTimeoutError(f"Request timed out for {parsed.hostname}") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise HttpTimeoutError(f"Request timed out for {parsed.hostname}") from exc
            raise HttpConnectionError(f"Connection failed for {parsed.hostname}: {exc.reason}") from exc
        except (http.client.HTTPException, OSError) as exc:
            raise HttpConnectionError(f"Connection failed for {parsed.hostname}: {exc}") from exc


def _read_bounded_response(resp: HttpResponse, max_seconds: float | None = None) -> HttpResponse:
    """Drain bounded response payload with optional wall-clock timeout and close stream."""
    deadline = (time.monotonic() + max_seconds) if max_seconds is not None else None
    chunks = []
    total = 0
    try:
        for chunk in resp.iter_content(chunk_size=16384):
            if deadline is not None and time.monotonic() > deadline:
                raise HttpTimeoutError("Timed out reading HTTP response")
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise ValueError("Response exceeded maximum allowed size")
            chunks.append(chunk)
        resp._content = b"".join(chunks)
    finally:
        resp.close()
    return resp


def safe_request(
    session: HttpSession,
    method: str,
    url: str,
    *,
    extra_hosts: set[str] | None = None,
    additional_hosts: set[str] | None = None,
    headers: dict[str, str] | None = None,
    json_body: dict | list | None = None,
    data: dict | None = None,
    params: dict | None = None,
    retries: int = 1,
) -> HttpResponse:
    """Execute bounded HTTPS request with manual redirect validation and size cap."""
    current_url = validate_https_url(url, extra_hosts=extra_hosts, additional_hosts=additional_hosts)
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)

    for attempt in range(retries + 1):
        try:
            url_cursor = current_url
            req_method = method.upper()
            req_json = json_body
            req_data = data
            req_params = params

            for _hop in range(MAX_REDIRECTS + 1):
                resp = session.request(
                    req_method,
                    url_cursor,
                    headers=req_headers,
                    json=req_json,
                    data=req_data,
                    params=req_params,
                    timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                    allow_redirects=False,
                    stream=True,
                )
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location", "")
                    resp.close()
                    if not location:
                        return resp
                    next_url = urllib.parse.urljoin(url_cursor, location)
                    url_cursor = validate_https_url(
                        next_url, extra_hosts=extra_hosts, additional_hosts=additional_hosts
                    )
                    if resp.status_code in (301, 302, 303):
                        req_method = "GET"
                        req_json = None
                        req_data = None
                        req_params = None
                    continue

                return _read_bounded_response(resp, max_seconds=READ_TIMEOUT * 2)

            raise ValueError("Too many HTTP redirects")
        except (HttpTimeoutError, HttpConnectionError):
            if attempt >= retries:
                raise
            time.sleep(0.3)

    raise RuntimeError("Unreachable")


class KeyringUnavailableError(RuntimeError):
    """Raised when no system keyring backend is available."""


class KeyringStore:
    """Secure credential storage backed by libsecret secret-tool with python-keyring fallback."""

    @staticmethod
    def _account_key(slug: str, provider: str = "bibliocommons") -> str:
        prefix = "vega" if str(provider or "").strip().lower() == "vega" else "bibliocommons"
        return f"{prefix}:{validate_slug(slug)}"

    @classmethod
    def _backend_get(cls, service: str, account: str) -> str | None:
        if shutil.which("secret-tool"):
            try:
                res = subprocess.run(
                    ["secret-tool", "lookup", "service", service, "username", account],
                    shell=False,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if res.returncode == 0 and res.stdout:
                    return res.stdout.rstrip("\r\n")
                return None
            except (OSError, subprocess.SubprocessError):
                return None
        try:
            import keyring  # type: ignore[import-not-found]
        except ImportError:
            return None
        return keyring.get_password(service, account)

    @classmethod
    def _backend_set(cls, service: str, account: str, payload: str) -> None:
        if shutil.which("secret-tool"):
            res = subprocess.run(
                [
                    "secret-tool",
                    "store",
                    f"--label=Library Shelf ({account})",
                    "service",
                    service,
                    "username",
                    account,
                ],
                input=payload,
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                timeout=8,
            )
            if res.returncode != 0:
                raise RuntimeError("Failed to store credentials in system keyring")
            return
        try:
            import keyring  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "System keyring unavailable: install libsecret (secret-tool) or python-keyring"
            ) from exc
        keyring.set_password(service, account, payload)

    @classmethod
    def _backend_delete(cls, service: str, account: str) -> None:
        if shutil.which("secret-tool"):
            try:
                res = subprocess.run(
                    ["secret-tool", "clear", "service", service, "username", account],
                    shell=False,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise RuntimeError(
                    f"Failed to delete credentials from system keyring: {neutralize_markup(exc, 120)}"
                ) from exc
            if res.returncode == 0:
                return
            stderr_msg = neutralize_markup(getattr(res, "stderr", "") or "", 120)
            if stderr_msg or res.returncode != 1:
                raise RuntimeError(
                    f"Failed to delete credentials from system keyring: {stderr_msg or f'exit {res.returncode}'}"
                )
            try:
                chk = subprocess.run(
                    ["secret-tool", "lookup", "service", service, "username", account],
                    shell=False,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise RuntimeError(
                    f"Failed to delete credentials from system keyring: {neutralize_markup(exc, 120)}"
                ) from exc
            chk_err = neutralize_markup(getattr(chk, "stderr", "") or "", 120)
            chk_out = getattr(chk, "stdout", "") or ""
            if chk_err:
                raise RuntimeError(f"Failed to delete credentials from system keyring: {chk_err}")
            if chk.returncode == 0 or bool(chk_out):
                raise RuntimeError(
                    "Failed to delete credentials from system keyring: credentials still present"
                )
            if chk.returncode != 1:
                raise RuntimeError(
                    f"Failed to verify keyring credential removal: exit {chk.returncode}"
                )
            return
        try:
            import keyring  # type: ignore[import-not-found]
        except ImportError as exc:
            raise KeyringUnavailableError(
                "System keyring unavailable: install libsecret (secret-tool) or python-keyring"
            ) from exc
        try:
            keyring.delete_password(service, account)
        except Exception as exc:
            delete_err_cls = getattr(getattr(keyring, "errors", None), "PasswordDeleteError", None)
            if delete_err_cls is not None and isinstance(exc, delete_err_cls):
                try:
                    remaining = keyring.get_password(service, account)
                except Exception as chk_exc:
                    raise RuntimeError(
                        f"Failed to delete credentials from system keyring: {neutralize_markup(chk_exc, 120)}"
                    ) from chk_exc
                if remaining is None:
                    return
                raise RuntimeError(
                    "Failed to delete credentials from system keyring: credentials still present"
                ) from exc
            raise RuntimeError(
                f"Failed to delete credentials from system keyring: {neutralize_markup(exc, 120)}"
            ) from exc

    @classmethod
    def has_credentials(cls, slug: str, provider: str = "bibliocommons") -> bool:
        creds = cls.get_credentials(slug, provider=provider)
        return bool(creds and creds.get("username") and creds.get("pin"))

    @classmethod
    def get_credentials(cls, slug: str, provider: str = "bibliocommons") -> dict[str, str] | None:
        try:
            raw = cls._backend_get(KEYRING_SERVICE, cls._account_key(slug, provider=provider))
        except Exception:
            return None
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("username") and parsed.get("pin"):
                return {
                    "username": str(parsed["username"]),
                    "pin": str(parsed["pin"]),
                }
        except ValueError:
            return None
        return None

    @classmethod
    def set_credentials(cls, slug: str, username: str, pin: str, provider: str = "bibliocommons") -> None:
        user_clean = str(username or "").strip()
        pin_clean = str(pin or "").strip()
        if not user_clean or not pin_clean:
            raise ValueError("Card number and PIN are required")
        if len(user_clean) > 128 or len(pin_clean) > 128:
            raise ValueError("Credentials exceed maximum length")
        payload = json.dumps({"username": user_clean, "pin": pin_clean})
        cls._backend_set(KEYRING_SERVICE, cls._account_key(slug, provider=provider), payload)

    @classmethod
    def delete_credentials(cls, slug: str, provider: str = "bibliocommons") -> None:
        cls._backend_delete(KEYRING_SERVICE, cls._account_key(slug, provider=provider))


class _LoginFormParser(HTMLParser):
    """Extract hidden login form fields from a BiblioCommons Rails login page."""

    def __init__(self) -> None:
        super().__init__()
        self.in_login_form = False
        self.form_action = ""
        self.hidden_inputs: dict[str, str] = {}
        self.csrf_token = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta" and attr_map.get("name") == "csrf-token":
            self.csrf_token = attr_map.get("content", "")
        elif tag == "form":
            action = attr_map.get("action", "")
            if "/user/login" in action or "login" in attr_map.get("class", "").lower():
                self.in_login_form = True
                self.form_action = action
        elif tag == "input" and self.in_login_form:
            itype = attr_map.get("type", "").lower()
            name = attr_map.get("name", "")
            if itype == "hidden" and name:
                self.hidden_inputs[name] = attr_map.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self.in_login_form:
            self.in_login_form = False


def _clean_catalog_title_author(title: str, author: str) -> tuple[str, str]:
    """Normalize MARC spacing and split unlinked `Title / Author.` records."""
    clean_t = neutralize_markup(title, 180)
    clean_t = re.sub(r"\s+:\s+", ": ", clean_t)
    clean_a = neutralize_markup(author, 120)
    if not clean_a and " / " in clean_t:
        m = re.match(r"^(.*?)\s*/\s*([^/]{2,70}?)\.?\s*$", clean_t)
        if m:
            cand_t = m.group(1).strip().rstrip(".,;:")
            cand_a = m.group(2).strip().rstrip(".")
            if len(cand_t) >= 3 and re.search(r"[A-Za-z\u4e00-\u9fff]", cand_a):
                clean_t = neutralize_markup(cand_t, 180)
                clean_a = neutralize_markup(cand_a, 120)
    return clean_t or "Untitled", clean_a


def _probe_overdrive_key(session: HttpSession, candidate: str) -> str | None:
    """Return OverDrive library display name if candidate exists in Thunder API."""
    try:
        clean = validate_slug(candidate)
    except ValueError:
        return None
    try:
        resp = safe_request(
            session,
            "GET",
            f"https://thunder.api.overdrive.com/v2/libraries/{clean}",
            retries=0,
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict) and data.get("name"):
                return str(data["name"])
    except Exception:
        return None
    return None


_GENERIC_OD_SUBDOMAINS = {
    "www", "help", "frontline", "resources", "company",
    "developer", "app", "api", "thunder", "libbyapp", "meet",
}
_GENERIC_LIB_WORDS = {
    "the", "and", "for", "public", "library", "libraries",
    "county", "city", "district", "system",
}


def _discover_overdrive_key(
    session: HttpSession,
    raw_blob: str,
    long_name: str,
    fallback_slug: str = "",
) -> str:
    """Find and validate an OverDrive library key from catalog metadata."""
    candidates: list[str] = []
    for match in re.findall(r"([a-z0-9-]+)\.overdrive\.com", raw_blob or "", re.IGNORECASE):
        cand = match.lower()
        if cand not in _GENERIC_OD_SUBDOMAINS and cand not in candidates:
            candidates.append(cand)
    for cand in candidates[:4]:
        if _probe_overdrive_key(session, cand):
            return cand
    if fallback_slug:
        od_name = _probe_overdrive_key(session, fallback_slug)
        if od_name:
            lib_words = {w for w in re.findall(r"[a-z]{3,}", long_name.lower()) if w not in _GENERIC_LIB_WORDS}
            od_words = {w for w in re.findall(r"[a-z]{3,}", od_name.lower()) if w not in _GENERIC_LIB_WORDS}
            if lib_words & od_words:
                return fallback_slug
    return ""


def _derive_short_name(long_name: str, fallback: str = "") -> str:
    """Shorten a full library name cleanly for compact UI chips."""
    clean = neutralize_markup(long_name or fallback, 80)
    short = re.sub(
        r"\s+(?:Public|City|County|District)\s+Librar(?:y|ies)\s*$",
        "",
        clean,
        flags=re.IGNORECASE,
    ).strip()
    if len(short) < 3:
        short = re.sub(r"\s+Librar(?:y|ies)\s*$", "", clean, flags=re.IGNORECASE).strip()
    candidate = short if len(short) >= 3 else clean
    return neutralize_markup(candidate or fallback, 28)


class BiblioCommonsClient:
    """Client for BiblioCommons public search/availability and authenticated patron APIs."""

    def __init__(self, session_factory=HttpSession) -> None:
        self.session_factory = session_factory

    def _new_session(self, slug: str) -> HttpSession:
        session = self.session_factory()
        session.headers.update(
            {
                "Accept": "application/json, text/plain, */*",
                "Origin": f"https://{slug}.bibliocommons.com",
                "Referer": f"https://{slug}.bibliocommons.com/",
            }
        )
        return session

    @staticmethod
    def _extract_account_id(payload: dict) -> str:
        auth = payload.get("auth") or {}
        for key in ("currentAccountId", "accountId"):
            val = auth.get(key)
            if val:
                return str(val)
        accounts = (payload.get("entities") or {}).get("accounts") or {}
        if isinstance(accounts, dict):
            for acc_id, acc_obj in accounts.items():
                if isinstance(acc_obj, dict) and acc_obj.get("loggedIn") is False:
                    continue
                if acc_id:
                    return str(acc_id)
        for key in ("currentUserId", "userId"):
            val = auth.get(key)
            if val:
                return str(val)
        return ""

    def login(self, slug: str, username: str, pin: str) -> tuple[HttpSession, str]:
        """Authenticate against BiblioCommons and return (session, account_id)."""
        slug = validate_slug(slug)
        session = self._new_session(slug)

        # Primary path: BiblioCommons Gateway v2 /sessions
        resp = safe_request(
            session,
            "POST",
            f"https://gateway.bibliocommons.com/v2/libraries/{slug}/sessions",
            json_body={
                "username": username,
                "password": pin,
                "destination": f"https://{slug}.bibliocommons.com/v2/checkedout",
            },
        )
        if CAPTCHA_RE.search(resp.text or ""):
            raise PermissionError("captcha_required")

        cur = safe_request(
            session,
            "GET",
            f"https://gateway.bibliocommons.com/v2/libraries/{slug}/sessions/current",
        )
        if cur.status_code == 200:
            try:
                cur_json = cur.json()
            except ValueError:
                cur_json = {}
            acc_id = self._extract_account_id(cur_json)
            if acc_id:
                return session, acc_id

        # Fallback path: Rails login form with authenticity_token
        login_url = f"https://{slug}.bibliocommons.com/user/login"
        page = safe_request(session, "GET", login_url, headers={"Accept": "text/html"})
        if CAPTCHA_RE.search(page.text or ""):
            raise PermissionError("captcha_required")

        parser = _LoginFormParser()
        parser.feed(page.text or "")
        payload = dict(parser.hidden_inputs)
        if parser.csrf_token and "authenticity_token" not in payload:
            payload["authenticity_token"] = parser.csrf_token
        payload.update(
            {
                "name": username,
                "user_pin": pin,
                "local": payload.get("local", "false"),
            }
        )
        post_url = urllib.parse.urljoin(login_url, parser.form_action or "/user/login")
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/json",
            "Referer": login_url,
            "Origin": f"https://{slug}.bibliocommons.com",
        }
        post_resp = safe_request(session, "POST", post_url, headers=headers, data=payload)
        if CAPTCHA_RE.search(post_resp.text or ""):
            raise PermissionError("captcha_required")

        cur2 = safe_request(
            session,
            "GET",
            f"https://gateway.bibliocommons.com/v2/libraries/{slug}/sessions/current",
        )
        if cur2.status_code == 200:
            try:
                cur2_json = cur2.json()
            except ValueError:
                cur2_json = {}
            acc_id = self._extract_account_id(cur2_json)
            if acc_id:
                return session, acc_id

        raise ValueError(f"Login failed for {slug}: verify card number and PIN")

    def fetch_locations(self, slug: str, fallback: list[dict] | None = None) -> list[dict]:
        """Fetch library pickup branches, falling back gracefully on HTTP 500."""
        slug = validate_slug(slug)
        session = self._new_session(slug)
        try:
            resp = safe_request(
                session,
                "GET",
                f"https://gateway.bibliocommons.com/v2/libraries/{slug}/locations",
                params={"limit": 50},
            )
            if resp.status_code != 200:
                return list(fallback or [])
            data = resp.json()
            locs = (data.get("entities") or {}).get("locations") or {}
            out = []
            for loc_id, obj in locs.items():
                if not isinstance(obj, dict) or obj.get("isHidden"):
                    continue
                out.append(
                    {
                        "id": neutralize_markup(obj.get("id") or loc_id, 24),
                        "name": neutralize_markup(obj.get("name") or loc_id, 80),
                    }
                )
            return out[:40] if out else list(fallback or [])
        except Exception:
            return list(fallback or [])

    def discover_library(self, slug: str) -> dict | None:
        """Auto-discover name, branches, and OverDrive key for any BiblioCommons library."""
        slug = validate_slug(slug)
        session = self._new_session(slug)
        try:
            resp = safe_request(
                session,
                "GET",
                f"https://gateway.bibliocommons.com/v2/libraries/{slug}",
            )
        except Exception:
            return None
        if resp.status_code != 200:
            return None
        try:
            data = resp.json()
        except ValueError:
            return None

        libs_map = (data.get("entities") or {}).get("libraries") or {}
        if not isinstance(libs_map, dict) or not libs_map:
            return None
        lib_ent = next(iter(libs_map.values()))
        if not isinstance(lib_ent, dict):
            return None

        long_name = neutralize_markup(lib_ent.get("longName") or lib_ent.get("fullName") or slug, 80)
        short_name = neutralize_markup(lib_ent.get("shortName") or long_name, 28)

        branches: list[dict] = []
        raw_branches = lib_ent.get("branches") or []
        if isinstance(raw_branches, list):
            for b in raw_branches[:60]:
                if not isinstance(b, dict):
                    continue
                bid = neutralize_markup(b.get("code") or b.get("id") or "", 24)
                bname = neutralize_markup(b.get("name") or bid, 80)
                if bid and bname:
                    branches.append({"id": bid, "name": bname})
        if not branches:
            branches = self.fetch_locations(slug, [])

        od_key = _discover_overdrive_key(session, json.dumps(lib_ent), long_name, fallback_slug=slug)

        return {
            "slug": slug,
            "provider": "bibliocommons",
            "name": long_name,
            "shortName": short_name,
            "catalogHost": f"{slug}.bibliocommons.com",
            "overdriveKey": od_key,
            "branches": branches,
        }

    @staticmethod
    def _bib_meta(
        entities: dict,
        metadata_id: str,
        embedded_bib: dict | None = None,
        fallback_title: str = "",
    ) -> tuple[str, str, str]:
        bibs = entities.get("bibs") or {}
        bib = bibs.get(metadata_id) or embedded_bib or {}
        brief = bib.get("briefInfo") if isinstance(bib.get("briefInfo"), dict) else bib
        title_raw = brief.get("title") or fallback_title or "Untitled"
        authors_raw = brief.get("authors") or []
        if isinstance(authors_raw, list) and authors_raw:
            author_raw = ", ".join(str(a) for a in authors_raw[:3])
        else:
            author_raw = brief.get("author") or ""
        title, author = _clean_catalog_title_author(str(title_raw), str(author_raw))
        fmt = neutralize_markup(brief.get("format") or "", 32)
        return title, author, fmt

    def _fetch_borrowing_page(
        self,
        session: HttpSession,
        slug: str,
        endpoint: str,
        entity_key: str,
        params: dict,
    ) -> dict:
        """Fetch one checkouts/holds page, retrying once on Gateway 200+failures."""
        url = f"https://gateway.bibliocommons.com/v2/libraries/{slug}/{endpoint}"
        for attempt in range(2):
            resp = safe_request(session, "GET", url, params=params)
            if resp.status_code != 200:
                raise ValueError(f"Failed to fetch {endpoint} for {slug} (HTTP {resp.status_code})")
            data = resp.json()
            failures = data.get("failures") or []
            raw_entities = (data.get("entities") or {}).get(entity_key) or {}
            if failures and not raw_entities:
                if attempt == 0:
                    time.sleep(0.4)
                    continue
                first_msg = ""
                if isinstance(failures[0], dict):
                    first_msg = neutralize_markup(
                        failures[0].get("message") or failures[0].get("classification") or "", 120
                    )
                raise ValueError(first_msg or f"Temporary {endpoint} error at {slug}")
            return data
        raise ValueError(f"Failed to fetch {endpoint} for {slug}")

    def fetch_checkouts(
        self, session: HttpSession, slug: str, lib_name: str, account_id: str
    ) -> list[dict]:
        """Fetch active checkouts for an authenticated BiblioCommons account."""
        out: list[dict] = []
        seen: set[str] = set()
        page = 1
        total_pages = 1
        while page <= total_pages and len(out) < MAX_ITEMS:
            data = self._fetch_borrowing_page(
                session,
                slug,
                "checkouts",
                "checkouts",
                {"accountId": account_id, "size": 25, "page": page, "sort": "status"},
            )
            entities = data.get("entities") or {}
            raw_checkouts = entities.get("checkouts") or {}
            checkouts_meta = (data.get("borrowing") or {}).get("checkouts") or {}
            total_pages = min(8, int((checkouts_meta.get("pagination") or {}).get("pages") or 1))
            order = checkouts_meta.get("items") or list(raw_checkouts.keys())

            for cid in order:
                if len(out) >= MAX_ITEMS:
                    break
                cid_str = str(cid)
                if cid_str in seen or cid_str not in raw_checkouts:
                    continue
                seen.add(cid_str)
                item = raw_checkouts[cid_str]
                if not isinstance(item, dict):
                    continue
                mid = str(item.get("metadataId") or "")
                title, author, bib_fmt = self._bib_meta(
                    entities, mid, item.get("bib"), str(item.get("bibTitle") or "")
                )
                actions = [str(a).lower() for a in (item.get("actions") or [])]
                mat_type = neutralize_markup(item.get("materialType") or "PHYSICAL", 24).upper()
                fmt = neutralize_markup(item.get("format") or bib_fmt or mat_type, 32)
                reader_url = item.get("thirdPartyReaderUrl") or ""
                catalog_url = f"https://{slug}.bibliocommons.com/v2/checkedout"
                if mid:
                    catalog_url = f"https://{slug}.bibliocommons.com/v2/record/{urllib.parse.quote(mid)}"
                try:
                    safe_reader = validate_https_url(reader_url) if reader_url else ""
                except ValueError:
                    safe_reader = ""

                out.append(
                    {
                        "id": f"{slug}:checkout:{cid_str}",
                        "checkoutId": neutralize_markup(item.get("checkoutId") or cid_str, 80),
                        "metadataId": neutralize_markup(mid, 80),
                        "library": slug,
                        "libraryName": neutralize_markup(lib_name, 80),
                        "title": title,
                        "author": author,
                        "dueDate": parse_iso_date(item.get("dueDate")),
                        "status": neutralize_markup(item.get("status") or "CHECKED_OUT", 40).upper(),
                        "materialType": mat_type,
                        "format": fmt,
                        "timesRenewed": int(item.get("timesRenewed") or 0),
                        "fines": float(item.get("fines") or 0),
                        "canRenew": ("renew" in actions) or bool(item.get("canRenew", False)),
                        "hasReaderUrl": bool(safe_reader),
                        "url": safe_reader or catalog_url,
                    }
                )
            page += 1
        return out

    def fetch_holds(
        self, session: HttpSession, slug: str, lib_name: str, account_id: str
    ) -> list[dict]:
        """Fetch active holds for an authenticated BiblioCommons account."""
        out: list[dict] = []
        seen: set[str] = set()
        page = 1
        total_pages = 1
        while page <= total_pages and len(out) < MAX_ITEMS:
            data = self._fetch_borrowing_page(
                session,
                slug,
                "holds",
                "holds",
                {"accountId": account_id, "size": 25, "page": page},
            )
            entities = data.get("entities") or {}
            raw_holds = entities.get("holds") or {}
            holds_meta = (data.get("borrowing") or {}).get("holds") or {}
            total_pages = min(8, int((holds_meta.get("pagination") or {}).get("pages") or 1))
            order = holds_meta.get("items") or list(raw_holds.keys())

            for hid in order:
                if len(out) >= MAX_ITEMS:
                    break
                hid_str = str(hid)
                if hid_str in seen or hid_str not in raw_holds:
                    continue
                seen.add(hid_str)
                item = raw_holds[hid_str]
                if not isinstance(item, dict):
                    continue
                mid = str(item.get("metadataId") or "")
                title, author, bib_fmt = self._bib_meta(
                    entities, mid, item.get("bib"), str(item.get("bibTitle") or "")
                )
                pickup = item.get("pickupLocation") if isinstance(item.get("pickupLocation"), dict) else {}
                pickup_name = neutralize_markup(pickup.get("name") or pickup.get("code") or "", 80)
                actions = [str(a).lower() for a in (item.get("actions") or [])]
                mat_type = neutralize_markup(item.get("materialType") or "PHYSICAL", 24).upper()
                status_str = neutralize_markup(item.get("status") or "NOT_YET_AVAILABLE", 40).upper()
                catalog_url = f"https://{slug}.bibliocommons.com/v2/holds"
                if mid:
                    catalog_url = f"https://{slug}.bibliocommons.com/v2/record/{urllib.parse.quote(mid)}"

                pos_raw = item.get("holdsPosition")
                holds_pos = int(pos_raw) if isinstance(pos_raw, (int, float)) and pos_raw > 0 else 0
                pickup_deadline = ""
                if status_str == "READY_FOR_PICKUP":
                    pickup_deadline = parse_iso_date(item.get("pickupByDate") or item.get("expiryDate"))

                suspended_obj = item.get("suspended")
                is_suspended = (
                    status_str == "SUSPENDED"
                    or (isinstance(suspended_obj, dict) and suspended_obj.get("status") is True)
                    or (suspended_obj is True)
                )
                suspend_end = parse_iso_date(
                    (suspended_obj.get("endDate") if isinstance(suspended_obj, dict) else None)
                    or item.get("suspendEndDate")
                    or ""
                )

                out.append(
                    {
                        "id": f"{slug}:hold:{hid_str}",
                        "holdId": neutralize_markup(item.get("holdsId") or hid_str, 80),
                        "metadataId": neutralize_markup(mid, 80),
                        "library": slug,
                        "libraryName": neutralize_markup(lib_name, 80),
                        "title": title,
                        "author": author,
                        "status": status_str,
                        "expiryDate": pickup_deadline,
                        "holdPlacedDate": parse_iso_date(item.get("holdPlacedDate")),
                        "holdsPosition": holds_pos,
                        "previousPosition": 0,
                        "pickupBranch": pickup_name,
                        "materialType": mat_type,
                        "format": neutralize_markup(bib_fmt or mat_type, 32),
                        "canCancel": ("cancel" in actions) if actions else True,
                        "canSuspend": (status_str != "READY_FOR_PICKUP") and (("suspend" in actions) or is_suspended),
                        "isSuspended": is_suspended,
                        "suspendEndDate": suspend_end,
                        "url": catalog_url,
                    }
                )
            page += 1
        return out

    def renew_checkouts(
        self, session: HttpSession, slug: str, account_id: str, checkout_ids: list[str]
    ) -> dict:
        """Renew one or more BiblioCommons checkouts via Gateway v2 PATCH."""
        slug = validate_slug(slug)
        if not checkout_ids:
            return {"renewed": 0, "failed": 0, "messages": []}
        resp = safe_request(
            session,
            "PATCH",
            f"https://gateway.bibliocommons.com/v2/libraries/{slug}/checkouts",
            json_body={
                "messagingId": str(uuid.uuid4()),
                "accountId": account_id,
                "checkoutIds": checkout_ids,
                "renew": True,
            },
        )
        if resp.status_code not in (200, 201):
            raise ValueError(f"Renewal failed at {slug} (HTTP {resp.status_code})")
        body = resp.json() if resp.content else {}
        failures = body.get("failures") or []
        success_count = int(body.get("successCount") or max(0, len(checkout_ids) - len(failures)))
        msgs = [
            neutralize_markup(f.get("message") or f.get("reason") or "Unable to renew", 140)
            for f in failures
            if isinstance(f, dict)
        ]
        return {"renewed": success_count, "failed": len(failures), "messages": msgs}

    @staticmethod
    def _parse_json_safe(resp: HttpResponse) -> object:
        try:
            return resp.json() if resp.content else {}
        except ValueError:
            return {}

    @staticmethod
    def _extract_bc_failure(body: object) -> tuple[bool, str]:
        """Return (has_failure, readable_message) from a BiblioCommons Gateway JSON payload."""
        if not isinstance(body, dict):
            return False, ""
        failures = body.get("failures") or []
        if isinstance(failures, list) and failures:
            first = failures[0]
            msg = ""
            if isinstance(first, dict):
                nested = first.get("error") if isinstance(first.get("error"), dict) else {}
                msg = neutralize_markup(
                    first.get("message") or first.get("reason") or nested.get("message") or "",
                    140,
                )
            elif isinstance(first, str):
                msg = neutralize_markup(first, 140)
            return True, msg
        err = body.get("error")
        if isinstance(err, dict):
            msg = neutralize_markup(err.get("message") or err.get("reason") or "", 140)
            return bool(err), msg
        if isinstance(err, str) and err.strip():
            return True, neutralize_markup(err, 140)
        return False, ""

    def place_hold(
        self,
        session: HttpSession,
        slug: str,
        account_id: str,
        metadata_id: str,
        material_type: str = "PHYSICAL",
        branch_id: str = "",
    ) -> dict:
        """Place a hold on a BiblioCommons record."""
        slug = validate_slug(slug)
        mat_type = material_type.upper()
        if mat_type == "PHYSICAL" and not branch_id:
            raise ValueError(f"Select a pickup branch for {slug} in Accounts first")
        mat_params: dict[str, object] = {"errorMessageLocale": "en-US"}
        if branch_id and mat_type == "PHYSICAL":
            mat_params["branchId"] = branch_id
        resp = safe_request(
            session,
            "POST",
            f"https://gateway.bibliocommons.com/v2/libraries/{slug}/holds",
            json_body={
                "metadataId": metadata_id,
                "materialType": mat_type,
                "accountId": account_id,
                "enableSingleClickHolds": False,
                "materialParams": mat_params,
            },
        )
        body = self._parse_json_safe(resp)
        has_fail, fail_msg = self._extract_bc_failure(body)
        if resp.status_code not in (200, 201):
            raise ValueError(fail_msg or f"Hold request failed at {slug} (HTTP {resp.status_code})")
        if has_fail:
            raise ValueError(fail_msg or f"Unable to place hold at {slug}")
        holds = (body.get("entities") or {}).get("holds") or {} if isinstance(body, dict) else {}
        first = next(iter(holds.values()), {}) if isinstance(holds, dict) else {}
        pos = int(first.get("holdsPosition") or 0) if isinstance(first, dict) else 0
        return {"ok": True, "position": pos}

    def cancel_hold(
        self,
        session: HttpSession,
        slug: str,
        account_id: str,
        hold_id: str,
        metadata_id: str,
    ) -> dict:
        """Cancel an active BiblioCommons hold."""
        slug = validate_slug(slug)
        resp = safe_request(
            session,
            "DELETE",
            f"https://gateway.bibliocommons.com/v2/libraries/{slug}/holds",
            json_body={
                "accountId": account_id,
                "holdIds": [hold_id],
                "metadataIds": [metadata_id] if metadata_id else [],
            },
        )
        body = self._parse_json_safe(resp)
        has_fail, fail_msg = self._extract_bc_failure(body)
        if resp.status_code not in (200, 204):
            raise ValueError(fail_msg or f"Cancel hold failed at {slug} (HTTP {resp.status_code})")
        if has_fail:
            raise ValueError(fail_msg or f"Unable to cancel hold at {slug}")
        return {"ok": True}

    def update_hold_suspension(
        self,
        session: HttpSession,
        slug: str,
        account_id: str,
        hold_id: str,
        suspended: bool,
        end_date: str = "",
    ) -> dict:
        """Pause or resume an active BiblioCommons hold via Gateway v2 PATCH."""
        slug = validate_slug(slug)
        if suspended:
            clean_end = parse_iso_date(end_date) if end_date else (today_local() + timedelta(days=14)).isoformat()
            if not clean_end:
                raise ValueError("Resume date must be YYYY-MM-DD")
            susp_payload: dict[str, object] = {"status": True, "endDate": clean_end}
        else:
            clean_end = ""
            susp_payload = {"status": False}
        resp = safe_request(
            session,
            "PATCH",
            f"https://gateway.bibliocommons.com/v2/libraries/{slug}/holds",
            json_body={
                "messagingId": str(uuid.uuid4()),
                "accountId": account_id,
                "holdIds": [hold_id],
                "suspended": susp_payload,
            },
        )
        body = self._parse_json_safe(resp)
        has_fail, fail_msg = self._extract_bc_failure(body)
        if resp.status_code not in (200, 201):
            raise ValueError(fail_msg or f"Hold update failed at {slug} (HTTP {resp.status_code})")
        if has_fail:
            raise ValueError(fail_msg or f"Unable to update hold at {slug}")
        return {"ok": True, "suspended": suspended, "endDate": clean_end}

    def search_catalog(self, lib: dict, query: str, limit: int = 3) -> list[dict]:
        """Search a BiblioCommons catalog publicly and return availability summaries."""
        slug = validate_slug(lib["slug"])
        lib_name = neutralize_markup(lib.get("shortName") or lib.get("name") or slug, 60)
        session = self._new_session(slug)
        resp = safe_request(
            session,
            "GET",
            f"https://gateway.bibliocommons.com/v2/libraries/{slug}/bibs/search",
            params={"query": query, "searchType": "smart", "limit": max(1, min(6, limit))},
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        bibs = (data.get("entities") or {}).get("bibs") or {}
        raw_results = (data.get("catalogSearch") or {}).get("results") or []
        ordered_ids = []
        for entry in raw_results:
            if isinstance(entry, dict) and entry.get("representative"):
                ordered_ids.append(str(entry["representative"]))
            elif isinstance(entry, str):
                ordered_ids.append(entry)
        for bid in bibs.keys():
            if bid not in ordered_ids:
                ordered_ids.append(bid)

        items = []
        for bid in ordered_ids[:limit]:
            bib = bibs.get(bid)
            if not isinstance(bib, dict):
                continue
            brief = bib.get("briefInfo") or {}
            avail = bib.get("availability") or {}
            fmt = neutralize_markup(brief.get("format") or "BK", 24)
            bib_type = neutralize_markup(avail.get("bibType") or ("DIGITAL" if fmt in ("EBOOK", "EAUDIOBOOK") else "PHYSICAL"), 24).upper()
            avail_copies = int(avail.get("availableCopies") or 0)
            total_copies = int(avail.get("totalCopies") or 0)
            held_copies = int(avail.get("heldCopies") or 0)
            status_type = neutralize_markup(avail.get("statusType") or ("AVAILABLE" if avail_copies > 0 else "UNAVAILABLE"), 24).upper()
            authors = brief.get("authors") or []
            author = neutralize_markup(", ".join(str(a) for a in authors[:2]), 100)
            items.append(
                {
                    "source": "bibliocommons",
                    "library": slug,
                    "libraryName": lib_name,
                    "metadataId": neutralize_markup(brief.get("metadataId") or bid, 64),
                    "title": neutralize_markup(brief.get("title") or "Untitled", 140),
                    "author": author,
                    "format": fmt,
                    "materialType": bib_type,
                    "available": avail_copies > 0 or status_type == "AVAILABLE",
                    "availableCopies": avail_copies,
                    "totalCopies": total_copies,
                    "heldCopies": held_copies,
                    "estimatedWaitDays": 0,
                    "callNumber": neutralize_markup(brief.get("callNumber") or "", 48),
                    "url": f"https://{slug}.bibliocommons.com/v2/record/{urllib.parse.quote(str(bid))}",
                }
            )
        return items


class _VegaLoginFormParser(HTMLParser):
    """Parse active form action and hidden/visible inputs from a CAS or IdP HTML login page."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict] = []
        self.meta_refresh_url: str = ""
        self._cur_form: dict | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta" and attr_map.get("http-equiv", "").strip().lower() == "refresh" and not self.meta_refresh_url:
            content = attr_map.get("content", "")
            m = re.search(r"url\s*=\s*['\"]?([^'\"\s;>]+)", content, re.IGNORECASE)
            if m:
                self.meta_refresh_url = unescape(m.group(1)).strip()
        elif tag == "form":
            self._cur_form = {
                "action": unescape(attr_map.get("action", "")).strip(),
                "method": (attr_map.get("method") or "get").strip().lower(),
                "hidden": {},
                "visible": {},
            }
            self.forms.append(self._cur_form)
        elif tag == "input" and self._cur_form is not None:
            itype = (attr_map.get("type") or "text").strip().lower()
            name = attr_map.get("name", "")
            if not name:
                return
            if itype == "hidden":
                self._cur_form["hidden"][name] = attr_map.get("value", "")
            elif itype not in ("submit", "button", "reset", "image"):
                self._cur_form["visible"][name] = itype

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self._cur_form is not None:
            self._cur_form = None

    def _selected_form(self) -> dict | None:
        for form in self.forms:
            if "password" in form["visible"].values():
                return form
        for form in self.forms:
            if any(k in form["visible"] for k in ("pin", "password", "code", "username")):
                return form
        return self.forms[0] if self.forms else None

    @property
    def form_action(self) -> str:
        f = self._selected_form()
        return f["action"] if f else ""

    @property
    def hidden_inputs(self) -> dict[str, str]:
        f = self._selected_form()
        return dict(f["hidden"]) if f else {}

    @property
    def visible_inputs(self) -> dict[str, str]:
        f = self._selected_form()
        return dict(f["visible"]) if f else {}


def _format_vega_agent(label: object) -> str:
    """Format Vega contributor strings cleanly (strip authority date spans & invert simple Last, First)."""
    clean = neutralize_markup(label or "", 100)
    if not clean:
        return ""
    clean = re.sub(r",\s*\d{4}-(?:\d{4})?\s*$", "", clean).strip()
    clean = re.sub(r"\s*\([^)]{3,50}\)\s*$", "", clean).strip()
    if "," in clean:
        parts = [p.strip() for p in clean.split(",", 1)]
        if (
            len(parts) == 2
            and parts[0]
            and parts[1]
            and "," not in parts[1]
            and not re.search(r"\b(inc|llc|corp|press|ltd|co)\b", clean, re.IGNORECASE)
        ):
            return neutralize_markup(f"{parts[1]} {parts[0]}", 100)
    return neutralize_markup(clean, 100)


_VEGA_FORMAT_MAP = {
    "book": "BK",
    "bk": "BK",
    "ebook": "EBOOK",
    "e-book": "EBOOK",
    "eaudiobook": "EAUDIOBOOK",
    "e-audiobook": "EAUDIOBOOK",
    "audiobook": "AUDIOBOOK",
    "book_cd": "BOOK_CD",
    "large print": "LARGE_PRINT",
    "large_print": "LARGE_PRINT",
    "graphic novel": "GRAPHIC_NOVEL",
    "graphic_novel": "GRAPHIC_NOVEL",
}


def _normalize_vega_format(raw_fmt: object, vendor: str = "") -> str:
    """Map Vega format/material type strings into consistent UI format tokens."""
    clean = neutralize_markup(raw_fmt or "", 32)
    key = clean.lower().strip()
    if key in _VEGA_FORMAT_MAP:
        mapped = _VEGA_FORMAT_MAP[key]
        if mapped == "AUDIOBOOK" and vendor in ("overdrive", "hoopla", "axis360", "cloudlibrary", "borrowbox"):
            return "EAUDIOBOOK"
        return mapped
    if "eaudiobook" in key or "e-audiobook" in key:
        return "EAUDIOBOOK"
    if "audiobook" in key:
        return "EAUDIOBOOK" if vendor else "AUDIOBOOK"
    if "ebook" in key or "e-book" in key:
        return "EBOOK"
    if not clean:
        return "DIGITAL" if vendor else "BK"
    return clean


def _build_vega_record_url(catalog_host: str, fg_id: str = "", rec_id: str = "") -> str:
    """Build canonical HTTPS Vega Discover search card URL."""
    host = catalog_host.lower().rstrip(".")
    if fg_id:
        return f"https://{host}/search/card?id={urllib.parse.quote(fg_id)}&entityType=FormatGroup"
    if rec_id:
        return f"https://{host}/search/card?recordId={urllib.parse.quote(rec_id)}"
    return f"https://{host}/"


class VegaClient:
    """Client for Innovative/Clarivate Vega Discover catalogs, OverDrive availability, and Keycloak auth."""

    def __init__(self, session_factory=HttpSession) -> None:
        self.session_factory = session_factory

    @staticmethod
    def _api_headers(
        lib: dict,
        *,
        api_version: str = "1",
        token: str = "",
        anon_id: str = "",
        home_library_code: str = "",
    ) -> dict[str, str]:
        customer_domain = str(lib.get("customerDomain") or "")
        catalog_host = str(lib.get("catalogHost") or customer_domain)
        site_code = str(lib.get("siteCode") or lib.get("slug") or "")
        hdrs: dict[str, str] = {
            "Accept": "application/json, text/plain, */*",
            "Api-Version": str(api_version),
            "iii-customer-domain": customer_domain,
            "iii-host-domain": catalog_host,
        }
        if site_code:
            hdrs["X-III-SITE-CODE"] = site_code
        if home_library_code:
            hdrs["iii-user-home-library-code"] = home_library_code
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        else:
            hdrs["Anonymous-User-Id"] = anon_id or str(uuid.uuid4())
        return hdrs

    @staticmethod
    def _api_error_detail(resp: HttpResponse) -> str:
        """Safely extract sanitized error message from a Vega API JSON error response."""
        try:
            body = resp.json()
        except ValueError:
            return ""
        if not isinstance(body, dict):
            return ""
        return neutralize_markup(body.get("message") or body.get("error") or "", 120)

    @staticmethod
    def _extract_auth_code(url: str, catalog_host: str, expected_state: str) -> str | None:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if host != catalog_host.lower().rstrip("."):
            return None
        params: dict[str, list[str]] = {}
        for part in (parsed.query, parsed.fragment):
            if part:
                for k, v in urllib.parse.parse_qs(part).items():
                    params.setdefault(k, []).extend(v)
        if params.get("error"):
            err_msg = (params.get("error_description") or params.get("error") or ["Login failed"])[0]
            raise ValueError(neutralize_markup(err_msg, 120) or "Login failed")
        codes = params.get("code")
        if not codes:
            return None
        if expected_state:
            states = params.get("state") or []
            if not states or states[0] != expected_state:
                raise ValueError("OAuth state mismatch")
        return codes[0]

    @staticmethod
    def _bounded_step(
        session: HttpSession,
        method: str,
        url: str,
        allowed_hosts: set[str],
        *,
        headers: dict[str, str] | None = None,
        data: dict | None = None,
    ) -> HttpResponse:
        safe_url = validate_https_url(url, additional_hosts=allowed_hosts)
        req_headers = {"User-Agent": USER_AGENT}
        if headers:
            req_headers.update(headers)
        resp = session.request(
            method.upper(),
            safe_url,
            headers=req_headers,
            data=data,
            timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
            allow_redirects=False,
            stream=True,
        )
        return _read_bounded_response(resp, max_seconds=READ_TIMEOUT * 2)

    @staticmethod
    def _extract_login_error(resp: HttpResponse | None, final_url: str, lib_short: str) -> str:
        """Extract sanitized server error/title from a failed IdP/CAS/Keycloak HTML response."""
        host = neutralize_markup((urllib.parse.urlsplit(final_url).hostname or ""), 60).lower()
        if resp is None:
            loc = f"{host}" if host else lib_short
            return f"Login failed for {lib_short} ({loc}): verify card number and PIN"
        status = int(getattr(resp, "status_code", 0) or 0)
        raw = getattr(resp, "text", "") or ""
        cleaned_html = re.sub(r"(?is)<\s*(script|style)[^>]*>.*?<\s*/\s*\1\s*>", " ", raw)
        detail = ""
        for pat in (
            r'(?is)<div[^>]*class=["\'][^"\']*\berrors?\b[^"\']*["\'][^>]*>(.*?)</div>',
            r'(?is)<div[^>]*id=["\'](?:status|msg|error)["\'][^>]*>(.*?)</div>',
            r'(?is)<span[^>]*class=["\'][^"\']*(?:kc-feedback-text|alert-error|instruction)[^"\']*["\'][^>]*>(.*?)</span>',
            r'(?is)<p[^>]*class=["\'][^"\']*\binstruction\b[^"\']*["\'][^>]*>(.*?)</p>',
            r'(?is)<h1[^>]*id=["\']kc-page-title["\'][^>]*>(.*?)</h1>',
            r'(?is)<title[^>]*>(.*?)</title>',
        ):
            m = re.search(pat, cleaned_html)
            if m:
                cand = neutralize_markup(m.group(1), 120)
                if cand and cand.lower() not in ("library log in", "welcome to vega", "sign in", "log in"):
                    detail = cand
                    break
        loc = f"{host} HTTP {status}" if (host and status and status != 200) else (host or f"HTTP {status}")
        if detail:
            return f"{lib_short} login failed ({loc}): {detail}"
        return f"Login failed for {lib_short} ({loc}): verify card number and PIN"

    @staticmethod
    def _admit_redirect_host(target_url: str, allowed_hosts: set[str]) -> str:
        """Validate and admit a new HTTPS host reached via an allowlisted login redirect."""
        next_host = (urllib.parse.urlsplit(target_url).hostname or "").lower().rstrip(".")
        if next_host and not is_allowed_host(next_host) and next_host not in allowed_hosts:
            validate_custom_https_host(next_host)
            allowed_hosts.add(next_host)
        return next_host

    def _follow_login_flow(
        self,
        session: HttpSession,
        method: str,
        start_url: str,
        *,
        catalog_host: str,
        allowed_hosts: set[str],
        expected_state: str,
        headers: dict[str, str] | None = None,
        data: dict | None = None,
        max_hops: int = 10,
    ) -> tuple[HttpResponse | None, str, str | None]:
        """Follow bounded HTTPS, meta-refresh, and hidden relay redirects until receiving OAuth code or a login page."""
        cursor_url = start_url
        cur_method = method.upper()
        cur_data = data
        cur_headers = dict(headers or {})
        cat_host_l = catalog_host.lower().rstrip(".")
        for _hop in range(max_hops):
            code = self._extract_auth_code(cursor_url, catalog_host, expected_state)
            if code:
                return None, cursor_url, code
            resp = self._bounded_step(
                session,
                cur_method,
                cursor_url,
                allowed_hosts,
                headers=cur_headers,
                data=cur_data,
            )
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location", "")
                if not loc:
                    return resp, cursor_url, None
                next_url = urllib.parse.urljoin(cursor_url, loc)
                code = self._extract_auth_code(next_url, catalog_host, expected_state)
                if code:
                    return None, next_url, code
                self._admit_redirect_host(next_url, allowed_hosts)
                prev_url = cursor_url
                cursor_url = next_url
                if resp.status_code in (301, 302, 303):
                    cur_method = "GET"
                    cur_data = None
                    cur_headers["Referer"] = prev_url
                    cur_headers.pop("Origin", None)
                continue

            if resp.status_code == 200:
                html_text = resp.text or ""
                parser = _VegaLoginFormParser()
                parser.feed(html_text)
                if parser.meta_refresh_url:
                    next_url = urllib.parse.urljoin(cursor_url, parser.meta_refresh_url)
                    next_parsed = urllib.parse.urlsplit(next_url)
                    next_host = (next_parsed.hostname or "").lower().rstrip(".")
                    if (
                        next_parsed.scheme.lower() == "https"
                        and (next_host == cat_host_l or is_allowed_host(next_host) or next_host in allowed_hosts)
                    ):
                        code = self._extract_auth_code(next_url, catalog_host, expected_state)
                        if code:
                            return None, next_url, code
                        cur_headers["Referer"] = cursor_url
                        cur_headers.pop("Origin", None)
                        cursor_url = next_url
                        cur_method = "GET"
                        cur_data = None
                        continue

                if len(parser.forms) == 1:
                    relay_form = parser.forms[0]
                    if (
                        relay_form.get("method") == "post"
                        and relay_form.get("action")
                        and relay_form.get("hidden")
                        and not relay_form.get("visible")
                    ):
                        post_url = urllib.parse.urljoin(cursor_url, relay_form["action"])
                        post_parsed = urllib.parse.urlsplit(post_url)
                        post_host = (post_parsed.hostname or "").lower().rstrip(".")
                        if (
                            post_parsed.scheme.lower() == "https"
                            and (post_host == cat_host_l or is_allowed_host(post_host) or post_host in allowed_hosts)
                        ):
                            cur_headers["Referer"] = cursor_url
                            cur_headers["Origin"] = f"https://{(urllib.parse.urlsplit(cursor_url).hostname or cat_host_l).lower()}"
                            cursor_url = post_url
                            cur_method = "POST"
                            cur_data = dict(relay_form["hidden"])
                            continue

            return resp, cursor_url, None
        raise ValueError("Too many HTTP redirects during login")

    def _fetch_locations_map(self, session: HttpSession, lib: dict, token: str = "") -> dict[str, str]:
        """Fetch Vega location code -> display name mapping (non-fatal)."""
        api_host = str(lib.get("apiHost") or "")
        out: dict[str, str] = {
            str(b.get("id")): str(b.get("name"))
            for b in (lib.get("branches") or [])
            if isinstance(b, dict) and b.get("id") and b.get("name")
        }
        if not api_host:
            return out
        try:
            resp = safe_request(
                session,
                "GET",
                f"https://{api_host}/api/search-result/customer/locations",
                headers=self._api_headers(lib, api_version="1", token=token),
                retries=0,
            )
            if resp.status_code != 200:
                return out
            raw = resp.json()
            if isinstance(raw, list):
                for entry in raw:
                    if not isinstance(entry, dict):
                        continue
                    code = neutralize_markup(entry.get("code") or "", 24)
                    name = neutralize_markup(entry.get("name") or "", 80)
                    if code and name:
                        out[code] = name
        except Exception:
            pass
        return out

    def discover_library(self, catalog_host: str) -> dict:
        """Auto-discover Vega Discover API cluster, Keycloak realm, name, and locations."""
        host = validate_custom_https_host(catalog_host)
        session = self.session_factory()
        cfg_resp = safe_request(
            session,
            "GET",
            f"https://{host}/config.js",
            additional_hosts={host},
            headers={"Accept": "application/javascript, text/javascript, */*"},
        )
        if cfg_resp.status_code != 200:
            raise ValueError("Not a supported BiblioCommons or Vega Discover catalog URL")
        cfg_text = cfg_resp.text or ""
        api_match = re.search(r"API_URL\s*=\s*['\"](https://[^'\"]+)['\"]", cfg_text)
        kc_match = re.search(r"KEYCLOAK_URL\s*=\s*['\"](https://[^'\"]+)['\"]", cfg_text)
        if not api_match or not kc_match:
            raise ValueError("Not a supported BiblioCommons or Vega Discover catalog URL")

        api_url = validate_https_url(api_match.group(1))
        api_host = urllib.parse.urlsplit(api_url).hostname or ""

        raw_kc = kc_match.group(1).strip()
        kc_parsed = urllib.parse.urlsplit(raw_kc)
        if kc_parsed.scheme.lower() != "https" or not kc_parsed.hostname or (kc_parsed.port not in (None, 443)):
            raise ValueError("Invalid Vega authentication configuration")
        auth_host = kc_parsed.hostname.lower().rstrip(".")
        validate_https_url(f"https://{auth_host}")
        if not api_host.endswith(".iiivega.com") or not auth_host.endswith(".iiivega.com"):
            raise ValueError("Not a supported BiblioCommons or Vega Discover catalog URL")
        auth_path = (kc_parsed.path or "").rstrip("/")

        site_code = ""
        try:
            lk_resp = safe_request(
                session,
                "GET",
                f"https://{host}/lookup",
                additional_hosts={host},
                headers={"Accept": "text/plain, */*"},
                retries=0,
            )
            if lk_resp.status_code == 200:
                cand = (lk_resp.text or "").strip().lower()
                if SLUG_RE.match(cand):
                    site_code = cand
        except Exception:
            pass
        if not site_code and host.endswith(".iiivega.com"):
            parts = host.split(".")
            if len(parts) >= 4 and SLUG_RE.match(parts[0]):
                site_code = parts[0]
        if not site_code:
            raise ValueError(f"Could not determine Vega site code for {host}")

        customer_domain = f"{site_code}.{api_host}"
        temp_lib = {
            "slug": site_code,
            "catalogHost": host,
            "apiHost": api_host,
            "customerDomain": customer_domain,
            "siteCode": site_code,
        }

        long_name = site_code.upper()
        od_key = ""
        ext_resp = safe_request(
            session,
            "GET",
            f"https://{api_host}/api/search-result/customization/configurations-extended/latest",
            headers=self._api_headers(temp_lib, api_version="1"),
        )
        if ext_resp.status_code == 200:
            try:
                ext_json = ext_resp.json()
                hdr_cfg = ext_json.get("globalHeaderConfiguration") or {}
                info_cfg = (ext_json.get("libraryInfoWidget") or {}).get("defaultLocationInfo") or {}
                raw_name = hdr_cfg.get("title") or info_cfg.get("nameOverride") or site_code.upper()
                long_name = neutralize_markup(raw_name, 80) or site_code.upper()
                od_key = _discover_overdrive_key(session, json.dumps(ext_json), long_name)
            except ValueError:
                pass

        idp_type = ""
        try:
            idp_resp = safe_request(
                session,
                "GET",
                f"https://{api_host}/api/search-result/customer/customers/connection/idptype",
                headers=self._api_headers(temp_lib, api_version="1"),
                retries=0,
            )
            if idp_resp.status_code == 200:
                idp_type = str((idp_resp.json() or {}).get("idpType") or "").strip().lower()
        except Exception:
            pass

        branches: list[dict] = []
        try:
            loc_resp = safe_request(
                session,
                "GET",
                f"https://{api_host}/api/search-result/customer/locations",
                headers=self._api_headers(temp_lib, api_version="1"),
                retries=0,
            )
            if loc_resp.status_code == 200 and isinstance(loc_resp.json(), list):
                all_locs = loc_resp.json()
                top_locs = [x for x in all_locs if isinstance(x, dict) and not x.get("chosen")]
                pool = top_locs if top_locs else [x for x in all_locs if isinstance(x, dict)]
                for entry in pool[:40]:
                    code = neutralize_markup(entry.get("code") or "", 24)
                    name = neutralize_markup(entry.get("name") or code, 80)
                    if code and name:
                        branches.append({"id": code, "name": name})
        except Exception:
            pass

        return {
            "slug": site_code,
            "provider": "vega",
            "name": long_name,
            "shortName": _derive_short_name(long_name, site_code.upper()),
            "catalogHost": host,
            "apiHost": api_host,
            "authHost": auth_host,
            "authPath": auth_path,
            "customerDomain": customer_domain,
            "siteCode": site_code,
            "idpType": idp_type,
            "overdriveKey": od_key,
            "branches": branches,
        }

    def login(self, lib: dict, username: str, pin: str) -> tuple[HttpSession, dict]:
        """Authenticate a patron against Vega Keycloak/CAS and return (session, auth_ctx)."""
        api_host = str(lib.get("apiHost") or "")
        auth_host = str(lib.get("authHost") or "")
        auth_path = str(lib.get("authPath") if lib.get("authPath") is not None else "/auth").rstrip("/")
        catalog_host = str(lib.get("catalogHost") or lib.get("customerDomain") or "")
        site_code = str(lib.get("siteCode") or lib.get("slug") or "")
        lib_short = str(lib.get("shortName") or site_code)
        if not (api_host and auth_host and catalog_host and site_code):
            raise ValueError(f"Incomplete Vega configuration for {lib_short}")

        session = self.session_factory()
        idp_type = str(lib.get("idpType") or "").strip().lower()
        if not idp_type:
            try:
                idp_resp = safe_request(
                    session,
                    "GET",
                    f"https://{api_host}/api/search-result/customer/customers/connection/idptype",
                    headers=self._api_headers(lib, api_version="1"),
                    retries=0,
                )
                if idp_resp.status_code == 200:
                    idp_type = str((idp_resp.json() or {}).get("idpType") or "").strip().lower()
            except Exception:
                pass

        token_url = f"https://{auth_host}{auth_path}/realms/{urllib.parse.quote(site_code)}/protocol/openid-connect/token"
        access_token = ""

        # Path 1: Direct Keycloak Resource Owner Password grant when modal/native login is enabled
        if idp_type in ("", "modal", "keycloak"):
            try:
                tok_resp = safe_request(
                    session,
                    "POST",
                    token_url,
                    headers={"Accept": "application/json"},
                    data={
                        "grant_type": "password",
                        "client_id": "convergence",
                        "username": username,
                        "password": pin,
                    },
                    retries=0,
                )
                if tok_resp.status_code == 200:
                    tok_json = tok_resp.json()
                    if isinstance(tok_json, dict) and tok_json.get("access_token"):
                        access_token = str(tok_json["access_token"])
            except Exception:
                access_token = ""

        # Path 2: OAuth2 Authorization Code + PKCE through Keycloak (supporting brokered CAS/IdP forms)
        if not access_token:
            verifier = secrets.token_urlsafe(48)
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            oauth_state = secrets.token_urlsafe(24)
            redirect_uri = f"https://{catalog_host}/"
            auth_params = {
                "client_id": "convergence",
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid",
                "state": oauth_state,
                "nonce": secrets.token_urlsafe(24),
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
            if idp_type and idp_type not in ("modal", "keycloak"):
                auth_params["kc_idp_hint"] = idp_type
            auth_url = (
                f"https://{auth_host}{auth_path}/realms/{urllib.parse.quote(site_code)}"
                f"/protocol/openid-connect/auth?{urllib.parse.urlencode(auth_params)}"
            )
            allowed_hosts = {catalog_host.lower().rstrip(".")}
            page_resp, page_url, auth_code = self._follow_login_flow(
                session,
                "GET",
                auth_url,
                catalog_host=catalog_host,
                allowed_hosts=allowed_hosts,
                expected_state=oauth_state,
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            if not auth_code:
                html_body = (page_resp.text if page_resp is not None else "") or ""
                if CAPTCHA_RE.search(html_body):
                    raise PermissionError("captcha_required")
                parser = _VegaLoginFormParser()
                parser.feed(html_body)
                visible = parser.visible_inputs
                payload = dict(parser.hidden_inputs)
                if "code" in visible and "pin" in visible:
                    digit_ratio = sum(ch.isdigit() for ch in username) / max(1, len(username))
                    if "username" in visible and ("@" in username or digit_ratio < 0.5):
                        payload["username"] = username
                    elif re.fullmatch(r"[0-9\s-]+", username):
                        payload["code"] = re.sub(r"\s+", "", username)
                    else:
                        payload["code"] = username
                    payload["pin"] = pin
                elif "username" in visible and "pin" in visible:
                    payload["username"] = username
                    payload["pin"] = pin
                elif "username" in visible and "password" in visible:
                    payload["username"] = username
                    payload["password"] = pin
                else:
                    raise ValueError(self._extract_login_error(page_resp, page_url, lib_short))

                post_url = urllib.parse.urljoin(page_url, parser.form_action or page_url)
                self._admit_redirect_host(post_url, allowed_hosts)
                page_origin = f"https://{(urllib.parse.urlsplit(page_url).hostname or catalog_host).lower()}"
                post_resp, final_url, auth_code = self._follow_login_flow(
                    session,
                    "POST",
                    post_url,
                    catalog_host=catalog_host,
                    allowed_hosts=allowed_hosts,
                    expected_state=oauth_state,
                    headers={
                        "Accept": "text/html,application/xhtml+xml,application/json",
                        "Referer": page_url,
                        "Origin": page_origin,
                    },
                    data=payload,
                )
                if not auth_code:
                    final_html = (post_resp.text if post_resp is not None else "") or ""
                    if CAPTCHA_RE.search(final_html):
                        raise PermissionError("captcha_required")
                    raise ValueError(self._extract_login_error(post_resp, final_url, lib_short))

            ex_resp = safe_request(
                session,
                "POST",
                token_url,
                headers={"Accept": "application/json"},
                data={
                    "grant_type": "authorization_code",
                    "client_id": "convergence",
                    "code": auth_code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                },
                retries=0,
            )
            if ex_resp.status_code != 200:
                raise ValueError(f"Token exchange failed for {lib_short} (HTTP {ex_resp.status_code})")
            ex_json = ex_resp.json()
            access_token = str((ex_json or {}).get("access_token") or "")
            if not access_token:
                raise ValueError(f"Missing access token for {lib_short}")

        me_resp = safe_request(
            session,
            "GET",
            f"https://{api_host}/api/search-result/patrons/me",
            params={"listsPrefetch": "10", "showcasesPrefetch": "10"},
            headers=self._api_headers(lib, api_version="2", token=access_token),
        )
        if me_resp.status_code != 200:
            v1_resp = safe_request(
                session,
                "GET",
                f"https://{api_host}/api/search-result/patrons/me",
                headers=self._api_headers(lib, api_version="1", token=access_token),
                retries=0,
            )
            if v1_resp.status_code == 200:
                me_resp = v1_resp
        if me_resp.status_code != 200:
            detail = self._api_error_detail(me_resp)
            raise ValueError(
                f"Failed to load patron profile for {lib_short} (HTTP {me_resp.status_code})"
                + (f": {detail}" if detail else "")
            )
        me_json = me_resp.json() or {}
        patron_id = str(me_json.get("id") or "")
        pref_loc = neutralize_markup(me_json.get("preferredPickupLocationCode") or "", 24)
        home_loc = neutralize_markup(me_json.get("homeLibraryCode") or "", 24)
        locs_map = self._fetch_locations_map(session, lib, token=access_token)
        return session, {
            "token": access_token,
            "patronId": patron_id,
            "preferredPickupLocation": pref_loc,
            "homeLibraryCode": home_loc,
            "locationsMap": locs_map,
        }

    def fetch_pickup_locations(self, session: HttpSession, lib: dict, auth_ctx: dict) -> list[dict]:
        """Fetch valid pickup branches for a logged-in Vega patron."""
        api_host = str(lib.get("apiHost") or "")
        token = str(auth_ctx.get("token") or "")
        home_code = str(auth_ctx.get("homeLibraryCode") or "")
        locs_map = dict(auth_ctx.get("locationsMap") or {})
        try:
            resp = safe_request(
                session,
                "GET",
                f"https://{api_host}/api/search-result/gates/pickup-locations",
                headers=self._api_headers(lib, api_version="1", token=token, home_library_code=home_code),
                retries=0,
            )
            if resp.status_code != 200:
                return list(lib.get("branches") or [])
            codes = resp.json()
            if not isinstance(codes, list):
                return list(lib.get("branches") or [])
            out = []
            for raw_code in codes[:40]:
                code = neutralize_markup(raw_code or "", 24)
                if not code:
                    continue
                name = neutralize_markup(locs_map.get(code) or code, 80)
                out.append({"id": code, "name": name})
            return out or list(lib.get("branches") or [])
        except Exception:
            return list(lib.get("branches") or [])

    def fetch_checkouts(self, session: HttpSession, lib: dict, auth_ctx: dict) -> list[dict]:
        """Fetch active checkouts for an authenticated Vega Discover patron."""
        api_host = str(lib.get("apiHost") or "")
        catalog_host = str(lib.get("catalogHost") or "")
        slug = str(lib.get("slug") or "")
        lib_name = str(lib.get("shortName") or lib.get("name") or slug)
        token = str(auth_ctx.get("token") or "")
        home_code = str(auth_ctx.get("homeLibraryCode") or "")

        resp = safe_request(
            session,
            "GET",
            f"https://{api_host}/api/search-result/patrons/me/checkouts",
            headers=self._api_headers(lib, api_version="1", token=token, home_library_code=home_code),
        )
        if resp.status_code != 200:
            detail = self._api_error_detail(resp)
            raise ValueError(
                f"Failed to fetch checkouts for {lib_name} (HTTP {resp.status_code})"
                + (f": {detail}" if detail else "")
            )
        raw_items = resp.json()
        if not isinstance(raw_items, list):
            return []

        fines_by_record: dict[str, float] = {}
        try:
            fines_resp = safe_request(
                session,
                "GET",
                f"https://{api_host}/api/search-result/gates/patrons/me/fines",
                headers=self._api_headers(lib, api_version="1", token=token, home_library_code=home_code),
                retries=0,
            )
            if fines_resp.status_code == 200:
                fines_json = fines_resp.json() or {}
                for f in fines_json.get("data") or []:
                    if not isinstance(f, dict):
                        continue
                    rec_key = str(f.get("recordId") or f.get("itemId") or "").strip()
                    amt = float(f.get("amount") or f.get("outstandingAmount") or 0)
                    if rec_key and amt > 0:
                        fines_by_record[rec_key] = fines_by_record.get(rec_key, 0.0) + amt
        except Exception:
            pass

        out: list[dict] = []
        for item in raw_items[:MAX_ITEMS]:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("id") or item.get("recordId") or "")
            if not cid:
                continue
            res = item.get("resource") if isinstance(item.get("resource"), dict) else {}
            fg_id = str(res.get("id") or "")
            rec_id = str(item.get("recordId") or res.get("instanceId") or fg_id or "")
            raw_author = item.get("author") or res.get("author") or ""
            if not raw_author and isinstance(res.get("primaryAgent"), dict):
                raw_author = res["primaryAgent"].get("label") or ""
            title, author = _clean_catalog_title_author(
                str(res.get("title") or item.get("title") or "Untitled"),
                _format_vega_agent(raw_author) if raw_author else "",
            )
            vendor = str(item.get("vendor") or "").strip().lower()
            is_econtent = vendor in ("overdrive", "hoopla", "axis360", "cloudlibrary", "borrowbox")
            mat_type = "DIGITAL" if is_econtent else "PHYSICAL"
            raw_fmt = res.get("materialType") or res.get("type") or ""
            fmt = _normalize_vega_format(raw_fmt, vendor if is_econtent else "")
            can_renew = (not is_econtent) and bool(item.get("canRenew", True))
            reader_raw = str(item.get("electronicLocatorUrl") or "")
            safe_reader = ""
            if reader_raw:
                try:
                    safe_reader = validate_https_url(reader_raw, additional_hosts={catalog_host} if catalog_host else None)
                except ValueError:
                    safe_reader = ""
            catalog_url = _build_vega_record_url(catalog_host, fg_id, rec_id) if catalog_host else ""
            fine_amt = float(item.get("fines") or fines_by_record.get(rec_id, 0.0) or 0.0)

            out.append(
                {
                    "id": f"{slug}:checkout:{cid}",
                    "checkoutId": neutralize_markup(cid, 80),
                    "metadataId": neutralize_markup(fg_id or rec_id, 80),
                    "library": slug,
                    "libraryName": neutralize_markup(lib_name, 80),
                    "title": title,
                    "author": author,
                    "dueDate": parse_iso_date(item.get("dueDate")),
                    "status": "CHECKED_OUT",
                    "materialType": mat_type,
                    "format": fmt,
                    "timesRenewed": int(item.get("renewalCount") or 0),
                    "fines": round(max(0.0, fine_amt), 2),
                    "canRenew": can_renew,
                    "hasReaderUrl": bool(safe_reader),
                    "url": safe_reader or catalog_url,
                }
            )
        return out

    def fetch_holds(self, session: HttpSession, lib: dict, auth_ctx: dict) -> list[dict]:
        """Fetch active holds for an authenticated Vega Discover patron."""
        api_host = str(lib.get("apiHost") or "")
        catalog_host = str(lib.get("catalogHost") or "")
        slug = str(lib.get("slug") or "")
        lib_name = str(lib.get("shortName") or lib.get("name") or slug)
        token = str(auth_ctx.get("token") or "")
        home_code = str(auth_ctx.get("homeLibraryCode") or "")
        locs_map = dict(auth_ctx.get("locationsMap") or {})

        resp = safe_request(
            session,
            "GET",
            f"https://{api_host}/api/search-result/patrons/me/holds",
            params={"placedHoldIds": ""},
            headers=self._api_headers(lib, api_version="1", token=token, home_library_code=home_code),
        )
        if resp.status_code != 200:
            detail = self._api_error_detail(resp)
            raise ValueError(
                f"Failed to fetch holds for {lib_name} (HTTP {resp.status_code})"
                + (f": {detail}" if detail else "")
            )
        raw_items = resp.json()
        if not isinstance(raw_items, list):
            return []

        out: list[dict] = []
        for item in raw_items[:MAX_ITEMS]:
            if not isinstance(item, dict):
                continue
            hid = str(item.get("id") or "")
            if not hid:
                continue
            res = item.get("resource") if isinstance(item.get("resource"), dict) else {}
            fg_id = str(res.get("id") or "")
            rec_id = str(item.get("recordId") or res.get("instanceId") or fg_id or "")
            raw_author = item.get("author") or res.get("author") or ""
            if not raw_author and isinstance(res.get("primaryAgent"), dict):
                raw_author = res["primaryAgent"].get("label") or ""
            title, author = _clean_catalog_title_author(
                str(res.get("title") or item.get("title") or "Untitled"),
                _format_vega_agent(raw_author) if raw_author else "",
            )

            vendor = str(item.get("vendor") or "").strip().lower()
            is_econtent = vendor in ("overdrive", "hoopla", "axis360", "cloudlibrary", "borrowbox")
            mat_type = "DIGITAL" if is_econtent else "PHYSICAL"
            fmt = _normalize_vega_format(res.get("materialType") or res.get("type") or "", vendor if is_econtent else "")

            raw_status = str(item.get("status") or "").strip().upper()
            actions = [str(a).lower() for a in (item.get("allowedActions") or [])]
            is_frozen = bool(item.get("frozen")) or ("unfreeze" in actions)
            if raw_status in ("I", "B", "J", "R", "READY_FOR_PICKUP"):
                status_str = "READY_FOR_PICKUP"
            elif raw_status in ("T", "S", "IN_TRANSIT"):
                status_str = "IN_TRANSIT"
            elif is_frozen:
                status_str = "SUSPENDED"
            else:
                status_str = "NOT_YET_AVAILABLE"

            prio = item.get("priority")
            holds_pos = int(prio) if (isinstance(prio, (int, float)) and prio > 0 and status_str != "READY_FOR_PICKUP") else 0
            pickup_deadline = ""
            if status_str == "READY_FOR_PICKUP":
                pickup_deadline = parse_iso_date(item.get("expirationDate") or item.get("pickupByDate"))

            loc_code = str(item.get("locationCode") or item.get("location") or "").strip()
            if loc_code and loc_code in locs_map:
                pickup_name = neutralize_markup(locs_map[loc_code], 80)
            elif is_econtent and not loc_code:
                pickup_name = neutralize_markup(vendor.title(), 40)
            else:
                pickup_name = neutralize_markup(loc_code, 80)

            out.append(
                {
                    "id": f"{slug}:hold:{hid}",
                    "holdId": neutralize_markup(f"overdrive:{hid}" if is_econtent else hid, 80),
                    "metadataId": neutralize_markup(fg_id or rec_id, 80),
                    "library": slug,
                    "libraryName": neutralize_markup(lib_name, 80),
                    "title": title,
                    "author": author,
                    "status": status_str,
                    "expiryDate": pickup_deadline,
                    "holdPlacedDate": "",
                    "holdsPosition": holds_pos,
                    "previousPosition": 0,
                    "pickupBranch": pickup_name,
                    "materialType": mat_type,
                    "format": fmt,
                    "canCancel": ("cancel" in actions) if actions else True,
                    "canSuspend": (status_str != "READY_FOR_PICKUP") and (("freeze" in actions) or is_frozen),
                    "isSuspended": is_frozen,
                    "suspendEndDate": "",
                    "url": _build_vega_record_url(catalog_host, fg_id, rec_id) if catalog_host else "",
                }
            )
        return out

    def renew_checkouts(self, session: HttpSession, lib: dict, auth_ctx: dict, checkout_ids: list[str]) -> dict:
        """Renew one or more Vega Discover checkouts individually via REST."""
        api_host = str(lib.get("apiHost") or "")
        lib_name = str(lib.get("shortName") or lib.get("slug") or "")
        token = str(auth_ctx.get("token") or "")
        home_code = str(auth_ctx.get("homeLibraryCode") or "")
        if not checkout_ids:
            return {"renewed": 0, "failed": 0, "messages": []}
        renewed = 0
        failed = 0
        messages: list[str] = []
        hdrs = self._api_headers(lib, api_version="1", token=token, home_library_code=home_code)
        for cid in checkout_ids:
            resp = safe_request(
                session,
                "POST",
                f"https://{api_host}/api/search-result/patrons/me/checkouts/{urllib.parse.quote(str(cid))}/renew",
                headers=hdrs,
                retries=0,
            )
            if resp.status_code in (200, 201, 204):
                renewed += 1
            else:
                failed += 1
                msg = self._api_error_detail(resp)
                messages.append(msg or f"Unable to renew at {lib_name}")
        return {"renewed": renewed, "failed": failed, "messages": messages}

    def place_hold(
        self,
        session: HttpSession,
        lib: dict,
        auth_ctx: dict,
        metadata_id: str,
        material_type: str = "PHYSICAL",
        branch_id: str = "",
    ) -> dict:
        """Place a physical or OverDrive hold in Vega Discover."""
        api_host = str(lib.get("apiHost") or "")
        lib_name = str(lib.get("shortName") or lib.get("slug") or "")
        token = str(auth_ctx.get("token") or "")
        home_code = str(auth_ctx.get("homeLibraryCode") or "")
        hdrs = self._api_headers(lib, api_version="1", token=token, home_library_code=home_code)

        if metadata_id.startswith("overdrive:"):
            reserve_id = metadata_id.split(":", 1)[1]
            resp = safe_request(
                session,
                "POST",
                f"https://{api_host}/api/search-result/overdrive/holds",
                headers=hdrs,
                json_body={"reserveId": reserve_id},
                retries=0,
            )
            if resp.status_code not in (200, 201, 204):
                detail = self._api_error_detail(resp)
                raise ValueError(detail or f"OverDrive hold failed at {lib_name} (HTTP {resp.status_code})")
            return {"ok": True, "position": 0}
        if metadata_id.startswith("hoopla:"):
            raise ValueError("Hoopla titles are borrowed directly in the browser")

        pickup_loc = branch_id or auth_ctx.get("preferredPickupLocation") or lib.get("defaultBranch") or ""
        if not pickup_loc:
            branches = self.fetch_pickup_locations(session, lib, auth_ctx)
            if branches:
                pickup_loc = str(branches[0]["id"])
        if not pickup_loc:
            raise ValueError(f"Choose a pickup branch for {lib_name} in Accounts first")
        patron_id = str(auth_ctx.get("patronId") or "")
        if not patron_id:
            raise ValueError(f"Missing patron ID for {lib_name}")

        resp = safe_request(
            session,
            "POST",
            f"https://{api_host}/api/search-result/gates/holds",
            headers=hdrs,
            json_body={
                "patronId": patron_id,
                "recordNumber": str(metadata_id),
                "pickupLocation": str(pickup_loc),
                "recordType": "b",
                "publicApi": False,
                "borrowByMail": False,
            },
            retries=0,
        )
        if resp.status_code not in (200, 201, 204):
            detail = self._api_error_detail(resp)
            raise ValueError(detail or f"Hold request failed at {lib_name} (HTTP {resp.status_code})")
        return {"ok": True, "position": 0}

    def cancel_hold(
        self,
        session: HttpSession,
        lib: dict,
        auth_ctx: dict,
        hold_id: str,
        metadata_id: str = "",
    ) -> dict:
        """Cancel an active physical or OverDrive hold in Vega Discover."""
        api_host = str(lib.get("apiHost") or "")
        lib_name = str(lib.get("shortName") or lib.get("slug") or "")
        token = str(auth_ctx.get("token") or "")
        home_code = str(auth_ctx.get("homeLibraryCode") or "")
        hdrs = self._api_headers(lib, api_version="1", token=token, home_library_code=home_code)

        if hold_id.startswith("overdrive:") or metadata_id.startswith("overdrive:"):
            raw_id = hold_id.split(":", 1)[1] if hold_id.startswith("overdrive:") else metadata_id.split(":", 1)[1]
            url = f"https://{api_host}/api/search-result/overdrive/holds/{urllib.parse.quote(raw_id)}"
        else:
            url = f"https://{api_host}/api/search-result/gates/holds/{urllib.parse.quote(str(hold_id))}"
        resp = safe_request(session, "DELETE", url, headers=hdrs, retries=0)
        if resp.status_code not in (200, 204):
            detail = self._api_error_detail(resp)
            raise ValueError(detail or f"Cancel hold failed at {lib_name} (HTTP {resp.status_code})")
        return {"ok": True}

    def update_hold_suspension(
        self,
        session: HttpSession,
        lib: dict,
        auth_ctx: dict,
        hold_id: str,
        suspended: bool,
        end_date: str = "",
    ) -> dict:
        """Freeze or unfreeze an active hold in Vega Discover."""
        api_host = str(lib.get("apiHost") or "")
        lib_name = str(lib.get("shortName") or lib.get("slug") or "")
        token = str(auth_ctx.get("token") or "")
        home_code = str(auth_ctx.get("homeLibraryCode") or "")
        clean_id = hold_id.split(":", 1)[1] if hold_id.startswith("overdrive:") else hold_id
        op = "freeze" if suspended else "unfreeze"
        resp = safe_request(
            session,
            "PUT",
            f"https://{api_host}/api/search-result/gates/holds/{urllib.parse.quote(str(clean_id))}/{op}",
            headers=self._api_headers(lib, api_version="1", token=token, home_library_code=home_code),
            retries=0,
        )
        if resp.status_code not in (200, 201, 204):
            detail = self._api_error_detail(resp)
            raise ValueError(detail or f"Hold update failed at {lib_name} (HTTP {resp.status_code})")
        return {"ok": True, "suspended": suspended, "endDate": ""}

    def search_catalog(self, lib: dict, query: str, limit: int = 3) -> list[dict]:
        """Search a Vega Discover catalog publicly and batch-resolve physical and OverDrive counts."""
        api_host = str(lib.get("apiHost") or "")
        catalog_host = str(lib.get("catalogHost") or "")
        slug = str(lib.get("slug") or "")
        lib_name = neutralize_markup(lib.get("shortName") or lib.get("name") or slug, 60)
        if not api_host:
            return []

        session = self.session_factory()
        anon_id = str(uuid.uuid4())
        resp = safe_request(
            session,
            "POST",
            f"https://{api_host}/api/search-result/search/format-groups",
            headers=self._api_headers(lib, api_version="2", anon_id=anon_id),
            json_body={
                "searchText": query,
                "sorting": "relevance",
                "sortOrder": "asc",
                "pageNum": 0,
                "pageSize": max(3, min(6, limit + 1)),
                "searchType": "everything",
            },
        )
        if resp.status_code != 200:
            return []
        groups = (resp.json() or {}).get("data") or []
        if not isinstance(groups, list):
            return []

        # Collect physical bib IDs and OverDrive reserve IDs for a single batch lookup each
        bib_ids: list[str] = []
        od_ids: list[str] = []
        for fg in groups:
            if not isinstance(fg, dict):
                continue
            for tab in fg.get("materialTabs") or []:
                if not isinstance(tab, dict):
                    continue
                if tab.get("type") != "electronic":
                    for rid in (tab.get("recordIds") or [])[:4]:
                        s = str(rid).strip()
                        if s and s not in bib_ids and len(bib_ids) < 24:
                            bib_ids.append(s)
                    for ed in (tab.get("editions") or [])[:2]:
                        if isinstance(ed, dict):
                            s = str(ed.get("recordId") or "").strip()
                            if s and s not in bib_ids and len(bib_ids) < 24:
                                bib_ids.append(s)
                else:
                    avail_obj = tab.get("availability") or {}
                    od_v = (avail_obj.get("vendors") or {}).get("overdrive") or {}
                    for rid in od_v.get("reserveId") or []:
                        s = str(rid).strip()
                        if s and s not in od_ids and len(od_ids) < 24:
                            od_ids.append(s)

        bib_counts: dict[str, tuple[int, int]] = {}
        if bib_ids:
            try:
                rc_resp = safe_request(
                    session,
                    "GET",
                    f"https://{api_host}/api/search-result/gates/resource-count",
                    params={"bibIds": ",".join(bib_ids)},
                    headers=self._api_headers(lib, api_version="1", anon_id=anon_id),
                    retries=0,
                )
                if rc_resp.status_code == 200:
                    for ent in (rc_resp.json() or {}).get("entries") or []:
                        if isinstance(ent, dict) and ent.get("bibId"):
                            bib_counts[str(ent["bibId"])] = (
                                int(ent.get("copies") or 0),
                                int(ent.get("holds") or 0),
                            )
            except Exception:
                pass

        od_avail: dict[str, dict] = {}
        if od_ids:
            try:
                od_resp = safe_request(
                    session,
                    "POST",
                    f"https://{api_host}/api/search-result/overdrive/products/availability",
                    headers=self._api_headers(lib, api_version="1", anon_id=anon_id),
                    json_body=od_ids,
                    retries=0,
                )
                if od_resp.status_code == 200 and isinstance(od_resp.json(), list):
                    for ent in od_resp.json():
                        if isinstance(ent, dict) and ent.get("reserveId"):
                            od_avail[str(ent["reserveId"])] = ent
            except Exception:
                pass

        max_items = max(limit * 2, 6)
        items: list[dict] = []
        for fg in groups:
            if not isinstance(fg, dict):
                continue
            fg_id = str(fg.get("id") or "")
            raw_author = (fg.get("primaryAgent") or {}).get("label") or ""
            title, author = _clean_catalog_title_author(
                str(fg.get("title") or "Untitled"),
                _format_vega_agent(raw_author) if raw_author else "",
            )
            title = neutralize_markup(title, 140)
            card_url = _build_vega_record_url(catalog_host, fg_id) if catalog_host else ""

            for tab in fg.get("materialTabs") or []:
                if not isinstance(tab, dict):
                    continue
                is_elec = tab.get("type") == "electronic"
                avail_obj = tab.get("availability") or {}
                status_obj = avail_obj.get("status") or {}
                editions = [e for e in (tab.get("editions") or []) if isinstance(e, dict)]

                if not is_elec:
                    fmt = _normalize_vega_format(tab.get("name") or "Book")
                    tab_rids = [str(r).strip() for r in (tab.get("recordIds") or []) if str(r).strip()]
                    if not tab_rids and editions:
                        tab_rids = [str(editions[0].get("recordId") or "").strip()]
                    total_copies = sum(bib_counts.get(r, (0, 0))[0] for r in tab_rids[:4])
                    held_copies = sum(bib_counts.get(r, (0, 0))[1] for r in tab_rids[:4])
                    avail_eds = [
                        e for e in editions
                        if str(e.get("availabilityStatus") or "").lower() == "available"
                    ]
                    is_avail = str(status_obj.get("general") or "").lower() == "available" or bool(avail_eds)
                    avail_copies = len(avail_eds) if avail_eds else (1 if is_avail else 0)
                    if total_copies > 0 and avail_copies > total_copies:
                        avail_copies = total_copies
                    primary_ed = avail_eds[0] if avail_eds else (editions[0] if editions else {})
                    rec_id = str(primary_ed.get("recordId") or (tab_rids[0] if tab_rids else ""))
                    call_num = neutralize_markup(tab.get("callNumber") or primary_ed.get("callNumber") or "", 48)
                    items.append(
                        {
                            "source": "vega",
                            "library": slug,
                            "libraryName": lib_name,
                            "metadataId": neutralize_markup(rec_id or fg_id, 64),
                            "title": title,
                            "author": author,
                            "format": fmt,
                            "materialType": "PHYSICAL",
                            "available": is_avail,
                            "availableCopies": avail_copies,
                            "totalCopies": total_copies,
                            "heldCopies": held_copies,
                            "estimatedWaitDays": 0,
                            "callNumber": call_num,
                            "url": card_url,
                        }
                    )
                else:
                    vendors = avail_obj.get("vendors") or {}
                    od_rids = (vendors.get("overdrive") or {}).get("reserveId") or []
                    hoopla_rids = (vendors.get("hoopla") or {}).get("reserveId") or []
                    if od_rids:
                        rid = str(od_rids[0]).strip()
                        fmt = _normalize_vega_format(tab.get("name") or "eBook", vendor="overdrive")
                        info = od_avail.get(rid) or {}
                        avail_c = int(info.get("copiesAvailable") or 0)
                        owned_c = int(info.get("copiesOwned") or 0)
                        holds_c = int(info.get("numberOfHolds") or 0)
                        is_avail = bool(info.get("available", avail_c > 0))
                        items.append(
                            {
                                "source": "vega",
                                "library": slug,
                                "libraryName": lib_name,
                                "metadataId": neutralize_markup(f"overdrive:{rid}", 64),
                                "title": title,
                                "author": author,
                                "format": fmt,
                                "materialType": "DIGITAL",
                                "available": is_avail,
                                "availableCopies": avail_c,
                                "totalCopies": owned_c,
                                "heldCopies": holds_c,
                                "estimatedWaitDays": 0,
                                "callNumber": "",
                                "url": card_url,
                            }
                        )
                    elif hoopla_rids:
                        hid = str(hoopla_rids[0]).strip()
                        fmt = _normalize_vega_format(tab.get("name") or "eBook", vendor="hoopla")
                        is_avail = (
                            str(status_obj.get("electronicLocator") or "").lower() == "available"
                            or str(status_obj.get("general") or "").lower() == "available"
                        )
                        items.append(
                            {
                                "source": "vega",
                                "library": slug,
                                "libraryName": lib_name,
                                "metadataId": neutralize_markup(f"hoopla:{hid}", 64),
                                "title": title,
                                "author": author,
                                "format": fmt,
                                "materialType": "DIGITAL",
                                "available": is_avail,
                                "availableCopies": 0,
                                "totalCopies": 0,
                                "heldCopies": 0,
                                "estimatedWaitDays": 0,
                                "callNumber": "",
                                "url": card_url,
                            }
                        )
                if len(items) >= max_items:
                    return items
        return items


class OverDriveClient:
    """Client for OverDrive/Libby public Thunder catalog availability."""

    def __init__(self, session_factory=HttpSession) -> None:
        self.session_factory = session_factory

    def search_media(self, lib: dict, query: str, limit: int = 2) -> list[dict]:
        """Search a library's public Libby/OverDrive catalog for ebooks and audiobooks."""
        od_key = str(lib.get("overdriveKey") or "").strip().lower()
        if not od_key or not SLUG_RE.match(od_key):
            return []
        lib_slug = str(lib.get("slug") or od_key)
        lib_label = neutralize_markup(lib.get("shortName") or lib.get("name") or od_key, 60)
        session = self.session_factory()
        resp = safe_request(
            session,
            "GET",
            f"https://thunder.api.overdrive.com/v2/libraries/{od_key}/media",
            params={"query": query, "perPage": max(1, min(4, limit))},
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        out = []
        for item in (data.get("items") or [])[:limit]:
            if not isinstance(item, dict):
                continue
            item_id = neutralize_markup(item.get("id") or "", 32)
            kind_id = neutralize_markup(((item.get("type") or {}).get("id") or "ebook"), 24).upper()
            avail_copies = int(item.get("availableCopies") or 0)
            owned_copies = int(item.get("ownedCopies") or 0)
            holds_count = int(item.get("holdsCount") or 0)
            wait_days = int(item.get("estimatedWaitDays") or 0)
            is_avail = bool(item.get("isAvailable", avail_copies > 0))
            out.append(
                {
                    "source": "libby",
                    "library": lib_slug,
                    "libraryName": f"{lib_label} (Libby)",
                    "overdriveKey": od_key,
                    "metadataId": item_id,
                    "title": neutralize_markup(item.get("title") or "Untitled", 140),
                    "author": neutralize_markup(item.get("firstCreatorName") or "", 100),
                    "format": kind_id,
                    "materialType": "DIGITAL",
                    "available": is_avail,
                    "availableCopies": avail_copies,
                    "totalCopies": owned_copies,
                    "heldCopies": holds_count,
                    "estimatedWaitDays": wait_days,
                    "callNumber": "",
                    "url": f"https://libbyapp.com/library/{urllib.parse.quote(od_key)}/generated-0/page-1/{urllib.parse.quote(item_id)}",
                }
            )
        return out


class _GoodreadsProfileParser(HTMLParser):
    """Parse featured shelf and Currently Reading books from a public Goodreads profile."""

    def __init__(self) -> None:
        super().__init__()
        self.div_stack: list[str] = []
        self.books: list[dict] = []
        self.to_read_count: int = 0
        self.featured_shelf_name: str = "favorite"
        self._pending_href: str = ""
        self._in_title_a = False
        self._in_author_a = False
        self._in_toread_count_a = False
        self._current_buf: list[str] = []
        self._last_cr_book: dict | None = None

    def _inside(self, marker: str) -> bool:
        return marker in self.div_stack

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "div":
            ident = attr_map.get("id") or attr_map.get("class") or ""
            self.div_stack.append(ident)
        elif tag == "a":
            href = attr_map.get("href", "")
            cls = attr_map.get("class", "")
            if self._inside("featured_shelf"):
                if "/review/list/" in href and "shelf=" in href:
                    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
                    raw_shelf = neutralize_markup((qs.get("shelf") or [""])[0], 40).lower()
                    if raw_shelf in ("favorites", "favorite"):
                        self.featured_shelf_name = "favorite"
                    elif raw_shelf:
                        self.featured_shelf_name = raw_shelf
                elif href.startswith("/book/show/"):
                    self._pending_href = href
            elif self._inside("currentlyReadingReviews"):
                if "bookTitle" in cls and href.startswith("/book/show/"):
                    self._in_title_a = True
                    self._pending_href = href
                    self._current_buf = []
                elif "authorName" in cls and self._last_cr_book is not None:
                    self._in_author_a = True
                    self._current_buf = []
            elif "shelf=to-read" in href and "/review/list/" in href:
                self._in_toread_count_a = True
                self._current_buf = []
        elif tag == "img" and self._inside("featured_shelf") and self._pending_href:
            label = attr_map.get("alt") or attr_map.get("title") or ""
            if label and label.lower() != "loading...":
                title, author = self._split_title_by_author(label)
                self._append_book(title, author, self.featured_shelf_name, self._pending_href)
            self._pending_href = ""

    def handle_data(self, data: str) -> None:
        if self._in_title_a or self._in_author_a or self._in_toread_count_a:
            self._current_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "div" and self.div_stack:
            self.div_stack.pop()
        elif tag == "a":
            if self._in_title_a:
                title = "".join(self._current_buf).strip()
                self._in_title_a = False
                self._current_buf = []
                if title:
                    self._last_cr_book = self._append_book(
                        title, "", "currently-reading", self._pending_href
                    )
                self._pending_href = ""
            elif self._in_author_a:
                author = "".join(self._current_buf).strip()
                self._in_author_a = False
                self._current_buf = []
                if self._last_cr_book is not None and author:
                    clean_author = neutralize_markup(author, 100)
                    self._last_cr_book["author"] = clean_author
                    self._last_cr_book["searchQuery"] = _build_search_query(
                        self._last_cr_book["title"], clean_author
                    )
                self._last_cr_book = None
            elif self._in_toread_count_a:
                txt = re.sub(r"\s+", " ", "".join(self._current_buf)).strip()
                self._in_toread_count_a = False
                self._current_buf = []
                m = re.search(r"to-read[^()]{0,30}\((\d+)\)", txt, re.IGNORECASE)
                if m:
                    self.to_read_count = int(m.group(1))
            else:
                self._pending_href = ""

    @staticmethod
    def _split_title_by_author(label: str) -> tuple[str, str]:
        if " by " in label:
            t, a = label.rsplit(" by ", 1)
            return t.strip(), a.strip()
        return label.strip(), ""

    def _append_book(self, title: str, author: str, shelf: str, href: str) -> dict:
        clean_title = neutralize_markup(title, 180)
        clean_author = neutralize_markup(author, 100)
        path = href.split("?", 1)[0]
        if not path.startswith("/"):
            path = "/" + path
        entry = {
            "id": f"gr:{path}",
            "title": clean_title,
            "author": clean_author,
            "shelf": neutralize_markup(shelf, 40),
            "rating": 5 if shelf == "favorite" else 0,
            "url": f"https://www.goodreads.com{path}",
            "searchQuery": _build_search_query(clean_title, clean_author),
        }
        self.books.append(entry)
        return entry


def _build_search_query(title: str, author: str) -> str:
    """Create a clean catalog search query from title and optional author."""
    # Trim decorative edition/series parentheticals, bracketed edition tags, and long subtitles
    short = re.sub(r"\[[^\]]{3,}\]", "", title)
    short = re.sub(r"\([^)]*(?:#\d+|经典|版)[^)]*\)", "", short)
    short = re.sub(r"\([^)]{18,}\)", "", short)
    short = re.sub(r"（[^）]{10,}）", "", short)
    short = short.split(":", 1)[0].strip() if len(short) > 45 and ":" in short else short.strip()
    short = neutralize_markup(short or title, 90)
    if author and len(short) < 50:
        first_author = author.split(",", 1)[0].strip()
        if first_author:
            return neutralize_markup(f"{short} {first_author}", 110)
    return short


class GoodreadsWafError(ValueError):
    """Raised when Goodreads returns an anti-bot WAF challenge (e.g., HTTP 202)."""


def _is_goodreads_waf_response(resp: HttpResponse) -> bool:
    if resp.status_code == 202:
        return True
    headers = getattr(resp, "headers", None) or {}
    for k, v in headers.items():
        if str(k).lower() == "x-amzn-waf-action" and str(v).strip():
            return True
    return False


class GoodreadsClient:
    """Fetch reading lists from Goodreads public profiles, RSS feeds, or CSV exports."""

    def __init__(self, session_factory=HttpSession) -> None:
        self.session_factory = session_factory

    def fetch_public_profile_with_meta(self, user_slug: str) -> tuple[list[dict], int]:
        """Parse Favorites, Currently Reading books, and to-read count from a public Goodreads profile."""
        slug = validate_goodreads_user(user_slug)
        session = self.session_factory()
        resp = safe_request(
            session,
            "GET",
            f"https://www.goodreads.com/user/show/{slug}",
            extra_hosts={"www.goodreads.com"},
            headers={"Accept": "text/html,application/xhtml+xml"},
        )
        if _is_goodreads_waf_response(resp):
            raise GoodreadsWafError(
                "Goodreads profile blocked by anti-bot challenge (HTTP 202); import your Goodreads CSV instead"
            )
        if resp.status_code != 200:
            raise ValueError(f"Goodreads profile returned HTTP {resp.status_code}")
        parser = _GoodreadsProfileParser()
        parser.feed(resp.text or "")
        return _dedupe_goodreads(parser.books), parser.to_read_count

    def fetch_public_profile(self, user_slug: str) -> list[dict]:
        """Parse Favorites and Currently Reading books from a public Goodreads profile."""
        books, _ = self.fetch_public_profile_with_meta(user_slug)
        return books

    def fetch_rss(self, rss_url: str) -> list[dict]:
        """Fetch and parse a user-supplied Goodreads shelf RSS feed."""
        safe_url = validate_https_url(rss_url, extra_hosts={"www.goodreads.com"})
        if not urllib.parse.urlsplit(safe_url).path.startswith("/review/list_rss/"):
            raise ValueError("RSS URL must be a Goodreads /review/list_rss/ feed")
        session = self.session_factory()
        resp = safe_request(
            session,
            "GET",
            safe_url,
            extra_hosts={"www.goodreads.com"},
            headers={"Accept": "application/rss+xml, application/xml, text/xml"},
        )
        if _is_goodreads_waf_response(resp):
            raise GoodreadsWafError(
                "Goodreads RSS blocked by anti-bot challenge (HTTP 202); import your Goodreads CSV instead"
            )
        if resp.status_code == 404:
            raise ValueError("Goodreads retired RSS feeds (HTTP 404); import your Goodreads CSV instead")
        if resp.status_code != 200:
            raise ValueError(f"Goodreads RSS returned HTTP {resp.status_code}")
        root = ET.fromstring(resp.content)
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(safe_url).query)
        url_shelf = neutralize_markup((qs.get("shelf") or [""])[0], 40).lower()
        books = []
        for item in root.findall("./channel/item")[:MAX_ITEMS]:
            title = neutralize_markup(item.findtext("title") or "", 180)
            author = neutralize_markup(item.findtext("author_name") or "", 100)
            raw_shelves = neutralize_markup(item.findtext("user_shelves") or "", 60).lower()
            shelf_tokens = [s.strip() for s in raw_shelves.split(",") if s.strip()]
            if "to-read" in shelf_tokens or url_shelf == "to-read":
                norm_shelf = "to-read"
            elif "currently-reading" in shelf_tokens or url_shelf == "currently-reading":
                norm_shelf = "currently-reading"
            elif "read" in shelf_tokens or url_shelf == "read":
                norm_shelf = "read"
            else:
                norm_shelf = url_shelf or (shelf_tokens[0] if shelf_tokens else "to-read")
            link = item.findtext("link") or ""
            try:
                safe_link = validate_https_url(link, extra_hosts={"www.goodreads.com"}) if link else ""
            except ValueError:
                safe_link = ""
            rating_raw = item.findtext("user_rating") or "0"
            rating = int(rating_raw) if rating_raw.isdigit() else 0
            if title:
                books.append(
                    {
                        "id": f"gr-rss:{len(books)}:{title[:40]}",
                        "title": title,
                        "author": author,
                        "shelf": norm_shelf,
                        "rating": rating,
                        "url": safe_link,
                        "searchQuery": _build_search_query(title, author),
                    }
                )
        return _dedupe_goodreads(books)

    @staticmethod
    def import_csv(csv_path: str) -> list[dict]:
        """Parse a Goodreads library CSV export safely with bounded size and rows."""
        path = Path(os.path.expanduser(str(csv_path or "").strip())).resolve()
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        except OSError as exc:
            raise ValueError(f"CSV file not found: {path}") from exc

        books = []
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"CSV path is not a regular file: {path}")
            if st.st_size > MAX_CSV_BYTES:
                raise ValueError("CSV file exceeds 10 MiB limit")
            with os.fdopen(fd, "r", encoding="utf-8-sig", newline="") as fh:
                fd = -1
                reader = csv.DictReader(fh)
                for row in reader:
                    if len(books) >= MAX_ITEMS:
                        break
                    title = neutralize_markup(row.get("Title") or "", 180)
                    if not title:
                        continue
                    author = neutralize_markup(row.get("Author") or "", 100)
                    excl = neutralize_markup(row.get("Exclusive Shelf") or "", 40).lower()
                    shelves = neutralize_markup(row.get("Bookshelves") or excl or "to-read", 80).lower()
                    try:
                        rating = int(str(row.get("My Rating") or "0").strip() or 0)
                    except ValueError:
                        rating = 0
                    is_fav = "favorite" in shelves or rating >= 5
                    is_active = excl in ("to-read", "currently-reading")
                    if not (is_active or is_fav):
                        continue
                    book_id = neutralize_markup(row.get("Book Id") or str(len(books)), 32)
                    shelf_label = "favorite" if (is_fav and excl == "read") else (excl or "to-read")
                    books.append(
                        {
                            "id": f"gr-csv:{book_id}",
                            "title": title,
                            "author": author,
                            "shelf": shelf_label,
                            "rating": rating,
                            "url": f"https://www.goodreads.com/book/show/{urllib.parse.quote(book_id)}"
                            if book_id.isdigit()
                            else "",
                            "searchQuery": _build_search_query(title, author),
                        }
                    )
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        return _dedupe_goodreads(books)


def _dedupe_goodreads(books: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for book in books:
        key = (book.get("title", "").lower(), book.get("author", "").lower())
        if not key[0] or key in seen:
            continue
        seen.add(key)
        out.append(book)
        if len(out) >= MAX_ITEMS:
            break

    shelf_prio = {"to-read": 0, "currently-reading": 1, "favorite": 3, "read": 3}
    out.sort(key=lambda b: shelf_prio.get(str(b.get("shelf") or "").lower(), 2))
    return out


def compute_summary(
    state: dict,
    ref_date: date | None = None,
    *,
    connected_map: dict[str, bool] | None = None,
) -> dict:
    """Compute urgency counts and status badges for loans, holds, and manual items."""
    ref = ref_date or today_local()
    prefs = state.get("prefs") or {}
    return_warn = max(1, min(14, int(prefs.get("returnWarnDays") or 3)))
    pickup_warn = max(1, min(14, int(prefs.get("pickupWarnDays") or 2)))

    loans = list(state.get("loans") or [])
    holds = list(state.get("holds") or [])
    manual = list(state.get("manualItems") or [])

    ready_count = 0
    due_soon_count = 0
    overdue_count = 0
    critical_count = 0

    for item in loans:
        d = days_until(item.get("dueDate", ""), ref)
        if d is None:
            continue
        if d < 0:
            overdue_count += 1
            critical_count += 1
        elif d <= return_warn:
            due_soon_count += 1
            if d <= 1:
                critical_count += 1

    for hold in holds:
        status = str(hold.get("status") or "").upper()
        if status == "READY_FOR_PICKUP":
            ready_count += 1
            d = days_until(hold.get("expiryDate", ""), ref)
            if d is not None and d <= 1:
                critical_count += 1

    for m in manual:
        kind = str(m.get("kind") or "loan").lower()
        d = days_until(m.get("dueDate", ""), ref)
        if kind == "pickup":
            ready_count += 1
            if d is not None and d <= 1:
                critical_count += 1
        elif kind == "loan" and d is not None:
            if d < 0:
                overdue_count += 1
                critical_count += 1
            elif d <= return_warn:
                due_soon_count += 1
                if d <= 1:
                    critical_count += 1

    urgent_count = ready_count + due_soon_count + overdue_count
    urgency_level = "critical" if critical_count > 0 else ("attention" if urgent_count > 0 else "normal")
    connected_libs = [
        lib["slug"]
        for lib in (state.get("libraries") or [])
        if lib.get("enabled", True)
        and (
            connected_map.get(lib["slug"], False)
            if connected_map is not None
            else _is_library_connected(lib)
        )
    ]
    return {
        "readyCount": ready_count,
        "dueSoonCount": due_soon_count,
        "overdueCount": overdue_count,
        "urgentCount": urgent_count,
        "urgencyLevel": urgency_level,
        "returnWarnDays": return_warn,
        "pickupWarnDays": pickup_warn,
        "connectedCount": len(connected_libs),
        "connectedLibraries": connected_libs,
    }


def _send_notification(summary: str, body: str, urgency: str = "normal") -> bool:
    """Dispatch desktop notification through Omarchy's safe D-Bus helper."""
    clean_summary = neutralize_markup(summary, 120)
    clean_body = neutralize_markup(body, 220)
    if not clean_summary:
        return False
    cmd = [
        "omarchy-notification-send",
        "--app-name",
        "Library Shelf",
        "--glyph",
        "\U000f00ba",
        "--urgency",
        urgency if urgency in ("low", "normal", "critical") else "normal",
        clean_summary,
        clean_body,
        "--action",
        "Open Library",
        "omarchy-shell",
        "wwang.library-shelf",
        "open",
    ]
    try:
        res = subprocess.run(cmd, shell=False, check=False, capture_output=True, text=True, timeout=5)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _norm_book_title(title: str) -> str:
    """Normalize book title for duplicate / on-shelf matching across sources."""
    base = re.split(r"[:(（]", neutralize_markup(title, 180), maxsplit=1)[0].lower()
    base = base.replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9\u3400-\u9fff\uf900-\ufaff]+", " ", base).strip()


def _apply_hold_position_deltas(prev_holds: list[dict], new_holds: list[dict]) -> None:
    """Populate `previousPosition` on holds so UI can show queue movement."""
    prev_by_id = {h.get("id"): h for h in prev_holds if isinstance(h, dict) and h.get("id")}
    for hold in new_holds:
        if not isinstance(hold, dict):
            continue
        status = str(hold.get("status") or "").upper()
        cur_pos = int(hold.get("holdsPosition") or 0)
        if status == "READY_FOR_PICKUP" or hold.get("isSuspended") or cur_pos <= 0:
            hold["previousPosition"] = 0
            continue
        old = prev_by_id.get(hold.get("id"))
        if not old:
            hold.setdefault("previousPosition", 0)
            continue
        old_pos = int(old.get("holdsPosition") or 0)
        if old_pos > 0 and cur_pos != old_pos:
            hold["previousPosition"] = old_pos
        elif cur_pos == old_pos:
            hold["previousPosition"] = int(old.get("previousPosition") or 0)


def dispatch_notifications(
    state: dict,
    ref_date: date | None = None,
    sender=_send_notification,
) -> int:
    """Emit deduplicated critical alerts and a grouped normal digest."""
    prefs = state.get("prefs") or {}
    if not prefs.get("notificationsEnabled", True):
        return 0
    ref = ref_date or today_local()
    today_iso = ref.isoformat()
    return_warn = max(1, min(14, int(prefs.get("returnWarnDays") or 3)))
    pickup_warn = max(1, min(14, int(prefs.get("pickupWarnDays") or 2)))
    notified = state.setdefault("notified", {})
    sent = 0

    def maybe_send(dedupe_key: str, title: str, body: str, urgency: str) -> bool:
        nonlocal sent
        if notified.get(dedupe_key) == today_iso:
            return False
        if sender(neutralize_markup(title, 120), neutralize_markup(body, 220), urgency):
            notified[dedupe_key] = today_iso
            sent += 1
            return True
        return False

    critical_items: list[tuple[str, str, str, str]] = []
    ready_digest: list[tuple[str, str, str]] = []
    due_digest: list[tuple[str, str, str]] = []

    for hold in (state.get("holds") or []) + [
        m for m in (state.get("manualItems") or []) if m.get("kind") == "pickup"
    ]:
        status = str(hold.get("status") or "READY_FOR_PICKUP").upper()
        if status != "READY_FOR_PICKUP":
            continue
        title_txt = neutralize_markup(hold.get("title") or "Hold item", 80)
        lib_txt = neutralize_markup(hold.get("libraryName") or hold.get("library") or "", 40)
        branch = neutralize_markup(hold.get("pickupBranch") or "", 40)
        expiry = parse_iso_date(hold.get("expiryDate") or hold.get("dueDate"))
        d = days_until(expiry, ref) if expiry else None
        place = f"{lib_txt} ({branch})" if branch else lib_txt
        item_id = str(hold.get("id") or title_txt)
        if d is not None and d <= 0:
            critical_items.append((f"crit:{item_id}:{expiry}", "Pick up today", title_txt, place))
        elif d is not None and d <= pickup_warn:
            ready_digest.append((item_id, f"pickup:{expiry}", f"{title_txt} ({lib_txt})"))
        else:
            ready_digest.append((item_id, f"ready:{expiry}", f"{title_txt} ({lib_txt})"))

    for loan in (state.get("loans") or []) + [
        m for m in (state.get("manualItems") or []) if m.get("kind", "loan") == "loan"
    ]:
        due = parse_iso_date(loan.get("dueDate"))
        d = days_until(due, ref) if due else None
        if d is None or d > return_warn:
            continue
        title_txt = neutralize_markup(loan.get("title") or "Borrowed book", 80)
        lib_txt = neutralize_markup(loan.get("libraryName") or loan.get("library") or "", 40)
        item_id = str(loan.get("id") or title_txt)
        if d < 0:
            lbl = f"Overdue by {abs(d)} day{'s' if abs(d) != 1 else ''}"
            critical_items.append((f"crit:{item_id}:{due}", lbl, title_txt, lib_txt))
        elif d == 0:
            critical_items.append((f"crit:{item_id}:{due}", "Book due today", title_txt, lib_txt))
        else:
            due_digest.append((item_id, f"due:{due}", f"{title_txt} ({lib_txt}, in {d}d)"))

    unsent_crit = [c for c in critical_items if notified.get(c[0]) != today_iso]
    if len(unsent_crit) == 1:
        key, heading, title_txt, place = unsent_crit[0]
        body = f"{title_txt} — {place}" if place else title_txt
        maybe_send(key, heading, body, "critical")
    elif len(unsent_crit) > 1:
        sig_crit = "|".join(sorted(c[0] for c in unsent_crit))
        digest_key = f"crit_digest:{hashlib.sha256(sig_crit.encode()).hexdigest()[:10]}"
        names = [c[2] for c in unsent_crit[:3]]
        extra = f" (+{len(unsent_crit) - 3} more)" if len(unsent_crit) > 3 else ""
        if maybe_send(
            digest_key,
            f"{len(unsent_crit)} urgent library deadlines today",
            ", ".join(names) + extra,
            "critical",
        ):
            for c in unsent_crit:
                notified[c[0]] = today_iso

    all_digest = sorted(ready_digest + due_digest)
    if all_digest:
        sig_norm = "|".join(f"{i}:{k}" for i, k, _ in all_digest)
        norm_key = f"digest:{hashlib.sha256(sig_norm.encode()).hexdigest()[:10]}"
        head_parts = []
        if ready_digest:
            head_parts.append(f"{len(ready_digest)} ready for pickup")
        if due_digest:
            head_parts.append(f"{len(due_digest)} due soon")
        labels = [lbl for _, _, lbl in (ready_digest + due_digest)[:3]]
        extra = f" (+{len(all_digest) - 3} more)" if len(all_digest) > 3 else ""
        maybe_send(norm_key, " • ".join(head_parts), "; ".join(labels) + extra, "normal")

    # Prune stale notification keys (> 300 entries)
    if len(notified) > 300:
        cutoff = sorted(notified.items(), key=lambda kv: kv[1], reverse=True)[:250]
        state["notified"] = dict(cutoff)
    return sent


def public_status_payload(state: dict, extra: dict | None = None) -> dict:
    """Build sanitized JSON payload consumed by QML Service.qml and Panel.qml."""
    connected_by_slug = {
        lib["slug"]: _is_library_connected(lib)
        for lib in (state.get("libraries") or [])
    }
    libraries_out = []
    for lib in state.get("libraries") or []:
        slug = lib["slug"]
        provider = library_provider(lib)
        default_host = f"{slug}.bibliocommons.com" if provider == "bibliocommons" else ""
        catalog_host = neutralize_markup(lib.get("catalogHost") or default_host, 120)
        libraries_out.append(
            {
                "slug": slug,
                "provider": provider,
                "catalogHost": catalog_host,
                "name": neutralize_markup(lib.get("name") or slug, 80),
                "shortName": neutralize_markup(lib.get("shortName") or slug, 40),
                "overdriveKey": neutralize_markup(lib.get("overdriveKey") or "", 32),
                "defaultBranch": neutralize_markup(lib.get("defaultBranch") or "", 24),
                "branches": lib.get("branches") or [],
                "enabled": bool(lib.get("enabled", True)),
                "custom": bool(lib.get("custom", False)),
                "connected": connected_by_slug.get(slug, False),
            }
        )

    payload = {
        "ok": True,
        "stateRevision": int(state.get("stateRevision") or 0),
        "libraries": libraries_out,
        "loans": state.get("loans") or [],
        "holds": state.get("holds") or [],
        "manualItems": state.get("manualItems") or [],
        "goodreadsBooks": state.get("goodreadsBooks") or [],
        "goodreadsToReadCount": int(state.get("goodreadsToReadCount") or 0),
        "bookAvailability": state.get("bookAvailability") or {},
        "researchTopics": state.get("researchTopics") or [],
        "prefs": state.get("prefs") or dict(DEFAULT_PREFS),
        "lastSync": state.get("lastSync") or "",
        "lastGoodreadsSync": state.get("lastGoodreadsSync") or "",
        "goodreadsError": state.get("goodreadsError") or "",
        "lastError": state.get("lastError") or "",
        "summary": compute_summary(state, connected_map=connected_by_slug),
    }
    if extra:
        payload.update(extra)
    return payload


def _login_connected_library(
    state: dict,
    slug: str,
    *,
    bc_client: BiblioCommonsClient,
    vega_client: VegaClient,
) -> tuple[dict, str, HttpSession, object, tuple[str, tuple[str, str]]]:
    """Resolve library config, load keyring credentials, authenticate, and capture account identity."""
    lib = _find_library(state, slug)
    if _is_library_disconnected(lib):
        raise ValueError(f"Connect your {lib['shortName']} card in Accounts first")
    provider = library_provider(lib)
    creds = KeyringStore.get_credentials(lib["slug"], provider=provider)
    if not creds:
        raise ValueError(f"Connect your {lib['shortName']} card in Accounts first")
    expected_gen = str(lib.get("accountGeneration") or "")
    expected_creds = (str(creds.get("username") or ""), str(creds.get("pin") or ""))
    prov, sess, auth_ctx = _login_library(
        lib, expected_creds[0], expected_creds[1], bc_client=bc_client, vega_client=vega_client
    )
    return lib, prov, sess, auth_ctx, (expected_gen, expected_creds)


def _account_still_matches(
    fresh: dict,
    slug: str,
    expected_gen: str,
    expected_creds: tuple[str, str],
    *,
    require_enabled: bool = False,
) -> bool:
    """Return True only if `slug` still refers to the exact same connected account."""
    fresh_lib = next((l for l in (fresh.get("libraries") or []) if l.get("slug") == slug), None)
    if not fresh_lib:
        return False
    if require_enabled and not fresh_lib.get("enabled", True):
        return False
    if _is_library_disconnected(fresh_lib):
        return False
    if str(fresh_lib.get("accountGeneration") or "") != expected_gen:
        return False
    cur_creds = KeyringStore.get_credentials(slug, provider=library_provider(fresh_lib))
    if not cur_creds:
        return False
    return hmac.compare_digest(str(cur_creds.get("username") or ""), expected_creds[0]) and hmac.compare_digest(
        str(cur_creds.get("pin") or ""), expected_creds[1]
    )


def _clear_library_error(state: dict, slug: str) -> None:
    """Drop persisted sync errors for `slug` once an operation on that library succeeds."""
    cur = str(state.get("lastError") or "").strip()
    if not cur:
        return
    prefix = f"{slug}:"
    remaining = [p.strip() for p in cur.split(";") if p.strip() and not p.strip().startswith(prefix)]
    state["lastError"] = "; ".join(remaining[:3])


def _merge_library_loans(
    fresh: dict,
    slug: str,
    updated_loans: list[dict],
    *,
    expected_identity: tuple[str, tuple[str, str]] | None = None,
) -> bool:
    """Replace only `slug`'s loans in fresh state if the same account is still configured."""
    if expected_identity is not None:
        if not _account_still_matches(fresh, slug, expected_identity[0], expected_identity[1]):
            return False
    elif not any(l.get("slug") == slug for l in (fresh.get("libraries") or [])):
        return False
    combined = updated_loans + [l for l in (fresh.get("loans") or []) if l.get("library") != slug]
    fresh["loans"] = combined[:MAX_ITEMS]
    return True


def _merge_library_holds(
    fresh: dict,
    slug: str,
    updated_holds: list[dict],
    *,
    expected_identity: tuple[str, tuple[str, str]] | None = None,
) -> bool:
    """Replace only `slug`'s holds in fresh state and recompute queue deltas if the same account is still configured."""
    if expected_identity is not None:
        if not _account_still_matches(fresh, slug, expected_identity[0], expected_identity[1]):
            return False
    elif not any(l.get("slug") == slug for l in (fresh.get("libraries") or [])):
        return False
    prev_holds = list(fresh.get("holds") or [])
    combined = updated_holds + [h for h in prev_holds if h.get("library") != slug]
    _apply_hold_position_deltas(prev_holds, combined)
    fresh["holds"] = combined[:MAX_ITEMS]
    return True


def _fetch_goodreads_delta(
    state: dict,
    gr_client: GoodreadsClient,
    *,
    explicit: bool = False,
) -> dict:
    """Fetch Goodreads updates outside the state lock without mutating disk state."""
    prefs = state.get("prefs") or {}
    rss_url = str(prefs.get("goodreadsRss") or "").strip()
    user_slug = str(prefs.get("goodreadsUser") or "").strip()
    source = (rss_url, user_slug)
    if not rss_url and not user_slug:
        return {
            "ran": False,
            "ok": not explicit,
            "error": "Import a Goodreads CSV or add a profile ID first" if explicit else "",
            "source": source,
            "fetched_books": [],
            "to_read_count": None,
            "blocked_until": "",
            "clear_source_error": True,
        }

    now_utc = datetime.now(timezone.utc)
    blocked_until = str(state.get("goodreadsBlockedUntil") or "").strip()
    if not explicit and blocked_until:
        try:
            blocked_dt = datetime.strptime(blocked_until, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            if now_utc < blocked_dt:
                return {
                    "ran": False,
                    "ok": False,
                    "error": str(state.get("goodreadsError") or ""),
                    "source": source,
                    "fetched_books": [],
                    "to_read_count": None,
                    "blocked_until": blocked_until,
                    "clear_source_error": False,
                }
        except ValueError:
            pass

    try:
        fetched_books: list[dict] = []
        to_read_count: int | None = None
        if rss_url:
            # Prefer RSS feed over scraping HTML profile when both are configured.
            fetched_books = gr_client.fetch_rss(rss_url)
        elif user_slug:
            fetched_books, to_read_count = gr_client.fetch_public_profile_with_meta(user_slug)
        return {
            "ran": True,
            "ok": True,
            "error": "",
            "source": source,
            "fetched_books": fetched_books,
            "to_read_count": to_read_count,
            "blocked_until": "",
            "clear_source_error": False,
        }
    except GoodreadsWafError as exc:
        return {
            "ran": True,
            "ok": False,
            "error": neutralize_markup(exc, 180),
            "source": source,
            "fetched_books": [],
            "to_read_count": None,
            "blocked_until": (now_utc + timedelta(hours=GOODREADS_WAF_COOLDOWN_HOURS)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "clear_source_error": False,
        }
    except Exception as exc:
        prefix = "Goodreads RSS" if rss_url else "Goodreads"
        return {
            "ran": True,
            "ok": False,
            "error": f"{prefix}: {neutralize_markup(exc, 140)}",
            "source": source,
            "fetched_books": [],
            "to_read_count": None,
            "blocked_until": "",
            "clear_source_error": False,
        }


def _apply_goodreads_delta(fresh: dict, delta: dict, *, concurrent_write: bool = False) -> bool:
    """Merge a fetched Goodreads delta into fresh state; return False if no state change occurred."""
    if delta.get("clear_source_error"):
        fresh_prefs = fresh.get("prefs") or {}
        if str(fresh_prefs.get("goodreadsRss") or "").strip() or str(fresh_prefs.get("goodreadsUser") or "").strip():
            return False
        if not fresh.get("goodreadsError") and not fresh.get("goodreadsBlockedUntil"):
            return False
        fresh["goodreadsError"] = ""
        fresh["goodreadsBlockedUntil"] = ""
        return True

    if not delta.get("ran"):
        return False

    if concurrent_write:
        fresh_prefs = fresh.get("prefs") or {}
        fresh_source = (
            str(fresh_prefs.get("goodreadsRss") or "").strip(),
            str(fresh_prefs.get("goodreadsUser") or "").strip(),
        )
        if fresh_source != delta.get("source"):
            return False

    if delta.get("ok"):
        fetched_books = delta.get("fetched_books") or []
        if delta.get("to_read_count") is not None:
            fresh["goodreadsToReadCount"] = int(delta["to_read_count"])
        if fetched_books:
            csv_books = [
                b for b in (fresh.get("goodreadsBooks") or [])
                if str(b.get("id", "")).startswith("gr-csv:")
            ]
            fresh["goodreadsBooks"] = _dedupe_goodreads(fetched_books + csv_books)
        fresh["lastGoodreadsSync"] = now_utc_iso()
        fresh["goodreadsError"] = ""
        fresh["goodreadsBlockedUntil"] = ""
        return True

    fresh["goodreadsError"] = str(delta.get("error") or "")
    if delta.get("blocked_until"):
        fresh["goodreadsBlockedUntil"] = str(delta["blocked_until"])
    return True


def _sync_goodreads(
    state: dict,
    gr_client: GoodreadsClient,
    *,
    explicit: bool = False,
) -> tuple[bool, str]:
    """Sync Goodreads using RSS-first priority, honoring WAF cooldown unless explicitly triggered."""
    delta = _fetch_goodreads_delta(state, gr_client, explicit=explicit)
    _apply_goodreads_delta(state, delta, concurrent_write=False)
    return bool(delta.get("ok")), str(delta.get("error") or "")


def _login_library(
    lib: dict,
    username: str,
    pin: str,
    *,
    bc_client: BiblioCommonsClient,
    vega_client: VegaClient,
) -> tuple[str, HttpSession, object]:
    """Authenticate against a BiblioCommons or Vega Discover library."""
    provider = library_provider(lib)
    if provider == "vega":
        sess, ctx = vega_client.login(lib, username, pin)
        return provider, sess, ctx
    sess, acc_id = bc_client.login(lib["slug"], username, pin)
    return provider, sess, acc_id


def _fetch_library_loans(
    provider: str,
    sess: HttpSession,
    lib: dict,
    auth_ctx: object,
    *,
    bc_client: BiblioCommonsClient,
    vega_client: VegaClient,
) -> list[dict]:
    if provider == "vega":
        return vega_client.fetch_checkouts(sess, lib, auth_ctx)  # type: ignore[arg-type]
    lib_label = lib.get("shortName") or lib.get("name") or lib["slug"]
    return bc_client.fetch_checkouts(sess, lib["slug"], lib_label, str(auth_ctx))


def _fetch_library_holds(
    provider: str,
    sess: HttpSession,
    lib: dict,
    auth_ctx: object,
    *,
    bc_client: BiblioCommonsClient,
    vega_client: VegaClient,
) -> list[dict]:
    if provider == "vega":
        return vega_client.fetch_holds(sess, lib, auth_ctx)  # type: ignore[arg-type]
    lib_label = lib.get("shortName") or lib.get("name") or lib["slug"]
    return bc_client.fetch_holds(sess, lib["slug"], lib_label, str(auth_ctx))


def cmd_sync(
    state: dict,
    *,
    notify: bool = False,
    force_goodreads: bool = False,
    bc_client: BiblioCommonsClient | None = None,
    vega_client: VegaClient | None = None,
    gr_client: GoodreadsClient | None = None,
) -> dict:
    """Synchronize connected library accounts and Goodreads reading list."""
    bc = bc_client or BiblioCommonsClient()
    vg = vega_client or VegaClient()
    gr = gr_client or GoodreadsClient()

    start_revision = int(state.get("stateRevision") or 0)
    fetched_loans_by_slug: dict[str, list[dict]] = {}
    fetched_holds_by_slug: dict[str, list[dict]] = {}
    fetched_identity_by_slug: dict[str, tuple[str, tuple[str, str]]] = {}
    errors_by_slug: dict[str, str] = {}
    synced_slugs: set[str] = set()
    synced_any_lib = False

    def sync_one(
        lib: dict,
        creds: dict[str, str],
    ) -> tuple[str, bool, tuple[str, tuple[str, str]] | None, list[dict], list[dict], str]:
        slug = lib["slug"]
        expected_gen = str(lib.get("accountGeneration") or "")
        expected_creds = (str(creds.get("username") or ""), str(creds.get("pin") or ""))
        identity = (expected_gen, expected_creds)
        try:
            prov, sess, auth_ctx = _login_library(
                lib, expected_creds[0], expected_creds[1], bc_client=bc, vega_client=vg
            )
            loans = _fetch_library_loans(prov, sess, lib, auth_ctx, bc_client=bc, vega_client=vg)
            holds = _fetch_library_holds(prov, sess, lib, auth_ctx, bc_client=bc, vega_client=vg)
            return slug, True, identity, loans, holds, ""
        except PermissionError as exc:
            if str(exc) == "captcha_required":
                return slug, True, identity, [], [], f"{slug}: CAPTCHA required; sign in via browser"
            return slug, True, identity, [], [], f"{slug}: {neutralize_markup(exc, 120)}"
        except Exception as exc:
            return slug, True, identity, [], [], f"{slug}: {neutralize_markup(exc, 120)}"

    enabled_connected: list[tuple[dict, dict[str, str]]] = []
    for lib in state.get("libraries") or []:
        if not lib.get("enabled", True) or _is_library_disconnected(lib):
            continue
        creds = KeyringStore.get_credentials(lib["slug"], provider=library_provider(lib))
        if creds:
            enabled_connected.append((lib, creds))
    if enabled_connected:
        synced_any_lib = True
        with ThreadPoolExecutor(max_workers=min(4, len(enabled_connected))) as pool:
            futs = [pool.submit(sync_one, lib, creds) for lib, creds in enabled_connected]
            for fut in as_completed(futs):
                slug, did_sync, identity, loans, holds, err = fut.result()
                if not did_sync or identity is None:
                    continue
                synced_slugs.add(slug)
                fetched_identity_by_slug[slug] = identity
                if err:
                    errors_by_slug[slug] = err
                else:
                    fetched_loans_by_slug[slug] = loans
                    fetched_holds_by_slug[slug] = holds

    # Sync Goodreads on first run, explicit refresh, or >24h staleness
    prefs = state.get("prefs") or {}
    has_gr_source = bool(str(prefs.get("goodreadsRss") or "").strip() or str(prefs.get("goodreadsUser") or "").strip())
    should_sync_gr = force_goodreads or (has_gr_source and (not state.get("goodreadsBooks") or not state.get("lastGoodreadsSync")))
    if not should_sync_gr and has_gr_source:
        try:
            last_dt = datetime.strptime(state["lastGoodreadsSync"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            )
            if (datetime.now(timezone.utc) - last_dt).total_seconds() >= GOODREADS_SYNC_INTERVAL_SECONDS:
                should_sync_gr = True
        except ValueError:
            should_sync_gr = True

    gr_delta = _fetch_goodreads_delta(state, gr, explicit=force_goodreads) if should_sync_gr else None

    def apply_sync(fresh: dict) -> bool:
        concurrent_write = int(fresh.get("stateRevision") or 0) != start_revision
        fresh_active_slugs = {
            l["slug"]
            for l in (fresh.get("libraries") or [])
            if l.get("enabled", True) and _is_library_connected(l)
        }
        matching_synced_slugs = {
            slug
            for slug in synced_slugs
            if _account_still_matches(
                fresh,
                slug,
                fetched_identity_by_slug[slug][0],
                fetched_identity_by_slug[slug][1],
                require_enabled=True,
            )
        }
        if matching_synced_slugs:
            prev_fresh_loans = list(fresh.get("loans") or [])
            prev_fresh_holds = list(fresh.get("holds") or [])
            merged_loans = [
                item for item in prev_fresh_loans
                if item.get("library") not in matching_synced_slugs
                or item.get("library") in errors_by_slug
            ]
            merged_holds = [
                item for item in prev_fresh_holds
                if item.get("library") not in matching_synced_slugs
                or item.get("library") in errors_by_slug
            ]
            for slug in matching_synced_slugs:
                if slug in errors_by_slug:
                    continue
                merged_loans.extend(fetched_loans_by_slug.get(slug) or [])
                merged_holds.extend(fetched_holds_by_slug.get(slug) or [])
            fresh["loans"] = merged_loans[:MAX_ITEMS]
            _apply_hold_position_deltas(prev_fresh_holds, merged_holds)
            fresh["holds"] = merged_holds[:MAX_ITEMS]

        gr_applied = _apply_goodreads_delta(fresh, gr_delta, concurrent_write=concurrent_write) if gr_delta is not None else False
        if synced_slugs and not matching_synced_slugs and not gr_applied:
            return False

        fresh["lastSync"] = now_utc_iso()
        active_new_errors = [
            err for slug, err in errors_by_slug.items() if slug in matching_synced_slugs
        ]
        preserved_errors = [
            part.strip()
            for part in str(fresh.get("lastError") or "").split(";")
            if part.strip()
            and part.strip().split(":", 1)[0] not in matching_synced_slugs
            and part.strip().split(":", 1)[0] in fresh_active_slugs
        ]
        combined_errors = active_new_errors + preserved_errors
        fresh["lastError"] = "; ".join(combined_errors[:3]) if combined_errors else ""
        if notify or bool(matching_synced_slugs):
            dispatch_notifications(fresh)
        return True

    committed = commit_state_update(apply_sync, fallback_state=state)
    return public_status_payload(committed)


_SEARCH_STOPWORDS = {"the", "of", "a", "an", "and", "in", "to", "for", "by", "on", "is", "with", "at"}


def _search_tokens(text: str) -> list[str]:
    """Extract normalized search tokens (ASCII words + CJK chars) excluding stopwords."""
    raw = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", (text or "").lower())
    out: list[str] = []
    seen = set()
    for tok in raw:
        if tok in _SEARCH_STOPWORDS:
            continue
        if tok.isascii() and len(tok) < 2:
            continue
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def _score_search_result(clean_query: str, q_tokens: list[str], item: dict) -> tuple[int, int, int]:
    """Return (bucket, -matched_count, -phrase_bonus) for relevance ranking."""
    title_l = str(item.get("title") or "").lower()
    author_l = str(item.get("author") or "").lower()
    hay = f"{title_l} {author_l}"
    hay_words = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", hay))

    matched = 0
    for tok in q_tokens:
        if tok in hay_words or (len(tok) >= 4 and tok in hay):
            matched += 1

    # Check whether query prefix/title phrase appears verbatim in result title
    phrase_bonus = 0
    q_lower = clean_query.lower().strip()
    if q_lower and (q_lower in title_l or (len(q_tokens) >= 2 and " ".join(q_tokens[:2]) in title_l)):
        phrase_bonus = 1

    if not q_tokens:
        return (0, 0, -phrase_bonus)
    ratio = matched / len(q_tokens)
    if phrase_bonus or ratio >= 0.6:
        bucket = 0
    elif matched > 0:
        bucket = 1
    else:
        bucket = 2
    return (bucket, -matched, -phrase_bonus)


def cmd_search(
    state: dict,
    query: str,
    include_libby: bool = True,
    bc_client: BiblioCommonsClient | None = None,
    vega_client: VegaClient | None = None,
    od_client: OverDriveClient | None = None,
) -> dict:
    """Search enabled libraries (BiblioCommons & Vega Discover) and OverDrive/Libby concurrently."""
    clean_query = neutralize_markup(query, 120)
    if not clean_query:
        return {"ok": True, "query": "", "results": [], "errors": []}

    bc = bc_client or BiblioCommonsClient()
    vg = vega_client or VegaClient()
    od = od_client or OverDriveClient()
    enabled_libs = [lib for lib in (state.get("libraries") or []) if lib.get("enabled", True)]
    results: list[dict] = []
    errors: list[str] = []

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {}
        for lib in enabled_libs:
            search_fn = vg.search_catalog if library_provider(lib) == "vega" else bc.search_catalog
            futures[pool.submit(search_fn, lib, clean_query, 3)] = f"{lib['slug']} catalog"
            if include_libby and lib.get("overdriveKey"):
                futures[pool.submit(od.search_media, lib, clean_query, 2)] = f"{lib['slug']} Libby"
        for fut in as_completed(futures):
            label = futures[fut]
            try:
                results.extend(fut.result())
            except Exception as exc:
                errors.append(f"{label}: {neutralize_markup(exc, 90)}")

    q_tokens = _search_tokens(clean_query)
    scored = [(_score_search_result(clean_query, q_tokens, r), r) for r in results]
    # Drop zero-overlap noise when at least one library returned a token match
    if any(score[0] < 2 for score, _r in scored):
        scored = [(score, r) for score, r in scored if score[0] < 2]

    def _format_rank(fmt: str) -> int:
        f = fmt.upper()
        if f in ("BK", "LARGE_PRINT", "GRAPHIC_NOVEL", "PBK"):
            return 0
        if f in ("EBOOK",):
            return 1
        if f in ("EAUDIOBOOK", "AUDIOBOOK", "BOOK_CD"):
            return 2
        return 3

    scored.sort(
        key=lambda pair: (
            pair[0][0],  # relevance bucket (0 strong, 1 partial)
            pair[0][2],  # phrase bonus
            pair[0][1],  # more matched tokens first
            0 if pair[1].get("available") else 1,
            round(int(pair[1].get("heldCopies") or 0) / max(1, int(pair[1].get("totalCopies") or 1)), 3),
            _format_rank(str(pair[1].get("format") or "")),
            0 if pair[1].get("materialType") == "PHYSICAL" else 1,
            int(pair[1].get("heldCopies") or 0),
            int(pair[1].get("estimatedWaitDays") or 0),
            pair[1].get("libraryName", ""),
        )
    )
    ranked_results = [r for _score, r in scored]
    return {
        "ok": True,
        "query": clean_query,
        "results": ranked_results[:MAX_SEARCH_RESULTS],
        "errors": errors[:4],
    }


def cmd_check_list(
    state: dict,
    *,
    max_books: int = 10,
    bc_client: BiblioCommonsClient | None = None,
    vega_client: VegaClient | None = None,
    od_client: OverDriveClient | None = None,
) -> dict:
    """Batch-check availability across enabled libraries for Goodreads books."""
    bc = bc_client or BiblioCommonsClient()
    vg = vega_client or VegaClient()
    od = od_client or OverDriveClient()
    enabled_libs = [lib for lib in (state.get("libraries") or []) if lib.get("enabled", True)]
    if not enabled_libs:
        raise ValueError("Add or enable at least one library in Accounts first")

    shelf_titles = {
        _norm_book_title(item.get("title") or "")
        for item in (state.get("loans") or []) + (state.get("holds") or [])
        if item.get("title")
    }
    shelf_titles = {t for t in shelf_titles if len(t) >= 3}

    shelf_order = {"to-read": 0, "currently-reading": 1}
    finished_ids = set()
    candidates = []
    for book in state.get("goodreadsBooks") or []:
        if not isinstance(book, dict):
            continue
        shelf_l = str(book.get("shelf") or "").lower()
        if shelf_l in ("favorite", "read"):
            if book.get("id"):
                finished_ids.add(book["id"])
            continue
        if not book.get("searchQuery"):
            continue
        norm_t = _norm_book_title(book.get("title") or "")
        if norm_t and norm_t in shelf_titles:
            continue
        prio = shelf_order.get(shelf_l, 2)
        candidates.append((prio, book))
    candidates.sort(key=lambda pair: pair[0])

    limit = max(1, min(15, int(max_books)))
    selected = [b for _p, b in candidates[:limit]]
    stamp = now_utc_iso()

    def scan_one(book: dict) -> tuple[str, dict | None]:
        res = cmd_search(
            state,
            book["searchQuery"],
            include_libby=True,
            bc_client=bc,
            vega_client=vg,
            od_client=od,
        )
        hits = res.get("results") or []
        if not hits:
            return book["id"], {
                "checkedAt": stamp,
                "availableNow": False,
                "bestSource": "",
                "bestLibrary": "",
                "bestLibraryName": "",
                "bestFormat": "",
                "availableCopies": 0,
                "totalCopies": 0,
                "heldCopies": 0,
                "estimatedWaitDays": 0,
                "metadataId": "",
                "materialType": "",
                "url": "",
            }
        best = hits[0]
        return book["id"], {
            "checkedAt": stamp,
            "availableNow": bool(best.get("available")),
            "bestSource": str(best.get("source") or ""),
            "bestLibrary": str(best.get("library") or ""),
            "bestLibraryName": str(best.get("libraryName") or ""),
            "bestFormat": str(best.get("format") or ""),
            "availableCopies": int(best.get("availableCopies") or 0),
            "totalCopies": int(best.get("totalCopies") or 0),
            "heldCopies": int(best.get("heldCopies") or 0),
            "estimatedWaitDays": int(best.get("estimatedWaitDays") or 0),
            "metadataId": str(best.get("metadataId") or ""),
            "materialType": str(best.get("materialType") or ""),
            "url": str(best.get("url") or ""),
        }

    checked_updates: dict[str, dict] = {}
    avail_now_count = 0
    if selected:
        with ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
            futs = [pool.submit(scan_one, b) for b in selected]
            for fut in as_completed(futs):
                bid, summary = fut.result()
                if summary is not None:
                    checked_updates[bid] = summary
                    if summary.get("availableNow"):
                        avail_now_count += 1

    def apply_check(fresh: dict) -> None:
        avail_map = {
            k: v for k, v in (fresh.get("bookAvailability") or {}).items()
            if k not in finished_ids
        }
        avail_map.update(checked_updates)
        # Cap stored entries at 100
        if len(avail_map) > 100:
            for stale_key in list(avail_map.keys())[: len(avail_map) - 100]:
                avail_map.pop(stale_key, None)
        fresh["bookAvailability"] = avail_map

    committed = commit_state_update(apply_check, fallback_state=state)
    msg = f"Checked {len(selected)} book(s) ({avail_now_count} available now)"
    return public_status_payload(committed, {"actionMessage": msg, "actionOk": True})


def _read_stdin_json() -> dict:
    """Read a single JSON object line from stdin without buffering secrets in argv."""
    line = sys.stdin.readline()
    if not line:
        raise ValueError("Expected JSON payload on stdin")
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise ValueError("Stdin payload must be a JSON object")
    return obj


def _find_library(state: dict, slug: str) -> dict:
    clean = validate_slug(slug)
    for lib in state.get("libraries") or []:
        if lib.get("slug") == clean:
            return lib
    raise ValueError(f"Unknown library: {clean}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Omarchy Library Shelf backend")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")

    p_sync = sub.add_parser("sync")
    p_sync.add_argument("--notify", action="store_true")
    p_sync.add_argument("--force-goodreads", action="store_true")

    p_renew = sub.add_parser("renew")
    p_renew.add_argument("--library", required=True)
    p_renew.add_argument("--checkout-id", required=True)

    p_renew_all = sub.add_parser("renew-all")
    p_renew_all.add_argument("--library", default="")
    p_renew_all.add_argument("--max-days", type=int, default=0)

    p_hold = sub.add_parser("place-hold")
    p_hold.add_argument("--library", required=True)
    p_hold.add_argument("--metadata-id", required=True)
    p_hold.add_argument("--material-type", default="PHYSICAL")
    p_hold.add_argument("--branch", default="")

    p_cancel = sub.add_parser("cancel-hold")
    p_cancel.add_argument("--library", required=True)
    p_cancel.add_argument("--hold-id", required=True)
    p_cancel.add_argument("--metadata-id", default="")

    p_susp = sub.add_parser("suspend-hold")
    p_susp.add_argument("--library", required=True)
    p_susp.add_argument("--hold-id", required=True)
    p_susp.add_argument("--resume", action="store_true")
    p_susp.add_argument("--days", type=int, default=14)
    p_susp.add_argument("--until", default="")

    p_check_list = sub.add_parser("check-list")
    p_check_list.add_argument("--limit", type=int, default=10)

    p_search = sub.add_parser("search")
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--include-libby", action="store_true", default=True)
    p_search.add_argument("--no-libby", action="store_false", dest="include_libby")

    sub.add_parser("goodreads-sync")

    p_csv = sub.add_parser("goodreads-import")
    p_csv.add_argument("--csv", required=True)

    sub.add_parser("save-account")

    p_rm_acc = sub.add_parser("remove-account")
    p_rm_acc.add_argument("--library", required=True)

    p_add_lib = sub.add_parser("add-library")
    p_add_lib.add_argument("--slug", required=True)
    p_add_lib.add_argument("--name", default="")
    p_add_lib.add_argument("--overdrive-key", default="")

    p_rm_lib = sub.add_parser("remove-library")
    p_rm_lib.add_argument("--library", required=True)

    p_tog_lib = sub.add_parser("toggle-library")
    p_tog_lib.add_argument("--library", required=True)
    p_tog_lib.add_argument("--enabled", required=True, choices=["true", "false"])

    p_t_add = sub.add_parser("topic-add")
    p_t_add.add_argument("--topic", required=True)

    p_t_rm = sub.add_parser("topic-remove")
    p_t_rm.add_argument("--topic", required=True)

    sub.add_parser("manual-add")

    p_m_rm = sub.add_parser("manual-remove")
    p_m_rm.add_argument("--id", required=True)

    p_m_bump = sub.add_parser("manual-bump")
    p_m_bump.add_argument("--id", required=True)
    p_m_bump.add_argument("--days", type=int, default=14)

    sub.add_parser("update-prefs")
    p_clear = sub.add_parser("clear-error")
    p_clear.add_argument("--expected", default="")

    args = parser.parse_args(argv)
    state = load_state()
    bc = BiblioCommonsClient()
    vg = VegaClient()
    gr = GoodreadsClient()

    try:
        if args.cmd == "status":
            with state_lock():
                fresh = load_state()
                payload = public_status_payload(fresh)
            print(json.dumps(payload, ensure_ascii=False))
            return 0

        if args.cmd == "clear-error":
            has_expected = args.expected != ""
            expected = neutralize_markup(args.expected, 180) if has_expected else ""

            def apply_clear(fresh: dict) -> bool:
                cur = neutralize_markup(fresh.get("lastError") or "", 180)
                if has_expected and cur != expected:
                    return False
                if not fresh.get("lastError"):
                    return False
                fresh["lastError"] = ""
                return True

            committed = commit_state_update(apply_clear, fallback_state=state)
            print(json.dumps(public_status_payload(committed), ensure_ascii=False))
            return 0

        if args.cmd == "sync":
            out = cmd_sync(state, notify=args.notify, force_goodreads=args.force_goodreads, bc_client=bc, vega_client=vg, gr_client=gr)
            print(json.dumps(out, ensure_ascii=False))
            return 0

        if args.cmd == "renew":
            lib, prov, sess, auth_ctx, expected_identity = _login_connected_library(
                state, args.library, bc_client=bc, vega_client=vg
            )
            if prov == "vega":
                res = vg.renew_checkouts(sess, lib, auth_ctx, [args.checkout_id])  # type: ignore[arg-type]
            else:
                res = bc.renew_checkouts(sess, lib["slug"], str(auth_ctx), [args.checkout_id])
            updated_loans = _fetch_library_loans(prov, sess, lib, auth_ctx, bc_client=bc, vega_client=vg)

            def apply_renew(fresh: dict) -> bool:
                if not _merge_library_loans(fresh, lib["slug"], updated_loans, expected_identity=expected_identity):
                    return False
                _clear_library_error(fresh, lib["slug"])
                return True

            committed = commit_state_update(apply_renew, fallback_state=state)
            msg = f"Renewed {res['renewed']} item" if res["renewed"] else ("; ".join(res["messages"]) or "Not eligible to renew")
            print(json.dumps(public_status_payload(committed, {"actionMessage": msg, "actionOk": res["renewed"] > 0}), ensure_ascii=False))
            return 0

        if args.cmd == "renew-all":
            target_lib = validate_slug(args.library) if args.library else ""
            max_days = max(1, min(14, int(args.max_days or (state.get("prefs") or {}).get("returnWarnDays") or 3)))
            by_lib: dict[str, list[str]] = {}
            for loan in state.get("loans") or []:
                if target_lib and loan.get("library") != target_lib:
                    continue
                if not (loan.get("canRenew") and loan.get("checkoutId")):
                    continue
                due_days = days_until(str(loan.get("dueDate") or ""))
                if due_days is not None and due_days <= max_days:
                    by_lib.setdefault(loan["library"], []).append(loan["checkoutId"])
            if not by_lib:
                print(
                    json.dumps(
                        public_status_payload(
                            state, {"actionMessage": "No due-soon loans eligible to renew", "actionOk": True}
                        ),
                        ensure_ascii=False,
                    )
                )
                return 0
            total_renewed = 0
            msgs = []
            updated_loans_by_slug: dict[str, list[dict]] = {}
            fetched_identity_by_slug: dict[str, tuple[str, tuple[str, str]]] = {}
            for slug, cids in by_lib.items():
                lib = next((l for l in (state.get("libraries") or []) if l.get("slug") == slug), None)
                if not lib or not lib.get("enabled", True) or _is_library_disconnected(lib):
                    continue
                provider = library_provider(lib)
                creds = KeyringStore.get_credentials(slug, provider=provider)
                if not creds:
                    continue
                expected_gen = str(lib.get("accountGeneration") or "")
                expected_creds = (str(creds.get("username") or ""), str(creds.get("pin") or ""))
                prov, sess, auth_ctx = _login_library(
                    lib, expected_creds[0], expected_creds[1], bc_client=bc, vega_client=vg
                )
                if prov == "vega":
                    res = vg.renew_checkouts(sess, lib, auth_ctx, cids)  # type: ignore[arg-type]
                else:
                    res = bc.renew_checkouts(sess, slug, str(auth_ctx), cids)
                total_renewed += res["renewed"]
                msgs.extend(res["messages"])
                updated_loans_by_slug[slug] = _fetch_library_loans(
                    prov, sess, lib, auth_ctx, bc_client=bc, vega_client=vg
                )
                fetched_identity_by_slug[slug] = (expected_gen, expected_creds)

            def apply_renew_all(fresh: dict) -> bool:
                if not updated_loans_by_slug:
                    return False
                changed = False
                for slug, updated_loans in updated_loans_by_slug.items():
                    if _merge_library_loans(
                        fresh, slug, updated_loans, expected_identity=fetched_identity_by_slug[slug]
                    ):
                        _clear_library_error(fresh, slug)
                        changed = True
                return changed

            committed = commit_state_update(apply_renew_all, fallback_state=state)
            msg = f"Renewed {total_renewed} item(s)" + (f" ({'; '.join(msgs[:2])})" if msgs else "")
            ok = total_renewed > 0 or not msgs
            print(json.dumps(public_status_payload(committed, {"actionMessage": msg, "actionOk": ok}), ensure_ascii=False))
            return 0

        if args.cmd == "place-hold":
            lib, prov, sess, auth_ctx, expected_identity = _login_connected_library(
                state, args.library, bc_client=bc, vega_client=vg
            )
            branch = args.branch or lib.get("defaultBranch") or ""
            if prov == "vega":
                res = vg.place_hold(sess, lib, auth_ctx, args.metadata_id, args.material_type, branch)  # type: ignore[arg-type]
            else:
                res = bc.place_hold(sess, lib["slug"], str(auth_ctx), args.metadata_id, args.material_type, branch)
            updated_holds = _fetch_library_holds(prov, sess, lib, auth_ctx, bc_client=bc, vega_client=vg)

            def apply_place_hold(fresh: dict) -> bool:
                if not _merge_library_holds(fresh, lib["slug"], updated_holds, expected_identity=expected_identity):
                    return False
                _clear_library_error(fresh, lib["slug"])
                return True

            committed = commit_state_update(apply_place_hold, fallback_state=state)
            pos = res.get("position", 0)
            msg = f"Hold placed at {lib['shortName']}" + (f" (Queue #{pos})" if pos > 0 else "")
            print(json.dumps(public_status_payload(committed, {"actionMessage": msg, "actionOk": True}), ensure_ascii=False))
            return 0

        if args.cmd == "cancel-hold":
            lib, prov, sess, auth_ctx, expected_identity = _login_connected_library(
                state, args.library, bc_client=bc, vega_client=vg
            )
            if prov == "vega":
                vg.cancel_hold(sess, lib, auth_ctx, args.hold_id, args.metadata_id)  # type: ignore[arg-type]
            else:
                bc.cancel_hold(sess, lib["slug"], str(auth_ctx), args.hold_id, args.metadata_id)
            updated_holds = _fetch_library_holds(prov, sess, lib, auth_ctx, bc_client=bc, vega_client=vg)

            def apply_cancel_hold(fresh: dict) -> bool:
                if not _merge_library_holds(fresh, lib["slug"], updated_holds, expected_identity=expected_identity):
                    return False
                _clear_library_error(fresh, lib["slug"])
                return True

            committed = commit_state_update(apply_cancel_hold, fallback_state=state)
            msg = f"Cancelled hold at {lib['shortName']}"
            print(json.dumps(public_status_payload(committed, {"actionMessage": msg, "actionOk": True}), ensure_ascii=False))
            return 0

        if args.cmd == "suspend-hold":
            lib, prov, sess, auth_ctx, expected_identity = _login_connected_library(
                state, args.library, bc_client=bc, vega_client=vg
            )
            suspended = not args.resume
            end_date = args.until.strip()
            if suspended and not end_date and prov != "vega":
                days = max(1, min(180, int(args.days or 14)))
                end_date = (today_local() + timedelta(days=days)).isoformat()
            if prov == "vega":
                res = vg.update_hold_suspension(sess, lib, auth_ctx, args.hold_id, suspended, end_date)  # type: ignore[arg-type]
            else:
                res = bc.update_hold_suspension(sess, lib["slug"], str(auth_ctx), args.hold_id, suspended, end_date)
            updated_holds = _fetch_library_holds(prov, sess, lib, auth_ctx, bc_client=bc, vega_client=vg)

            def apply_suspend_hold(fresh: dict) -> bool:
                if not _merge_library_holds(fresh, lib["slug"], updated_holds, expected_identity=expected_identity):
                    return False
                _clear_library_error(fresh, lib["slug"])
                return True

            committed = commit_state_update(apply_suspend_hold, fallback_state=state)
            if suspended:
                msg = f"Paused hold until {res['endDate']}" if res.get("endDate") else f"Paused hold at {lib['shortName']}"
            else:
                msg = f"Resumed hold at {lib['shortName']}"
            print(json.dumps(public_status_payload(committed, {"actionMessage": msg, "actionOk": True}), ensure_ascii=False))
            return 0

        if args.cmd == "check-list":
            out = cmd_check_list(state, max_books=args.limit, bc_client=bc, vega_client=vg)
            print(json.dumps(out, ensure_ascii=False))
            return 0

        if args.cmd == "search":
            print(json.dumps(cmd_search(state, args.query, args.include_libby, bc_client=bc, vega_client=vg), ensure_ascii=False))
            return 0

        if args.cmd == "goodreads-sync":
            start_revision = int(state.get("stateRevision") or 0)
            delta = _fetch_goodreads_delta(state, gr, explicit=True)

            def apply_gr_sync(fresh: dict) -> bool:
                concurrent_write = int(fresh.get("stateRevision") or 0) != start_revision
                return _apply_goodreads_delta(fresh, delta, concurrent_write=concurrent_write)

            committed = commit_state_update(apply_gr_sync, fallback_state=state)
            ok = bool(delta.get("ok"))
            err = str(delta.get("error") or "")
            msg = f"Loaded {len(committed.get('goodreadsBooks') or [])} Goodreads books" if ok else (err or "Goodreads sync failed")
            print(json.dumps(public_status_payload(committed, {"actionMessage": msg, "actionOk": ok}), ensure_ascii=False))
            return 0

        if args.cmd == "goodreads-import":
            imported = gr.import_csv(args.csv)

            def apply_gr_import(fresh: dict) -> None:
                profile_books = [
                    b for b in (fresh.get("goodreadsBooks") or [])
                    if not str(b.get("id", "")).startswith("gr-csv:")
                ]
                fresh["goodreadsBooks"] = _dedupe_goodreads(imported + profile_books)
                fresh["lastGoodreadsSync"] = now_utc_iso()
                fresh["goodreadsError"] = ""
                fresh["goodreadsBlockedUntil"] = ""

            committed = commit_state_update(apply_gr_import, fallback_state=state)
            print(
                json.dumps(
                    public_status_payload(
                        committed,
                        {"actionMessage": f"Imported {len(imported)} Goodreads books", "actionOk": True},
                    ),
                    ensure_ascii=False,
                )
            )
            return 0

        if args.cmd == "save-account":
            data = _read_stdin_json()
            lib = _find_library(state, str(data.get("library") or ""))
            lib_slug = lib["slug"]
            lib_short = lib["shortName"]
            username = str(data.get("username") or "").strip()
            pin = str(data.get("pin") or "").strip()
            branch = neutralize_markup(data.get("branch") or lib.get("defaultBranch") or "", 24)
            # Verify login and fetch loans/holds before saving credentials to keyring
            prov, sess, auth_ctx = _login_library(
                lib, username, pin, bc_client=bc, vega_client=vg
            )
            lib_loans = _fetch_library_loans(prov, sess, lib, auth_ctx, bc_client=bc, vega_client=vg)
            lib_holds = _fetch_library_holds(prov, sess, lib, auth_ctx, bc_client=bc, vega_client=vg)
            discovered_branches = None
            if prov == "vega":
                pickup_branches = vg.fetch_pickup_locations(sess, lib, auth_ctx)  # type: ignore[arg-type]
                if pickup_branches:
                    discovered_branches = pickup_branches
                if not branch:
                    pref_loc = str(auth_ctx.get("preferredPickupLocation") or "") if isinstance(auth_ctx, dict) else ""
                    branch = pref_loc or (pickup_branches[0]["id"] if pickup_branches else "")
            elif not lib.get("branches"):
                meta = bc.discover_library(lib_slug)
                if meta and meta.get("branches"):
                    discovered_branches = meta["branches"]

            def apply_save_account(fresh: dict) -> None:
                fresh_lib = _find_library(fresh, lib_slug)
                KeyringStore.set_credentials(
                    fresh_lib["slug"], username, pin, provider=library_provider(fresh_lib)
                )
                fresh_lib["accountState"] = "connected"
                fresh_lib["accountGeneration"] = uuid.uuid4().hex[:16]
                fresh_lib.pop("keyringDeleteFailed", None)
                if discovered_branches:
                    fresh_lib["branches"] = discovered_branches
                if branch:
                    fresh_lib["defaultBranch"] = branch
                fresh_lib["enabled"] = True
                _merge_library_loans(fresh, fresh_lib["slug"], lib_loans)
                _merge_library_holds(fresh, fresh_lib["slug"], lib_holds)
                _clear_library_error(fresh, fresh_lib["slug"])
                fresh["lastSync"] = now_utc_iso()
                dispatch_notifications(fresh)

            committed = commit_state_update(apply_save_account, fallback_state=state)
            msg = f"Connected {lib_short} ({len(lib_loans)} loans, {len(lib_holds)} holds)"
            print(
                json.dumps(
                    public_status_payload(
                        committed, {"actionMessage": msg, "actionOk": True}
                    ),
                    ensure_ascii=False,
                )
            )
            return 0

        if args.cmd == "remove-account":
            removed_short = ""
            keyring_err = ""

            def apply_remove_account(fresh: dict) -> None:
                nonlocal removed_short, keyring_err
                fresh_lib = _find_library(fresh, args.library)
                removed_short = fresh_lib["shortName"]
                fresh_lib["accountState"] = "disconnected"
                fresh_lib["accountGeneration"] = uuid.uuid4().hex[:16]
                fresh["loans"] = [l for l in fresh.get("loans", []) if l.get("library") != fresh_lib["slug"]]
                fresh["holds"] = [h for h in fresh.get("holds", []) if h.get("library") != fresh_lib["slug"]]
                _clear_library_error(fresh, fresh_lib["slug"])
                try:
                    KeyringStore.delete_credentials(fresh_lib["slug"], provider=library_provider(fresh_lib))
                except Exception as exc:
                    keyring_err = neutralize_markup(exc, 140) or "Keyring credential deletion failed"
                    fresh_lib["keyringDeleteFailed"] = True
                else:
                    fresh_lib.pop("keyringDeleteFailed", None)

            committed = commit_state_update(apply_remove_account, fallback_state=state)
            if keyring_err:
                msg = neutralize_markup(
                    f"Disconnected {removed_short}, but failed to clear keyring credentials: {keyring_err}",
                    180,
                )
                print(
                    json.dumps(
                        public_status_payload(
                            committed,
                            {"ok": False, "error": msg, "actionMessage": msg, "actionOk": False},
                        ),
                        ensure_ascii=False,
                    )
                )
                return 1
            print(
                json.dumps(
                    public_status_payload(
                        committed, {"actionMessage": f"Disconnected {removed_short}", "actionOk": True}
                    ),
                    ensure_ascii=False,
                )
            )
            return 0

        if args.cmd == "add-library":
            if len(state.get("libraries") or []) >= MAX_LIBRARIES:
                raise ValueError("Maximum number of libraries reached")
            provider, target = parse_library_input(args.slug)
            user_name = neutralize_markup(args.name, 80)
            if provider == "vega":
                if any(
                    library_provider(l) == "vega"
                    and str(l.get("catalogHost") or "").lower() == target
                    for l in state.get("libraries") or []
                ):
                    raise ValueError(f"Library '{target}' already exists")
                discovered = vg.discover_library(target)
                od_key = validate_slug(args.overdrive_key) if args.overdrive_key.strip() else discovered["overdriveKey"]
            else:
                slug = target
                if any(l.get("slug") == slug for l in state.get("libraries") or []):
                    raise ValueError(f"Library '{slug}' already exists")
                discovered = bc.discover_library(slug)
                if not discovered and not user_name:
                    raise ValueError(
                        f"Could not find BiblioCommons library '{slug}'; check subdomain or enter a display name"
                    )
                od_key = (
                    validate_slug(args.overdrive_key)
                    if args.overdrive_key.strip()
                    else (discovered["overdriveKey"] if discovered else "")
                )
                branches = discovered["branches"] if (discovered and discovered.get("branches")) else bc.fetch_locations(slug, [])

            added_short = ""

            def apply_add_library(fresh: dict) -> None:
                nonlocal added_short
                if len(fresh.get("libraries") or []) >= MAX_LIBRARIES:
                    raise ValueError("Maximum number of libraries reached")
                if provider == "vega":
                    if any(
                        library_provider(l) == "vega"
                        and str(l.get("catalogHost") or "").lower() == target
                        for l in fresh.get("libraries") or []
                    ):
                        raise ValueError(f"Library '{target}' already exists")
                    existing_slugs = {l.get("slug") for l in (fresh.get("libraries") or [])}
                    vega_slug = discovered["slug"]
                    if vega_slug in existing_slugs:
                        cand = f"{vega_slug[:27]}-vega"
                        if cand not in existing_slugs and SLUG_RE.match(cand):
                            vega_slug = cand
                        else:
                            suffix = hashlib.sha256(discovered["catalogHost"].encode()).hexdigest()[:6]
                            vega_slug = f"{vega_slug[:25]}-{suffix}"
                    name = user_name or discovered["name"]
                    short_name = _derive_short_name(user_name, vega_slug.upper()) if user_name else discovered["shortName"]
                    entry = {
                        "slug": vega_slug,
                        "provider": "vega",
                        "name": name,
                        "shortName": short_name,
                        "catalogHost": discovered["catalogHost"],
                        "apiHost": discovered["apiHost"],
                        "authHost": discovered["authHost"],
                        "authPath": discovered["authPath"],
                        "customerDomain": discovered["customerDomain"],
                        "siteCode": discovered["siteCode"],
                        "idpType": discovered["idpType"],
                        "overdriveKey": od_key,
                        "defaultBranch": "",
                        "branches": [],
                        "accountState": "disconnected",
                        "accountGeneration": uuid.uuid4().hex[:16],
                        "enabled": True,
                        "custom": True,
                    }
                else:
                    if any(l.get("slug") == target for l in fresh.get("libraries") or []):
                        raise ValueError(f"Library '{target}' already exists")
                    name = user_name or (discovered["name"] if discovered else target.upper())
                    short_name = discovered["shortName"] if (discovered and not user_name) else name[:28]
                    entry = {
                        "slug": target,
                        "provider": "bibliocommons",
                        "catalogHost": f"{target}.bibliocommons.com",
                        "name": name,
                        "shortName": short_name,
                        "overdriveKey": od_key,
                        "defaultBranch": branches[0]["id"] if branches else "",
                        "branches": branches,
                        "accountState": "disconnected",
                        "accountGeneration": uuid.uuid4().hex[:16],
                        "enabled": True,
                        "custom": True,
                    }
                added_short = entry["shortName"]
                fresh.setdefault("libraries", []).append(entry)

            committed = commit_state_update(apply_add_library, fallback_state=state)
            print(
                json.dumps(
                    public_status_payload(
                        committed, {"actionMessage": f"Added {added_short}", "actionOk": True}
                    ),
                    ensure_ascii=False,
                )
            )
            return 0

        if args.cmd == "remove-library":
            removed_short = ""
            keyring_err = ""

            def apply_remove_library(fresh: dict) -> None:
                nonlocal removed_short, keyring_err
                fresh_lib = _find_library(fresh, args.library)
                slug = fresh_lib["slug"]
                removed_short = fresh_lib["shortName"]
                was_clean_disconnected = _is_library_disconnected(fresh_lib) and not bool(
                    fresh_lib.get("keyringDeleteFailed")
                )
                try:
                    KeyringStore.delete_credentials(slug, provider=library_provider(fresh_lib))
                except KeyringUnavailableError as exc:
                    if not was_clean_disconnected:
                        keyring_err = neutralize_markup(exc, 140) or "Keyring credential deletion failed"
                except Exception as exc:
                    keyring_err = neutralize_markup(exc, 140) or "Keyring credential deletion failed"
                fresh["libraries"] = [l for l in (fresh.get("libraries") or []) if l.get("slug") != slug]
                fresh["loans"] = [l for l in (fresh.get("loans") or []) if l.get("library") != slug]
                fresh["holds"] = [h for h in (fresh.get("holds") or []) if h.get("library") != slug]
                _clear_library_error(fresh, slug)

            committed = commit_state_update(apply_remove_library, fallback_state=state)
            if keyring_err:
                msg = neutralize_markup(
                    f"Removed {removed_short}, but failed to clear keyring credentials: {keyring_err}",
                    180,
                )
                print(
                    json.dumps(
                        public_status_payload(
                            committed,
                            {"ok": False, "error": msg, "actionMessage": msg, "actionOk": False},
                        ),
                        ensure_ascii=False,
                    )
                )
                return 1
            print(
                json.dumps(
                    public_status_payload(
                        committed, {"actionMessage": f"Removed {removed_short}", "actionOk": True}
                    ),
                    ensure_ascii=False,
                )
            )
            return 0

        if args.cmd == "toggle-library":
            enabled_val = args.enabled == "true"

            def apply_toggle(fresh: dict) -> None:
                fresh_lib = _find_library(fresh, args.library)
                fresh_lib["enabled"] = enabled_val

            committed = commit_state_update(apply_toggle, fallback_state=state)
            print(json.dumps(public_status_payload(committed), ensure_ascii=False))
            return 0

        if args.cmd == "topic-add":
            topic = neutralize_markup(args.topic, 60)
            if not topic:
                raise ValueError("Topic cannot be empty")

            def apply_topic_add(fresh: dict) -> bool:
                topics = fresh.setdefault("researchTopics", [])
                if any(t.lower() == topic.lower() for t in topics):
                    return False
                if len(topics) >= MAX_TOPICS:
                    topics.pop(0)
                topics.append(topic)
                return True

            committed = commit_state_update(apply_topic_add, fallback_state=state)
            print(json.dumps(public_status_payload(committed), ensure_ascii=False))
            return 0

        if args.cmd == "topic-remove":
            target = str(args.topic or "").strip().lower()

            def apply_topic_remove(fresh: dict) -> bool:
                before = fresh.get("researchTopics") or []
                after = [t for t in before if t.lower() != target]
                if len(after) == len(before):
                    return False
                fresh["researchTopics"] = after
                return True

            committed = commit_state_update(apply_topic_remove, fallback_state=state)
            print(json.dumps(public_status_payload(committed), ensure_ascii=False))
            return 0

        if args.cmd == "manual-add":
            data = _read_stdin_json()
            title = neutralize_markup(data.get("title") or "", 180)
            if not title:
                raise ValueError("Title is required")
            due = parse_iso_date(data.get("dueDate") or "")
            if not due:
                raise ValueError("Due date must be YYYY-MM-DD")
            kind = str(data.get("kind") or "loan").lower()
            if kind not in ("loan", "pickup", "hold"):
                kind = "loan"
            fmt = neutralize_markup(data.get("format") or "Physical", 32)
            lib_name = neutralize_markup(data.get("libraryName") or "Libby / Local", 60)
            item = {
                "id": f"manual:{uuid.uuid4().hex[:12]}",
                "title": title,
                "author": neutralize_markup(data.get("author") or "", 100),
                "library": neutralize_markup(data.get("library") or "manual", 32),
                "libraryName": lib_name,
                "dueDate": due,
                "expiryDate": due if kind == "pickup" else "",
                "kind": kind,
                "status": "READY_FOR_PICKUP" if kind == "pickup" else ("NOT_YET_AVAILABLE" if kind == "hold" else "CHECKED_OUT"),
                "format": fmt,
                "url": "https://libbyapp.com/shelf/loans" if "libby" in fmt.lower() else "",
            }

            def apply_manual_add(fresh: dict) -> None:
                items = fresh.setdefault("manualItems", [])
                if len(items) >= MAX_ITEMS:
                    items.pop(0)
                items.append(item)
                dispatch_notifications(fresh)

            committed = commit_state_update(apply_manual_add, fallback_state=state)
            print(
                json.dumps(
                    public_status_payload(committed, {"actionMessage": f"Tracked {title}", "actionOk": True}),
                    ensure_ascii=False,
                )
            )
            return 0

        if args.cmd == "manual-remove":
            def apply_manual_remove(fresh: dict) -> bool:
                before = fresh.get("manualItems") or []
                after = [m for m in before if m.get("id") != args.id]
                if len(after) == len(before):
                    return False
                fresh["manualItems"] = after
                return True

            committed = commit_state_update(apply_manual_remove, fallback_state=state)
            print(json.dumps(public_status_payload(committed), ensure_ascii=False))
            return 0

        if args.cmd == "manual-bump":
            days = max(1, min(90, int(args.days or 14)))
            bumped_msg = ""

            def apply_manual_bump(fresh: dict) -> None:
                nonlocal bumped_msg
                target_item = None
                for item in fresh.get("manualItems") or []:
                    if item.get("id") == args.id:
                        target_item = item
                        break
                if not target_item:
                    raise ValueError("Tracked item not found")
                cur_iso = parse_iso_date(target_item.get("dueDate") or target_item.get("expiryDate") or "")
                base_dt = date.fromisoformat(cur_iso) if cur_iso else today_local()
                if base_dt < today_local():
                    base_dt = today_local()
                next_iso = (base_dt + timedelta(days=days)).isoformat()
                target_item["dueDate"] = next_iso
                if str(target_item.get("kind") or "").lower() == "pickup":
                    target_item["expiryDate"] = next_iso
                bumped_msg = f"Extended {neutralize_markup(target_item.get('title') or 'item', 60)} to {next_iso}"

            committed = commit_state_update(apply_manual_bump, fallback_state=state)
            print(json.dumps(public_status_payload(committed, {"actionMessage": bumped_msg, "actionOk": True}), ensure_ascii=False))
            return 0

        if args.cmd == "update-prefs":
            data = _read_stdin_json()
            updates: dict[str, object] = {}
            if "goodreadsUser" in data:
                val = str(data["goodreadsUser"] or "").strip()
                updates["goodreadsUser"] = validate_goodreads_user(val) if val else ""
            if "goodreadsRss" in data:
                rss = str(data["goodreadsRss"] or "").strip()
                if rss:
                    safe_rss = validate_https_url(rss, extra_hosts={"www.goodreads.com"})
                    if not urllib.parse.urlsplit(safe_rss).path.startswith("/review/list_rss/"):
                        raise ValueError("RSS URL must point to www.goodreads.com/review/list_rss/...")
                    updates["goodreadsRss"] = safe_rss
                else:
                    updates["goodreadsRss"] = ""
            if "returnWarnDays" in data:
                updates["returnWarnDays"] = max(1, min(14, int(data["returnWarnDays"])))
            if "pickupWarnDays" in data:
                updates["pickupWarnDays"] = max(1, min(14, int(data["pickupWarnDays"])))
            if "syncIntervalMinutes" in data:
                updates["syncIntervalMinutes"] = max(15, min(720, int(data["syncIntervalMinutes"])))
            if "autoSync" in data:
                updates["autoSync"] = bool(data["autoSync"])
            if "notificationsEnabled" in data:
                updates["notificationsEnabled"] = bool(data["notificationsEnabled"])

            def apply_update_prefs(fresh: dict) -> None:
                prefs = fresh.setdefault("prefs", dict(DEFAULT_PREFS))
                prev_user = str(prefs.get("goodreadsUser") or "")
                prev_rss = str(prefs.get("goodreadsRss") or "")
                for k, v in updates.items():
                    prefs[k] = v
                if (
                    str(prefs.get("goodreadsUser") or "") != prev_user
                    or str(prefs.get("goodreadsRss") or "") != prev_rss
                    or (not prefs.get("goodreadsUser") and not prefs.get("goodreadsRss"))
                ):
                    fresh["goodreadsError"] = ""
                    fresh["goodreadsBlockedUntil"] = ""

            committed = commit_state_update(apply_update_prefs, fallback_state=state)
            print(
                json.dumps(
                    public_status_payload(committed, {"actionMessage": "Preferences saved", "actionOk": True}),
                    ensure_ascii=False,
                )
            )
            return 0

    except Exception as exc:
        err_msg = neutralize_markup(exc, 180) or "Operation failed"
        print(json.dumps({"ok": False, "error": err_msg}, ensure_ascii=False))
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
