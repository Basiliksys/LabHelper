import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from labdefense.config import APP_VERSION, GITHUB_REPO


@dataclass
class ReleaseInfo:
    version: str
    tag: str
    html_url: str
    exe_url: str
    exe_size: int = 0


def parse_version(version_str: str) -> tuple[int, ...]:
    """Parses a version tag like 'v1.2.3' or '1.1.1' into a tuple of ints."""
    cleaned = (version_str or "").strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Returns True if latest > current using zero-padded version tuples."""
    a = parse_version(latest)
    b = parse_version(current)
    max_len = max(len(a), len(b))
    a_pad = a + (0,) * (max_len - len(a))
    b_pad = b + (0,) * (max_len - len(b))
    return a_pad > b_pad


def _build_ssl_context() -> ssl.SSLContext:
    """Returns an SSL context using certifi CA bundle when available (critical for frozen PyInstaller builds)."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def check_for_update(
    current_version: str = APP_VERSION,
    repo: str = GITHUB_REPO,
    timeout: float = 10.0,
    platform: Optional[str] = None,
) -> Optional[ReleaseInfo]:
    """Checks GitHub Releases API for a newer version; returns ReleaseInfo or None."""
    target_platform = platform if platform is not None else sys.platform
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"LabDefense/{current_version}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"[Updater] Update check failed: {e}")
        return None

    tag = (data.get("tag_name") or "").strip()
    if not tag or not is_newer_version(tag, current_version):
        return None

    html_url = (data.get("html_url") or f"https://github.com/{repo}/releases/latest").strip()
    exe_url = ""
    exe_size = 0
    assets = data.get("assets") or []
    if target_platform == "darwin":
        for asset in assets:
            name = (asset.get("name") or "").lower()
            if name.endswith(".dmg"):
                exe_url = asset.get("browser_download_url") or ""
                exe_size = int(asset.get("size") or 0)
                if "arm64" in name or "macos" in name:
                    break
        if not exe_url:
            for asset in assets:
                name = (asset.get("name") or "").lower()
                if name.endswith(".zip") and ("macos" in name or "darwin" in name):
                    exe_url = asset.get("browser_download_url") or ""
                    exe_size = int(asset.get("size") or 0)
                    break
    else:
        for asset in assets:
            name = (asset.get("name") or "").lower()
            if name == "labdefense.exe":
                exe_url = asset.get("browser_download_url") or ""
                exe_size = int(asset.get("size") or 0)
                break
        if not exe_url:
            for asset in assets:
                name = (asset.get("name") or "").lower()
                if name.endswith(".exe"):
                    exe_url = asset.get("browser_download_url") or ""
                    exe_size = int(asset.get("size") or 0)
                    break

    return ReleaseInfo(
        version=tag.lstrip("vV"),
        tag=tag,
        html_url=html_url,
        exe_url=exe_url,
        exe_size=exe_size,
    )


def download_update(
    release: ReleaseInfo,
    dest_path: Path,
    on_progress: Optional[Callable[[int], None]] = None,
    timeout: float = 60.0,
) -> Path:
    """Downloads release.exe_url to dest_path and validates it is a Windows PE ('MZ') binary."""
    if not release.exe_url:
        raise ValueError("У релізі відсутній .exe файл для завантаження.")

    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        release.exe_url,
        headers={"User-Agent": f"LabDefense/{APP_VERSION}"},
    )
    downloaded = 0
    total = int(release.exe_size or 0)
    last_pct = -1

    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            if total <= 0:
                hdr_len = resp.headers.get("Content-Length") if hasattr(resp, "headers") else None
                if hdr_len and str(hdr_len).isdigit():
                    total = int(hdr_len)
            with open(dest, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)
                    if on_progress and total > 0:
                        pct = min(100, int(downloaded * 100 / total))
                        if pct != last_pct:
                            last_pct = pct
                            on_progress(pct)
        if not dest.exists() or dest.stat().st_size < 2:
            raise ValueError("Завантажений файл порожній.")
        with open(dest, "rb") as f:
            magic = f.read(2)
        if magic != b"MZ":
            raise ValueError("Завантажений файл не є валідним виконуваним файлом Windows (.exe).")
        if on_progress and last_pct < 100:
            on_progress(100)
        return dest
    except Exception:
        try:
            if dest.exists():
                dest.unlink()
        except Exception:
            pass
        raise


def apply_windows_exe_update(
    new_exe_path: Path,
    current_exe_path: Optional[Path] = None,
    pid: Optional[int] = None,
) -> bool:
    """Launches a detached helper batch script to replace the running exe and restart it."""
    target_exe = Path(current_exe_path) if current_exe_path is not None else Path(sys.executable)
    if current_exe_path is None and not getattr(sys, "frozen", False):
        return False

    proc_pid = int(pid if pid is not None else os.getpid())
    new_exe = Path(new_exe_path).resolve()
    target_exe = target_exe.resolve()

    bat_path = Path(tempfile.gettempdir()) / f"labdefense_update_{proc_pid}.bat"
    script = (
        "@echo off\r\n"
        "chcp 65001 >NUL\r\n"
        "setlocal\r\n"
        "for /L %%i in (1,1,30) do (\r\n"
        "    ping -n 2 127.0.0.1 >NUL\r\n"
        f'    move /Y "{new_exe}" "{target_exe}" >NUL 2>&1\r\n'
        "    if not errorlevel 1 goto launch\r\n"
        ")\r\n"
        ":launch\r\n"
        f'start "" "{target_exe}"\r\n'
        'del "%~f0"\r\n'
    )
    bat_path.write_text(script, encoding="utf-8")

    clean_env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI_", "_MEIPASS"))}
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(
        ["cmd", "/c", str(bat_path)],
        creationflags=creation_flags,
        env=clean_env,
        close_fds=True,
    )
    return True
