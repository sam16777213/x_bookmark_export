from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .client import FetchProgress, XBookmarksClient
from .chromium_cookies import CookieExtractionError, extract_x_cookies
from .discovery import (
    BookmarksQueryDescriptor,
    DiscoveryError,
    descriptor_from_json,
    discover_bookmarks_query,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="x-bookmark-export",
        description="Export X bookmarks using a local Chromium browser profile.",
    )
    parser.add_argument("--browser", default="chromium", help="Chromium browser name, e.g. chromium, chrome, edge")
    parser.add_argument("--profile", help="Profile name such as Default or an absolute profile path")
    parser.add_argument(
        "--keyring",
        default="auto",
        choices=("auto", "basic", "gnome", "kwallet"),
        help="Linux cookie decryption backend",
    )
    parser.add_argument("--out", required=True, help="Output path. Use .jsonl for JSON Lines, anything else for JSON.")
    parser.add_argument("--save-template", help="Optional path to save the discovered Bookmarks query descriptor")
    parser.add_argument("--load-template", help="Reuse a previously saved Bookmarks query descriptor")
    parser.add_argument("--max-pages", type=int, help="Stop after this many fetched pages")
    parser.add_argument("--count", type=int, default=20, help="Bookmarks to request per GraphQL page")
    parser.add_argument("--raw-pages-dir", help="Directory to write raw page JSON responses")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    progress = _CliProgressReporter(stream=sys.stderr)

    try:
        cookies = extract_x_cookies(args.browser, profile=args.profile, keyring=args.keyring)
        descriptor = _load_or_discover_descriptor(args)
        if args.save_template:
            Path(args.save_template).write_text(
                json.dumps(descriptor.to_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        client = XBookmarksClient(descriptor, cookies, count=args.count)
        result = client.fetch_all(
            max_pages=args.max_pages,
            raw_pages_dir=Path(args.raw_pages_dir) if args.raw_pages_dir else None,
            progress_callback=progress.update,
        )
        progress.finish()
        _write_output(Path(args.out), result)
    except (CookieExtractionError, DiscoveryError, RuntimeError) as exc:
        progress.finish()
        parser.exit(status=1, message=f"error: {exc}\n")


def _write_output(path: Path, result: dict) -> None:
    if path.suffix.lower() == ".jsonl":
        with path.open("w", encoding="utf-8") as handle:
            for record in result["records"]:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")


def _load_or_discover_descriptor(args: argparse.Namespace) -> BookmarksQueryDescriptor:
    if args.load_template:
        data = json.loads(Path(args.load_template).read_text(encoding="utf-8"))
        return descriptor_from_json(data)
    return discover_bookmarks_query(args.browser, args.profile)


class _CliProgressReporter:
    def __init__(self, *, stream: object) -> None:
        self.stream = stream
        self.is_tty = bool(getattr(stream, "isatty", lambda: False)())
        self._last_was_inline = False

    def update(self, progress: FetchProgress) -> None:
        if progress.total_records:
            percent = min(progress.fetched_records / progress.total_records, 1.0)
            width = 30
            filled = min(int(width * percent), width)
            bar = "#" * filled + "-" * (width - filled)
            message = (
                f"[{bar}] {percent * 100:5.1f}% "
                f"{progress.fetched_records}/{progress.total_records} bookmarks "
                f"(page {progress.page_number}, +{progress.page_records})"
            )
        else:
            message = (
                f"Fetched {progress.fetched_records} bookmarks "
                f"across {progress.page_number} page(s)"
            )

        self._write(message)

    def finish(self) -> None:
        if self._last_was_inline:
            self.stream.write("\n")
            self.stream.flush()
            self._last_was_inline = False

    def _write(self, message: str) -> None:
        if self.is_tty:
            self.stream.write(f"\r{message}")
            self.stream.flush()
            self._last_was_inline = True
            return

        self.stream.write(f"{message}\n")
        self.stream.flush()
