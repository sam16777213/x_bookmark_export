from __future__ import annotations

import os
import platform
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BrowserSettings:
    name: str
    user_data_dir: Path
    keyring_name: str
    supports_profiles: bool = True
    playwright_channel: str | None = None


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")).expanduser()


def chromium_browser_settings(browser_name: str) -> BrowserSettings:
    browser_name = browser_name.lower()
    system = platform.system().lower()

    if system == "windows":
        local = Path(os.path.expandvars(r"%LOCALAPPDATA%"))
        roaming = Path(os.path.expandvars(r"%APPDATA%"))
        settings = {
            "brave": BrowserSettings("brave", local / "BraveSoftware/Brave-Browser/User Data", "Brave"),
            "chrome": BrowserSettings(
                "chrome",
                local / "Google/Chrome/User Data",
                "Chrome",
                playwright_channel="chrome",
            ),
            "chromium": BrowserSettings("chromium", local / "Chromium/User Data", "Chromium"),
            "edge": BrowserSettings(
                "edge",
                local / "Microsoft/Edge/User Data",
                "Chromium",
                playwright_channel="msedge",
            ),
            "opera": BrowserSettings(
                "opera",
                roaming / "Opera Software/Opera Stable",
                "Chromium",
                supports_profiles=False,
            ),
            "vivaldi": BrowserSettings("vivaldi", local / "Vivaldi/User Data", "Chrome"),
            "whale": BrowserSettings("whale", local / "Naver/Naver Whale/User Data", "Whale"),
        }
    elif system == "darwin":
        root = Path("~/Library/Application Support").expanduser()
        settings = {
            "brave": BrowserSettings("brave", root / "BraveSoftware/Brave-Browser", "Brave"),
            "chrome": BrowserSettings(
                "chrome",
                root / "Google/Chrome",
                "Chrome",
                playwright_channel="chrome",
            ),
            "chromium": BrowserSettings("chromium", root / "Chromium", "Chromium"),
            "edge": BrowserSettings(
                "edge",
                root / "Microsoft Edge",
                "Microsoft Edge",
                playwright_channel="msedge",
            ),
            "opera": BrowserSettings(
                "opera",
                root / "com.operasoftware.Opera",
                "Opera",
                supports_profiles=False,
            ),
            "vivaldi": BrowserSettings("vivaldi", root / "Vivaldi", "Vivaldi"),
            "whale": BrowserSettings("whale", root / "Naver/Whale", "Whale"),
        }
    else:
        root = config_home()
        settings = {
            "brave": BrowserSettings("brave", root / "BraveSoftware/Brave-Browser", "Brave"),
            "chrome": BrowserSettings(
                "chrome",
                root / "google-chrome",
                "Chrome",
                playwright_channel="chrome",
            ),
            "chromium": BrowserSettings("chromium", root / "chromium", "Chromium"),
            "edge": BrowserSettings(
                "edge",
                root / "microsoft-edge",
                "Chromium",
                playwright_channel="msedge",
            ),
            "opera": BrowserSettings(
                "opera",
                root / "opera",
                "Chromium",
                supports_profiles=False,
            ),
            "vivaldi": BrowserSettings("vivaldi", root / "vivaldi", "Chrome"),
            "whale": BrowserSettings("whale", root / "naver-whale", "Whale"),
        }

    try:
        return settings[browser_name]
    except KeyError as exc:
        choices = ", ".join(sorted(settings))
        raise ValueError(f"Unsupported Chromium browser '{browser_name}'. Choices: {choices}") from exc


def resolve_profile_path(settings: BrowserSettings, profile: str | None) -> Path:
    if not profile:
        return settings.user_data_dir

    profile_path = Path(profile).expanduser()
    if profile_path.is_absolute() or os.path.sep in profile or (os.path.altsep and os.path.altsep in profile):
        return profile_path
    if settings.supports_profiles:
        return settings.user_data_dir / profile
    return settings.user_data_dir
