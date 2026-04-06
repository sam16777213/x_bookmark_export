from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .chromium_cookies import BrowserCookie
from .discovery import BookmarksQueryDescriptor, discover_bearer_token
from .x_session import csrf_token, httpx_cookies

try:
    import httpx
except ImportError:  # pragma: no cover - handled at runtime
    httpx = None


@dataclass(frozen=True)
class BookmarkRecord:
    tweet_id: str | None
    entry_id: str | None
    sort_index: str | None
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tweet_id": self.tweet_id,
            "entry_id": self.entry_id,
            "sort_index": self.sort_index,
            "payload": self.payload,
        }


@dataclass(frozen=True)
class FetchProgress:
    page_number: int
    page_records: int
    fetched_records: int
    unique_records: int
    total_records: int | None
    cursor_used: str | None
    next_cursor: str | None


class XBookmarksClient:
    def __init__(
        self,
        descriptor: BookmarksQueryDescriptor,
        cookies: list[BrowserCookie],
        *,
        bearer_token: str | None = None,
        count: int = 20,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.descriptor = descriptor
        self.cookies = cookies
        self.timeout_seconds = timeout_seconds
        self.csrf = csrf_token(cookies)
        self.count = count
        self.bearer_token = bearer_token or discover_bearer_token(cookies)

    def fetch_all(
        self,
        *,
        max_pages: int | None = None,
        raw_pages_dir: Path | None = None,
        progress_callback: Callable[[FetchProgress], None] | None = None,
    ) -> dict[str, Any]:
        if httpx is None:
            raise RuntimeError("httpx is required. Install the project dependencies first.")

        output_records: list[BookmarkRecord] = []
        pages: list[dict[str, Any]] = []
        seen_tweet_ids: set[str] = set()
        cursor: str | None = None
        seen_cursors: set[str] = set()
        page_count = 0
        fetched_records = 0
        total_records: int | None = None

        headers = {
            "authorization": f"Bearer {self.bearer_token}",
            "x-csrf-token": self.csrf,
            "x-twitter-active-user": "yes",
            "x-twitter-auth-type": "OAuth2Session",
            "x-twitter-client-language": "en",
            "accept": "application/json, text/plain, */*",
            "referer": "https://x.com/i/bookmarks",
            "user-agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
            ),
        }
        with httpx.Client(
            cookies=httpx_cookies(self.cookies),
            headers=headers,
            follow_redirects=True,
            timeout=self.timeout_seconds,
        ) as client:
            while True:
                page_count += 1
                response = client.get(
                    self._page_url(),
                    params=self._page_params(cursor),
                )
                response.raise_for_status()
                payload = response.json()
                if payload.get("errors"):
                    raise RuntimeError(f"X GraphQL returned errors: {payload['errors']}")
                next_cursor = _find_bottom_cursor(payload)
                discovered_total = _find_total_records(payload)
                if discovered_total is not None:
                    total_records = max(total_records or 0, discovered_total)
                page_records = []
                for entry in _find_tweet_entries(payload):
                    record = _record_from_entry(entry)
                    page_records.append(record)
                    if record.tweet_id and record.tweet_id in seen_tweet_ids:
                        continue
                    if record.tweet_id:
                        seen_tweet_ids.add(record.tweet_id)
                    output_records.append(record)
                fetched_records += len(page_records)

                pages.append(
                    {
                        "page_number": page_count,
                        "cursor_used": cursor,
                        "next_cursor": next_cursor,
                        "bookmark_count": len(page_records),
                        "fetched_records": fetched_records,
                        "total_records": total_records,
                    }
                )

                if progress_callback is not None:
                    progress_callback(
                        FetchProgress(
                            page_number=page_count,
                            page_records=len(page_records),
                            fetched_records=fetched_records,
                            unique_records=len(output_records),
                            total_records=total_records,
                            cursor_used=cursor,
                            next_cursor=next_cursor,
                        )
                    )

                if raw_pages_dir is not None:
                    raw_pages_dir.mkdir(parents=True, exist_ok=True)
                    raw_path = raw_pages_dir / f"page_{page_count:04d}.json"
                    raw_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

                if max_pages and page_count >= max_pages:
                    break
                if not next_cursor or next_cursor in seen_cursors:
                    break
                seen_cursors.add(next_cursor)
                cursor = next_cursor

        return {
            "records": [record.to_dict() for record in output_records],
            "pages": pages,
            "pagination": {
                "page_count": page_count,
                "fetched_records": fetched_records,
                "total_records": total_records,
            },
            "query": self.descriptor.to_dict(),
        }

    def _page_url(self) -> str:
        return f"https://x.com/i/api/graphql/{self.descriptor.query_id}/{self.descriptor.operation_name}"

    def _page_params(self, cursor: str | None) -> dict[str, str]:
        variables: dict[str, Any] = {
            "count": self.count,
            "includePromotedContent": True,
        }
        if cursor:
            variables["cursor"] = cursor
        return {
            "variables": json.dumps(variables, separators=(",", ":")),
            "features": json.dumps(
                {name: True for name in self.descriptor.feature_switches},
                separators=(",", ":"),
            ),
            "fieldToggles": json.dumps(
                {name: True for name in self.descriptor.field_toggles},
                separators=(",", ":"),
            ),
        }


