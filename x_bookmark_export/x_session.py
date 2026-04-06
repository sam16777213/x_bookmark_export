from __future__ import annotations

from .chromium_cookies import BrowserCookie

try:
    import httpx
except ImportError:  # pragma: no cover - handled at runtime
    httpx = None


def csrf_token(cookies: list[BrowserCookie]) -> str:
    for cookie in cookies:
        if cookie.name == "ct0":
            return cookie.value
    raise RuntimeError("ct0 cookie was not found in the extracted browser cookies")


def auth_cookie(cookies: list[BrowserCookie]) -> str:
    for cookie in cookies:
        if cookie.name == "auth_token":
            return cookie.value
    raise RuntimeError("auth_token cookie was not found in the extracted browser cookies")


def httpx_cookies(cookies: list[BrowserCookie]) -> "httpx.Cookies":
    if httpx is None:
        raise RuntimeError("httpx is required. Install the project dependencies first.")
    jar = httpx.Cookies()
    for cookie in cookies:
        jar.set(
            cookie.name,
            cookie.value,
            domain=cookie.domain,
            path=cookie.path,
        )
    return jar
