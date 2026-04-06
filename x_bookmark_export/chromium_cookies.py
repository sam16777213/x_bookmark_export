from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import hashlib
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .browser_paths import BrowserSettings, chromium_browser_settings, resolve_profile_path

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # pragma: no cover - handled at runtime
    Cipher = None
    AESGCM = None

try:
    import secretstorage
except ImportError:  # pragma: no cover - handled at runtime
    secretstorage = None


_X_DOMAINS = ("x.com", ".x.com", "twitter.com", ".twitter.com")
_CHROME_EPOCH_OFFSET = 11_644_473_600


@dataclass(frozen=True)
class BrowserCookie:
    domain: str
    name: str
    value: str
    path: str
    secure: bool
    expires: int | None
    http_only: bool = False


class CookieExtractionError(RuntimeError):
    pass


def extract_x_cookies(
    browser_name: str,
    profile: str | None = None,
    keyring: str | None = None,
) -> list[BrowserCookie]:
    settings = chromium_browser_settings(browser_name)
    search_root = resolve_profile_path(settings, profile)
    cookies_db = _find_newest_file(search_root, "Cookies")
    if cookies_db is None:
        raise CookieExtractionError(f"Could not find Chromium Cookies DB under {search_root}")

    with tempfile.TemporaryDirectory(prefix="x_bookmark_export_") as tmpdir:
        cursor = _open_database_copy(cookies_db, Path(tmpdir))
        try:
            meta_version = int(cursor.execute('SELECT value FROM meta WHERE key = "version"').fetchone()[0])
            decryptor = _cookie_decryptor(settings, keyring=keyring, meta_version=meta_version)
            columns = _cookie_columns(cursor)
            secure_column = "is_secure" if "is_secure" in columns else "secure" if "secure" in columns else "0"
            http_only_column = (
                "is_httponly" if "is_httponly" in columns else "httponly" if "httponly" in columns else "0"
            )
            query = (
                "SELECT host_key, name, value, encrypted_value, path, expires_utc, "
                f"{secure_column}, {http_only_column} "
                "FROM cookies"
            )
            cursor.execute(query)
            cookies: list[BrowserCookie] = []
            for row in cursor.fetchall():
                cookie = _decode_cookie_row(row, decryptor)
                if cookie and _is_x_domain(cookie.domain):
                    cookies.append(cookie)
            if not cookies:
                raise CookieExtractionError("No X/Twitter cookies could be extracted from the browser profile")
            return cookies
        finally:
            cursor.connection.close()


def _cookie_decryptor(
    settings: BrowserSettings,
    *,
    keyring: str | None,
    meta_version: int,
) -> "_BaseCookieDecryptor":
    system = platform.system().lower()
    if system == "windows":
        return _WindowsCookieDecryptor(settings.user_data_dir, meta_version=meta_version)
    if system == "darwin":
        return _MacCookieDecryptor(settings.keyring_name, meta_version=meta_version)
    return _LinuxCookieDecryptor(settings.keyring_name, keyring=keyring, meta_version=meta_version)


def _decode_cookie_row(row: tuple, decryptor: "_BaseCookieDecryptor") -> BrowserCookie | None:
    host_key, name, value, encrypted_value, path, expires_utc, secure, http_only = row
    host_key = _decode_text(host_key)
    name = _decode_text(name)
    value = _decode_text(value)
    path = _decode_text(path)

    if not value and encrypted_value:
        value = decryptor.decrypt(encrypted_value)
        if value is None:
            return None

    expires = _chrome_time_to_unix(expires_utc)
    return BrowserCookie(
        domain=host_key,
        name=name,
        value=value,
        path=path or "/",
        secure=bool(secure),
        expires=expires,
        http_only=bool(http_only),
    )


def _decode_text(value: str | bytes) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else value


def _is_x_domain(domain: str) -> bool:
    lowered = domain.lower()
    return lowered.endswith("x.com") or lowered.endswith("twitter.com")


def _cookie_columns(cursor: sqlite3.Cursor) -> set[str]:
    rows = cursor.execute("PRAGMA table_info(cookies)").fetchall()
    names: set[str] = set()
    for row in rows:
        value = row[1]
        if isinstance(value, bytes):
            names.add(value.decode("utf-8"))
        else:
            names.add(str(value))
    return names


def _open_database_copy(database_path: Path, tmpdir: Path) -> sqlite3.Cursor:
    copy_path = tmpdir / "cookies.sqlite"
    shutil.copy2(database_path, copy_path)
    connection = sqlite3.connect(copy_path)
    connection.text_factory = bytes
    return connection.cursor()