def _find_bottom_cursor(node: Any) -> str | None:
    if isinstance(node, dict):
        cursor_type = node.get("cursorType") or node.get("cursor_type")
        value = node.get("value")
        if cursor_type == "Bottom" and isinstance(value, str):
            return value
        for child in node.values():
            found = _find_bottom_cursor(child)
            if found:
                return found
    elif isinstance(node, list):
        for child in node:
            found = _find_bottom_cursor(child)
            if found:
                return found
    return None


def _find_total_records(node: Any) -> int | None:
    if not isinstance(node, dict):
        return None

    data = node.get("data")
    if isinstance(data, dict):
        for key in ("bookmark_timeline_v2", "bookmarkTimelineV2"):
            subtree = data.get(key)
            if subtree is not None:
                found = _search_total_records(subtree, (key,))
                if found is not None:
                    return found

    return _search_total_records(node, ())


def _find_tweet_entries(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen_entry_ids: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            entry_id = value.get("entryId") or value.get("entry_id")
            if isinstance(entry_id, str) and _looks_like_tweet_entry(value):
                key = str(entry_id or id(value))
                if key not in seen_entry_ids:
                    seen_entry_ids.add(key)
                    found.append(value)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(node)
    return found


def _search_total_records(node: Any, path: tuple[str, ...]) -> int | None:
    if isinstance(node, dict):
        if _should_skip_total_record_search(path, node):
            return None

        for key in (
            "total_count",
            "totalCount",
            "bookmark_count",
            "bookmarkCount",
            "bookmarks_count",
            "bookmarksCount",
            "total_bookmarks",
            "totalBookmarks",
            "results_count",
            "resultsCount",
            "entries_count",
            "entriesCount",
            "count",
        ):
            if key not in node or not _looks_like_total_record_key(path, key, node):
                continue
            parsed = _parse_non_negative_int(node[key])
            if parsed is not None:
                return parsed

        for child_key, child in node.items():
            found = _search_total_records(child, path + (str(child_key),))
            if found is not None:
                return found
    elif isinstance(node, list):
        for index, child in enumerate(node):
            found = _search_total_records(child, path + (str(index),))
            if found is not None:
                return found
    return None


def _looks_like_total_record_key(path: tuple[str, ...], key: str, node: dict[str, Any]) -> bool:
    path_parts = tuple(part.lower() for part in path)
    key_lower = key.lower()
    has_bookmark_context = any("bookmark" in part for part in path_parts)
    has_pagination_context = any(
        part in {"pagination", "pageinfo", "page_info", "metadata", "summary", "timeline"}
        for part in path_parts
    )

    if "bookmark" in key_lower:
        return True
    if key_lower in {
        "total_count",
        "totalcount",
        "total_bookmarks",
        "totalbookmarks",
        "results_count",
        "resultscount",
        "entries_count",
        "entriescount",
    }:
        return True
    if key_lower == "count":
        return has_bookmark_context and has_pagination_context and "state" not in node
    return False


def _should_skip_total_record_search(path: tuple[str, ...], node: dict[str, Any]) -> bool:
    path_parts = {part.lower() for part in path}
    if path_parts & {
        "tweet_results",
        "user_results",
        "legacy",
        "views",
        "quoted_status_result",
        "retweeted_status_result",
    }:
        return True

    typename = node.get("__typename")
    return typename in {"Tweet", "TweetWithVisibilityResults", "User", "UserUnavailable"}


def _parse_non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _looks_like_tweet_entry(value: dict[str, Any]) -> bool:
    entry_id = value.get("entryId") or value.get("entry_id")
    if not isinstance(entry_id, str):
        return False
    if "tweet" in entry_id:
        return True
    return _find_tweet_result(value) is not None


def _record_from_entry(entry: dict[str, Any]) -> BookmarkRecord:
    result = _find_tweet_result(entry)
    tweet_id = _tweet_id(result) or _tweet_id(entry)
    entry_id = entry.get("entryId") or entry.get("entry_id")
    sort_index = entry.get("sortIndex") or entry.get("sort_index")
    return BookmarkRecord(
        tweet_id=tweet_id,
        entry_id=entry_id if isinstance(entry_id, str) else None,
        sort_index=sort_index if isinstance(sort_index, str) else None,
        payload=result if isinstance(result, dict) else entry,
    )


def _tweet_id(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    rest_id = value.get("rest_id")
    if isinstance(rest_id, str):
        return rest_id
    legacy = value.get("legacy")
    if isinstance(legacy, dict):
        id_str = legacy.get("id_str")
        if isinstance(id_str, str):
            return id_str
    for child in value.values():
        found = _tweet_id(child)
        if found:
            return found
    return None


def _find_tweet_result(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        tweet_results = value.get("tweet_results")
        if isinstance(tweet_results, dict):
            result = tweet_results.get("result")
            if isinstance(result, dict):
                return result
        typename = value.get("__typename")
        if typename in {"Tweet", "TweetWithVisibilityResults"}:
            return value
        for child in value.values():
            found = _find_tweet_result(child)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_tweet_result(child)
            if found is not None:
                return found
    return None
