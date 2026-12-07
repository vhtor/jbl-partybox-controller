"""Automatic GitHub update checker and installer for the Windows tray controller."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

REPO_OWNER = "vhtor"
REPO_NAME = "jbl-partybox-controller"
BRANCH = "main"
API_COMMIT_URL = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/commits/{BRANCH}"
ARCHIVE_ZIP_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}/archive/refs/heads/{BRANCH}.zip"


@dataclass
class UpdateInfo:
    available: bool
    local_sha: str | None
    remote_sha: str
    message: str


def _version_file() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "jbl-partybox-controller" / "version.json"


def _read_saved_sha() -> str | None:
    path = _version_file()
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8")).get("sha")
    except Exception:
        pass
    return None


def _save_sha(sha: str) -> None:
    path = _version_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"sha": sha}, indent=2), encoding="utf-8")
    except Exception:
        pass


def get_local_sha(repo_root: Path) -> str | None:
    if (repo_root / ".git").exists():
        try:
            out = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=str(repo_root),
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).strip()
            if out:
                return out
        except Exception:
            pass
    return _read_saved_sha()


def fetch_remote_commit(timeout: float = 8.0) -> tuple[str, str]:
    req = urllib.request.Request(
        API_COMMIT_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "jbl-partybox-controller",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    sha = str(data["sha"])
    msg = str(data.get("commit", {}).get("message", "")).splitlines()[0].strip()
    return sha, msg


def check_for_update(repo_root: Path) -> UpdateInfo:
    remote_sha, msg = fetch_remote_commit()
    local_sha = get_local_sha(repo_root)

    # First run of a ZIP-extracted install: record baseline SHA so future commits trigger updates
    if local_sha is None and not (repo_root / ".git").exists():
        _save_sha(remote_sha)
        return UpdateInfo(available=False, local_sha=remote_sha, remote_sha=remote_sha, message=msg)

    available = bool(local_sha != remote_sha)
    return UpdateInfo(available=available, local_sha=local_sha, remote_sha=remote_sha, message=msg)


def _run_hidden(cmd: list[str], cwd: Path, timeout: int = 120) -> None:
    kwargs = {"cwd": str(cwd), "check": True, "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(cmd, **kwargs)


def _reinstall_deps(repo_root: Path) -> None:
    py = Path(sys.executable)
    if py.name.lower() == "pythonw.exe" and py.with_name("python.exe").exists():
        py = py.with_name("python.exe")
    req_file = repo_root / "windows-tray" / "requirements-windows.txt"
    if req_file.exists():
        _run_hidden([str(py), "-m", "pip", "install", "--quiet", "-r", str(req_file)], cwd=repo_root)
    _run_hidden([str(py), "-m", "pip", "install", "--quiet", "--no-deps", "-e", "."], cwd=repo_root)


def apply_update(repo_root: Path, remote_sha: str) -> None:
    """Update repository files (via git pull or GitHub ZIP download) and refresh dependencies."""
    if (repo_root / ".git").exists() and shutil.which("git"):
        _run_hidden(["git", "pull", "--ff-only", "origin", BRANCH], cwd=repo_root, timeout=60)
    else:
        with tempfile.TemporaryDirectory(prefix="partybox-update-") as tmp:
            tmp_dir = Path(tmp)
            zip_path = tmp_dir / "main.zip"
            req = urllib.request.Request(ARCHIVE_ZIP_URL, headers={"User-Agent": "jbl-partybox-controller"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                zip_path.write_bytes(resp.read())
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(tmp_dir)
            extracted = next(tmp_dir.glob(f"{REPO_NAME}-*"))
            for rel in ("partybox", "windows-tray", "pyproject.toml", "README.md"):
                src = extracted / rel
                dst = repo_root / rel
                if not src.exists():
                    continue
                if src.is_dir():
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                else:
                    shutil.copy2(src, dst)

    _save_sha(remote_sha)
    _reinstall_deps(repo_root)


def relaunch_tray(script_path: Path) -> None:
    py = Path(sys.executable)
    pythonw = py.with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else py
    kwargs = {"cwd": str(script_path.parent.parent)}
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    subprocess.Popen([str(exe), str(script_path)], **kwargs)