def _find_newest_file(root: Path, filename: str) -> Path | None:
    if root.is_file():
        return root if root.name == filename else None
    matches: list[Path] = []
    for current_root, _, files in os.walk(root):
        if filename in files:
            matches.append(Path(current_root) / filename)
    if not matches:
        return None
    return max(matches, key=lambda path: path.stat().st_mtime)


def _chrome_time_to_unix(value: int | bytes | None) -> int | None:
    if value in (None, 0, b"0", "0"):
        return None
    raw = int(value)
    return max(0, (raw // 1_000_000) - _CHROME_EPOCH_OFFSET)


class _BaseCookieDecryptor:
    def __init__(self, *, meta_version: int) -> None:
        self.meta_version = meta_version

    def decrypt(self, encrypted_value: bytes) -> str | None:
        raise NotImplementedError

    def _strip_hash_prefix(self, plaintext: bytes) -> bytes:
        return plaintext[32:] if self.meta_version >= 24 else plaintext


class _LinuxCookieDecryptor(_BaseCookieDecryptor):
    def __init__(self, keyring_name: str, *, keyring: str | None, meta_version: int) -> None:
        super().__init__(meta_version=meta_version)
        self.keyring_name = keyring_name
        self.keyring = (keyring or "auto").lower()
        self.v10_key = _pbkdf2_key(b"peanuts", 1)
        self.empty_key = _pbkdf2_key(b"", 1)
        password = _linux_keyring_password(keyring_name, self.keyring)
        self.v11_key = _pbkdf2_key(password, 1) if password is not None else None

    def decrypt(self, encrypted_value: bytes) -> str | None:
        _require_crypto()
        version = encrypted_value[:3]
        ciphertext = encrypted_value[3:]

        keys: Iterable[bytes]
        if version == b"v10":
            keys = (self.v10_key, self.empty_key)
        elif version == b"v11":
            if self.v11_key is None:
                return None
            keys = (self.v11_key, self.empty_key)
        else:
            return None

        for key in keys:
            plaintext = _decrypt_aes_cbc(ciphertext, key)
            if plaintext is None:
                continue
            try:
                return self._strip_hash_prefix(plaintext).decode("utf-8")
            except UnicodeDecodeError:
                continue
        return None


class _MacCookieDecryptor(_BaseCookieDecryptor):
    def __init__(self, keyring_name: str, *, meta_version: int) -> None:
        super().__init__(meta_version=meta_version)
        password = _mac_keychain_password(keyring_name)
        self.v10_key = _pbkdf2_key(password, 1003) if password is not None else None

    def decrypt(self, encrypted_value: bytes) -> str | None:
        _require_crypto()
        if not encrypted_value.startswith(b"v10") or self.v10_key is None:
            return None
        plaintext = _decrypt_aes_cbc(encrypted_value[3:], self.v10_key)
        if plaintext is None:
            return None
        try:
            return self._strip_hash_prefix(plaintext).decode("utf-8")
        except UnicodeDecodeError:
            return None


class _WindowsCookieDecryptor(_BaseCookieDecryptor):
    def __init__(self, browser_root: Path, *, meta_version: int) -> None:
        super().__init__(meta_version=meta_version)
        self.master_key = _windows_master_key(browser_root)

    def decrypt(self, encrypted_value: bytes) -> str | None:
        _require_crypto()
        if encrypted_value.startswith((b"v10", b"v11")) and self.master_key is not None:
            nonce = encrypted_value[3:15]
            ciphertext = encrypted_value[15:-16]
            tag = encrypted_value[-16:]
            try:
                plaintext = AESGCM(self.master_key).decrypt(nonce, ciphertext + tag, None)
            except Exception:
                return None
            try:
                return self._strip_hash_prefix(plaintext).decode("utf-8")
            except UnicodeDecodeError:
                return None

        plaintext = _decrypt_windows_dpapi(encrypted_value)
        if plaintext is None:
            return None
        try:
            return plaintext.decode("utf-8")
        except UnicodeDecodeError:
            return None


def _require_crypto() -> None:
    if Cipher is None or AESGCM is None:
        raise CookieExtractionError(
            "cryptography is required for Chromium cookie decryption. Install the project dependencies first."
        )


def _pbkdf2_key(password: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha1", password, b"saltysalt", iterations, 16)


def _decrypt_aes_cbc(ciphertext: bytes, key: bytes) -> bytes | None:
    cipher = Cipher(algorithms.AES(key), modes.CBC(b" " * 16))
    decryptor = cipher.decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    return _unpad_pkcs7(padded)


def _unpad_pkcs7(data: bytes) -> bytes | None:
    if not data:
        return None
    pad = data[-1]
    if pad < 1 or pad > 16:
        return None
    if data[-pad:] != bytes([pad]) * pad:
        return None
    return data[:-pad]


def _linux_keyring_password(keyring_name: str, requested_backend: str) -> bytes | None:
    backend = _choose_linux_keyring(requested_backend)
    if backend == "basic":
        return None
    if backend == "gnome":
        return _gnome_keyring_password(keyring_name)
    if backend == "kwallet":
        return _kwallet_password(keyring_name)
    return _gnome_keyring_password(keyring_name) or _kwallet_password(keyring_name)


def _choose_linux_keyring(requested_backend: str) -> str:
    if requested_backend in {"basic", "gnome", "kwallet"}:
        return requested_backend
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if "kde" in desktop:
        return "kwallet"
    if "gnome" in desktop or "unity" in desktop:
        return "gnome"
    return "auto"


def _gnome_keyring_password(keyring_name: str) -> bytes | None:
    if secretstorage is None:
        return None
    try:
        connection = secretstorage.dbus_init()
        preferred_applications = _libsecret_application_names(keyring_name)
        fallback_matches = []
        for collection in secretstorage.get_all_collections(connection):
            for item in collection.get_all_items():
                attrs = item.get_attributes()
                schema = attrs.get("xdg:schema")
                application = attrs.get("application", "").lower()
                if schema in {
                    "chrome_libsecret_os_crypt_password",
                    "chrome_libsecret_os_crypt_password_v2",
                } and application in preferred_applications:
                    return item.get_secret()
                if item.get_label() == f"{keyring_name} Safe Storage":
                    fallback_matches.append(item)
        for item in fallback_matches:
            return item.get_secret()
    except Exception:
        return None
    return None


def _libsecret_application_names(keyring_name: str) -> set[str]:
    normalized = keyring_name.strip().lower()
    mapping = {
        "brave": {"brave", "brave-browser"},
        "chrome": {"chrome", "google-chrome"},
        "chromium": {"chromium"},
        "microsoft edge": {"microsoft-edge", "edge"},
        "opera": {"opera"},
        "vivaldi": {"vivaldi"},
        "whale": {"whale", "naver-whale"},
    }
    return mapping.get(normalized, {normalized})


def _kwallet_password(keyring_name: str) -> bytes | None:
    if shutil.which("kwallet-query") is None:
        return None
    wallets = ("kdewallet", "kdewallet5", "kdewallet6")
    for wallet in wallets:
        process = subprocess.run(
            [
                "kwallet-query",
                "--read-password",
                f"{keyring_name} Safe Storage",
                "--folder",
                f"{keyring_name} Keys",
                wallet,
            ],
            capture_output=True,
            check=False,
        )
        if process.returncode == 0 and process.stdout and not process.stdout.lower().startswith(b"failed to read"):
            return process.stdout.rstrip(b"\n")
    return None


def _mac_keychain_password(keyring_name: str) -> bytes | None:
    process = subprocess.run(
        [
            "security",
            "find-generic-password",
            "-w",
            "-a",
            keyring_name,
            "-s",
            f"{keyring_name} Safe Storage",
        ],
        capture_output=True,
        check=False,
    )
    if process.returncode != 0:
        return None
    return process.stdout.rstrip(b"\n")


def _windows_master_key(browser_root: Path) -> bytes | None:
    local_state = _find_newest_file(browser_root, "Local State")
    if local_state is None:
        return None
    data = json.loads(local_state.read_text(encoding="utf-8"))
    encrypted_key = data.get("os_crypt", {}).get("encrypted_key")
    if not encrypted_key:
        return None
    raw = base64.b64decode(encrypted_key)
    if raw.startswith(b"DPAPI"):
        raw = raw[5:]
    return _decrypt_windows_dpapi(raw)


def _decrypt_windows_dpapi(ciphertext: bytes) -> bytes | None:
    if platform.system().lower() != "windows":
        return None

    class DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    buffer = ctypes.create_string_buffer(ciphertext)
    blob_in = DataBlob(ctypes.sizeof(buffer), buffer)
    blob_out = DataBlob()

    result = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(blob_out),
    )
    if not result:
        return None

    value = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    return value
