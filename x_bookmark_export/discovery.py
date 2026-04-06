from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .browser_paths import chromium_browser_settings, resolve_profile_path
from .chromium_cookies import BrowserCookie
from .x_session import csrf_token, httpx_cookies

try:
    import httpx
except ImportError:  # pragma: no cover - handled at runtime
    httpx = None


_BOOKMARKS_DESCRIPTOR_RE = re.compile(
    r'queryId:"(?P<query_id>[^"]+)",'
    r'operationName:"(?P<operation_name>Bookmarks)",'
    r'operationType:"query",'
    r'metadata:\{featureSwitches:\[(?P<feature_switches>.*?)\],fieldToggles:\[(?P<field_toggles>.*?)\]\}',
)
_TOKEN_RE = re.compile(r"AAAAA[A-Za-z0-9%_-]{30,}")
_MAIN_BUNDLE_RE = re.compile(r'https://abs\.twimg\.com/responsive-web/client-web/main\.[^"\']+\.js')


@dataclass(frozen=True)
class BookmarksQueryDescriptor:
    query_id: str
    operation_name: str
    feature_switches: list[str]
    field_toggles: list[str]
    source_path: str | None
    discovered_at: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class DiscoveryError(RuntimeError):
    pass


def discover_bookmarks_query(browser_name: str, profile: str | None = None) -> BookmarksQueryDescriptor:
    settings = chromium_browser_settings(browser_name)
    profile_root = resolve_profile_path(settings, profile)
    candidates = _cache_roots(profile_root)

    found: list[tuple[BookmarksQueryDescriptor, float]] = []
    for root in candidates:
        if not root.exists():
            continue
        for path in _walk_files(root):
            descriptor = _descriptor_from_path(path)
            if descriptor is None:
                continue
            found.append((descriptor, path.stat().st_mtime))

    if not found:
        raise DiscoveryError(
            "Could not find the cached Bookmarks query descriptor in the Chromium profile. "
            "Open https://x.com/i/bookmarks in Chromium once, then retry."
        )

    found.sort(key=lambda item: item[1], reverse=True)
    return found[0][0]


def discover_bearer_token(cookies: list[BrowserCookie]) -> str:
    if httpx is None:
        raise DiscoveryError("httpx is required. Install the project dependencies first.")

    headers = {
        "x-csrf-token": csrf_token(cookies),
        "user-agent": _default_user_agent(),
        "accept-language": "en-US,en;q=0.9",
    }
    with httpx.Client(
        cookies=httpx_cookies(cookies),
        headers=headers,
        follow_redirects=True,
        timeout=30.0,
    ) as client:
        html = client.get("https://x.com/i/bookmarks").text

    main_bundle = _MAIN_BUNDLE_RE.search(html)
    if not main_bundle:
        raise DiscoveryError("Could not locate the X web main bundle URL from the bookmarks page HTML")

    main_js = httpx.get(main_bundle.group(0), timeout=30.0).text
    token = _TOKEN_RE.search(main_js)
    if not token:
        raise DiscoveryError("Could not extract the X web client bearer token from the live main bundle")
    return token.group(0)


def descriptor_from_json(data: dict[str, object]) -> BookmarksQueryDescriptor:
    return BookmarksQueryDescriptor(
        query_id=str(data["query_id"]),
        operation_name=str(data["operation_name"]),
        feature_switches=[str(item) for item in data.get("feature_switches", [])],
        field_toggles=[str(item) for item in data.get("field_toggles", [])],
        source_path=str(data["source_path"]) if data.get("source_path") else None,
        discovered_at=str(data["discovered_at"]),
    )


def _cache_roots(profile_root: Path) -> list[Path]:
    return [
        profile_root / "Service Worker" / "CacheStorage",
        profile_root / "Cache" / "Cache_Data",
        profile_root / "Code Cache",
    ]


def _walk_files(root: Path) -> list[Path]:
    paths: list[Path] = []
    for current_root, _, files in os.walk(root):
        for file in files:
            paths.append(Path(current_root) / file)
    return paths


def _descriptor_from_path(path: Path) -> BookmarksQueryDescriptor | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b'operationName:"Bookmarks"' not in data:
        return None
    try:
        text = data.decode("utf-8", errors="ignore")
    except UnicodeDecodeError:
        return None
    return _parse_descriptor(text, source_path=str(path))


def _parse_descriptor(text: str, *, source_path: str | None) -> BookmarksQueryDescriptor | None:
    match = _BOOKMARKS_DESCRIPTOR_RE.search(text)
    if not match:
        return None
    return BookmarksQueryDescriptor(
        query_id=match.group("query_id"),
        operation_name=match.group("operation_name"),
        feature_switches=_parse_js_string_array(match.group("feature_switches")),
        field_toggles=_parse_js_string_array(match.group("field_toggles")),
        source_path=source_path,
        discovered_at=datetime.now(tz=timezone.utc).isoformat(),
    )


def _parse_js_string_array(value: str) -> list[str]:
    return re.findall(r'"([^"]+)"', value)


def _default_user_agent() -> str:
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
    )
