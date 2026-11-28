"""Talk to jarvisd. Stdlib only, so hook entry points start fast."""
import json
import os
import socket

TIMEOUT = 1.5


def off_path():
    """While this file exists, the context hooks add nothing (`jarvis off` / `jarvis on`).
    Capture and the write ledger keep running, so nothing is lost while memory is off."""
    return os.path.join(os.path.expanduser(os.environ.get("JARVIS_HOME", "~/.jarvis")), "off")


def is_off():
    return os.path.exists(off_path())


def socket_path():
    home = os.path.expanduser(os.environ.get("JARVIS_HOME", "~/.jarvis"))
    return os.environ.get("JARVIS_SOCKET") or os.path.join(home, "jarvisd.sock")


def server():
    """(url, token) when config.json names a Jarvis server ("server": {"url", "token_file"}), else None.
    Read with the stdlib only: hooks must start fast."""
    home = os.path.expanduser(os.environ.get("JARVIS_HOME", "~/.jarvis"))
    try:
        conf = json.load(open(os.path.join(home, "config.json"))).get("server") or {}
    except (OSError, ValueError):
        return None
    if not conf.get("url"):
        return None
    tok = os.path.expanduser(conf.get("token_file") or os.path.join(home, "api-token"))
    try:
        token = open(tok).read().strip()
    except OSError:
        token = ""
    return conf["url"].rstrip("/"), token


def device_id():
    """This machine's id for the server: config "device", else the short hostname."""
    home = os.path.expanduser(os.environ.get("JARVIS_HOME", "~/.jarvis"))
    try:
        dev = json.load(open(os.path.join(home, "config.json"))).get("device")
    except (OSError, ValueError):
        dev = None
    import socket as _s
    return dev or _s.gethostname().split(".")[0].lower()


def where(cwd):
    """What the server needs to place a request, resolved on THIS device: cwd, git root, home."""
    import subprocess
    cwd = os.path.realpath(cwd or os.getcwd())
    root = None
    try:
        r = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                           timeout=1)
        root = os.path.realpath(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    except (OSError, subprocess.SubprocessError):
        pass
    bin_ = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "bin", "jarvis")
    return {"cwd": cwd, "git_root": root, "home": os.path.realpath(os.path.expanduser("~")),
            "device": device_id(), "search_cmd": f"{bin_} search"}


def _http(url, token, op, cwd, prompt, session_id, full_text, hints, timeout):
    import urllib.error
    import urllib.request
    body = json.dumps({"kind": op, **where(cwd), "prompt": prompt, "session_id": session_id,
                       "full_text": full_text, "hints": hints}).encode()
    req = urllib.request.Request(url + "/v1/context", body, {"Content-Type": "application/json",
                                                             "Authorization": f"Bearer {token}"})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read())["block"]
    except (urllib.error.URLError, ValueError, KeyError) as e:
        raise OSError(f"jarvis server: {e}")


def request(op, cwd=None, prompt="", session_id=None, full_text=False, hints=False, timeout=TIMEOUT):
    """-> Jarvis's text answer for a hook. Uses the configured server over HTTP; if that
    fails, or none is configured, the local unix socket. Raises OSError if both are down."""
    srv = server()
    if srv and op in ("session", "prompt"):
        try:
            return _http(*srv, op, cwd, prompt, session_id, full_text, hints, timeout)
        except OSError:
            pass  # fall through to the local socket (same process when the server is local)
    return _socket(op, cwd, prompt, session_id, full_text, hints, timeout)


def _socket(op, cwd=None, prompt="", session_id=None, full_text=False, hints=False, timeout=TIMEOUT):
    """-> jarvisd's text answer. Raises OSError if jarvisd is down or slow.
    hints=True asks for per-prompt hints even when config `prompt_hints` is off (the gate's V arm)."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(socket_path())
        s.sendall(json.dumps({"op": op, "cwd": cwd or os.getcwd(), "prompt": prompt,
                              "session_id": session_id, "full_text": full_text, "hints": hints}).encode() + b"\n")
        buf = b""
        while chunk := s.recv(65536):
            buf += chunk
        return buf.decode()
    finally:
        s.close()
