"""Keep the Jarvis server running: a per-user launchd job (macOS) or systemd user unit (Linux)
that starts `jarvis serve-http` at login/boot and restarts it if it dies.

  jarvis service install [--host H] [--port P] [--mode server|replica]
  jarvis service uninstall | status

macOS privacy note: a launchd job may not read ~/Documents (or Desktop, Downloads) until the
Python it runs is granted access in System Settings > Privacy & Security > Full Disk Access (or
Files and Folders). `status` checks for exactly that failure and says which binary to allow.
"""
import os
import platform
import plistlib
import shutil
import subprocess
import sys

LABEL = "com.jarvis.server"
UNIT = "jarvis-server.service"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _args(host, port, mode):
    return [sys.executable, os.path.join(ROOT, "bin", "jarvis"), "serve-http", "--host", host, "--port", str(port),
            "--mode", mode]


def _log():
    from . import config
    d = os.path.join(config.home(), "logs")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "server.log")


def _env():
    from . import config
    home = os.path.expanduser("~")
    return {"HOME": home, "JARVIS_HOME": config.home(),
            "PATH": f"{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"}


def install(host="127.0.0.1", port=8765, mode="server"):
    """-> the path of the installed job/unit. Replaces an older Jarvis server job."""
    args = _args(host, port, mode)
    if platform.system() == "Darwin":
        path = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        subprocess.run(["launchctl", "unload", path], capture_output=True)
        # the old hook-started daemon job, if `jarvis install launchd` was ever run
        old = os.path.expanduser("~/Library/LaunchAgents/com.jarvis.jarvisd.plist")
        if os.path.exists(old):
            subprocess.run(["launchctl", "unload", old], capture_output=True)
        with open(path, "wb") as f:
            plistlib.dump({"Label": LABEL, "ProgramArguments": args, "RunAtLoad": True, "KeepAlive": True,
                           "ThrottleInterval": 10, "WorkingDirectory": ROOT, "EnvironmentVariables": _env(),
                           "StandardOutPath": _log(), "StandardErrorPath": _log()}, f)
        subprocess.run(["launchctl", "load", path], check=True)
        return path
    if shutil.which("systemctl"):
        path = os.path.expanduser(f"~/.config/systemd/user/{UNIT}")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        env = "\n".join(f'Environment="{k}={v}"' for k, v in _env().items())
        with open(path, "w") as f:
            f.write(f"[Unit]\nDescription=Jarvis memory server\nAfter=network-online.target\n\n"
                    f"[Service]\nExecStart={' '.join(args)}\nWorkingDirectory={ROOT}\n{env}\n"
                    f"Restart=always\nRestartSec=10\nStandardOutput=append:{_log()}\nStandardError=append:{_log()}\n\n"
                    f"[Install]\nWantedBy=default.target\n")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", UNIT], check=True)
        # keep it running after logout on a server: `loginctl enable-linger $USER` (needs the user's OK)
        return path
    raise SystemExit("no launchd or systemd here: run `jarvis serve-http` under your own supervisor")


def uninstall():
    if platform.system() == "Darwin":
        path = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
        subprocess.run(["launchctl", "unload", path], capture_output=True)
        if os.path.exists(path):
            os.remove(path)
        return path
    path = os.path.expanduser(f"~/.config/systemd/user/{UNIT}")
    subprocess.run(["systemctl", "--user", "disable", "--now", UNIT], capture_output=True)
    if os.path.exists(path):
        os.remove(path)
    return path


def status():
    """-> a short report: running or not, and the macOS privacy failure if that's what it is."""
    out = []
    if platform.system() == "Darwin":
        r = subprocess.run(["launchctl", "list", LABEL], capture_output=True, text=True)
        out.append("launchd job: " + ("loaded" if r.returncode == 0 else "not loaded"))
        pid = next((ln.split("=")[1].strip(" ;") for ln in r.stdout.splitlines() if '"PID"' in ln), None)
        out.append(f"pid: {pid or 'none'}")
    else:
        r = subprocess.run(["systemctl", "--user", "is-active", UNIT], capture_output=True, text=True)
        out.append(f"systemd unit: {r.stdout.strip() or 'unknown'}")
    try:
        tail = open(_log(), errors="replace").read()[-4000:]
    except OSError:
        tail = ""
    if "Operation not permitted" in tail:
        real = os.path.realpath(sys.executable)
        out.append("macOS blocked the server from reading your vault. Allow this binary in System Settings > "
                   f"Privacy & Security > Full Disk Access, then `jarvis service install` again:\n  {real}")
    return "\n".join(out)
