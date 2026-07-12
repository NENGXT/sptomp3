from __future__ import annotations

import argparse
import os
import re
import secrets
import signal
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
RUNTIME_DIR = ROOT_DIR / "data"
PID_PATH = RUNTIME_DIR / "dldl.pid"
LOG_PATH = RUNTIME_DIR / "dldl.log"
TUNNEL_PID_PATH = RUNTIME_DIR / "cloudflared.pid"
TUNNEL_LOG_PATH = RUNTIME_DIR / "cloudflared.log"
SHARE_URL_PATH = RUNTIME_DIR / "share-url.txt"
INVITE_CODE_PATH = RUNTIME_DIR / "invite-code.txt"
URL = "http://127.0.0.1:8001/"


def read_pid(path: Path = PID_PATH) -> int | None:
    try:
        return int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def process_is_running(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def service_responds() -> bool:
    try:
        with urllib.request.urlopen(URL, timeout=1) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def cleanup_runtime_files() -> None:
    for cache_dir in ROOT_DIR.rglob("__pycache__"):
        if ".venv" not in cache_dir.parts and cache_dir.is_dir():
            shutil.rmtree(cache_dir)
    download_dir = ROOT_DIR / "downloads"
    if download_dir.exists():
        for pattern in ("*.part", "*.tmp", "*.cover.*", "*.tags.*"):
            for item in download_dir.glob(pattern):
                if item.is_file():
                    item.unlink(missing_ok=True)

    from backend.storage.identity_cache import TrackIdentityCache

    TrackIdentityCache().purge_expired()


def start_service(open_browser: bool, mode: str = "personal", invite_code: str | None = None) -> int:
    pid = read_pid()
    if process_is_running(pid) and service_responds():
        print(f"DLDL is already running at {URL}")
        if open_browser:
            webbrowser.open(URL)
        return 0
    if service_responds():
        print(f"Another local service is already using {URL}")
        return 1

    cleanup_runtime_files()
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["DLDL_MODE"] = mode
    if invite_code:
        environment["DLDL_INVITE_CODE"] = invite_code
    else:
        environment.pop("DLDL_INVITE_CODE", None)
    with LOG_PATH.open("w", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            [str(ROOT_DIR / ".venv/bin/python"), "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8001"],
            cwd=ROOT_DIR,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    PID_PATH.write_text(str(process.pid), encoding="ascii")
    for _ in range(50):
        if service_responds():
            print(f"DLDL started: {URL}")
            if open_browser:
                webbrowser.open(URL)
            return 0
        if process.poll() is not None:
            break
        time.sleep(0.1)
    PID_PATH.unlink(missing_ok=True)
    print(f"DLDL failed to start. See {LOG_PATH}")
    return 1


def stop_process(pid_path: Path) -> None:
    pid = read_pid(pid_path)
    if not process_is_running(pid):
        pid_path.unlink(missing_ok=True)
        return
    assert pid is not None
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    for _ in range(30):
        if not process_is_running(pid):
            pid_path.unlink(missing_ok=True)
            return
        time.sleep(0.1)
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    pid_path.unlink(missing_ok=True)


def stop_service() -> int:
    stop_process(TUNNEL_PID_PATH)
    SHARE_URL_PATH.unlink(missing_ok=True)
    INVITE_CODE_PATH.unlink(missing_ok=True)
    pid = read_pid()
    if not process_is_running(pid):
        PID_PATH.unlink(missing_ok=True)
        print("DLDL is not running.")
        return 0
    stop_process(PID_PATH)
    print("DLDL stopped.")
    return 0


def start_share(open_browser: bool) -> int:
    cloudflared = shutil.which("cloudflared")
    if not cloudflared:
        print("Cloudflare Tunnel is not installed. Run: brew install cloudflared")
        return 1
    if process_is_running(read_pid()) or service_responds():
        stop_service()
    invite_code = secrets.token_urlsafe(6)
    if start_service(False, mode="shared", invite_code=invite_code) != 0:
        return 1

    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    INVITE_CODE_PATH.write_text(invite_code, encoding="utf-8")
    INVITE_CODE_PATH.chmod(0o600)
    with TUNNEL_LOG_PATH.open("w", encoding="utf-8") as log_file:
        tunnel = subprocess.Popen(
            [cloudflared, "tunnel", "--url", URL, "--no-autoupdate"],
            cwd=ROOT_DIR,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    TUNNEL_PID_PATH.write_text(str(tunnel.pid), encoding="ascii")
    public_url = None
    for _ in range(150):
        if TUNNEL_LOG_PATH.exists():
            match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", TUNNEL_LOG_PATH.read_text(encoding="utf-8", errors="replace"))
            if match:
                public_url = match.group(0)
                break
        if tunnel.poll() is not None:
            break
        time.sleep(0.1)
    if not public_url:
        stop_service()
        print(f"Could not create the free share URL. See {TUNNEL_LOG_PATH}")
        return 1
    if not public_url_responds(public_url):
        stop_service()
        print(f"The tunnel URL was created but did not become reachable. See {TUNNEL_LOG_PATH}")
        return 1
    SHARE_URL_PATH.write_text(public_url, encoding="utf-8")
    print("\nDLDL friend test is ready")
    print(f"URL: {public_url}")
    print(f"Invite code: {invite_code}")
    print("Keep this Mac awake and online. Use Stop-DLDL.command when testing is finished.\n")
    if open_browser:
        webbrowser.open(public_url)
    return 0


def public_url_responds(public_url: str) -> bool:
    config_url = f"{public_url}/api/config"
    host = public_url.removeprefix("https://").split("/", 1)[0]
    for _ in range(30):
        try:
            with urllib.request.urlopen(config_url, timeout=3) as response:
                return response.status == 200
        except (OSError, urllib.error.URLError):
            pass

        # macOS sometimes keeps a stale DNS result for a newly created tunnel.
        # Verify against Cloudflare's public resolver without weakening TLS.
        try:
            answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        except socket.gaierror:
            answers = []
        ips = {answer[4][0] for answer in answers}
        dig = shutil.which("dig")
        if dig:
            resolved = subprocess.run(
                [dig, "+short", "@1.1.1.1", host, "A"],
                capture_output=True,
                text=True,
                check=False,
            )
            ips.update(line.strip() for line in resolved.stdout.splitlines() if line.strip())
        for ip in ips:
            probe = subprocess.run(
                ["curl", "-fsS", "--max-time", "5", "--resolve", f"{host}:443:{ip}", config_url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if probe.returncode == 0:
                return True
        time.sleep(1)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Start, stop, or inspect the local DLDL service.")
    parser.add_argument("action", choices=("start", "share", "stop", "status", "clean"))
    parser.add_argument("--open", action="store_true", help="Open DLDL in the default browser after starting.")
    args = parser.parse_args()
    if args.action == "start":
        return start_service(args.open)
    if args.action == "share":
        return start_share(args.open)
    if args.action == "stop":
        return stop_service()
    if args.action == "clean":
        cleanup_runtime_files()
        print("DLDL runtime cache cleaned.")
        return 0
    running = process_is_running(read_pid()) and service_responds()
    print("running" if running else "stopped")
    return 0 if running else 1


if __name__ == "__main__":
    raise SystemExit(main())
