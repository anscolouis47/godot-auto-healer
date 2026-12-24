#!/usr/bin/env python3
"""Godot Auto-Healer dashboard: a local web UI on top of server.py.

Run:  python dashboard.py [port]     (opens http://127.0.0.1:8765)
Binds to 127.0.0.1 only; every API call needs a per-run token.
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat as CH  # noqa: E402
import server as S  # noqa: E402
try:
    import core  # noqa: E402  optional native helper
except ImportError:  # not installed (for example in the packaged app): pure-Python fallback
    import corefallback as core

CFG = Path.home() / ".godot-healer.json"
TOKEN = secrets.token_urlsafe(24)
LAST_PING = [0.0]


def load_cfg() -> dict:
    try:
        return json.loads(CFG.read_text())
    except (OSError, ValueError):
        return {"exclude": "addons, godot-cpp"}


def apply_cfg(b: dict) -> None:
    if b.get("godot_bin"):
        os.environ["GODOT_BIN"] = b["godot_bin"]
    else:
        os.environ.pop("GODOT_BIN", None)
    if b.get("exclude") is not None:
        S.EXCLUDE_DIRS = {x.strip() for x in b["exclude"].split(",") if x.strip()}


def ls(path: str | None) -> dict:
    p = Path(path or "~").expanduser()
    p = p.resolve() if p.is_dir() else Path.home()
    fast = core.run("ls", str(p))
    if fast:
        return fast
    dirs = []
    for d in sorted(p.iterdir(), key=lambda x: x.name.lower()):
        try:
            if d.is_dir() and not d.name.startswith("."):
                dirs.append({"name": d.name, "project": (d / "project.godot").is_file()})
        except OSError:
            pass
    return {"path": str(p), "parent": str(p.parent), "dirs": dirs[:500],
            "is_project": (p / "project.godot").is_file()}


def system_env() -> dict:
    env = dict(os.environ)
    if "LD_LIBRARY_PATH_ORIG" in env:  # packaged app: give system programs their own libraries
        env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    elif getattr(sys, "frozen", False):
        env.pop("LD_LIBRARY_PATH", None)
    return env


def find_projects(home: Path | None = None, depth: int = 4, seconds: float = 3.0) -> dict:
    """Folders under home that contain project.godot (hidden folders are skipped)."""
    home = home or Path.home()
    end, found = time.time() + seconds, []
    for cur, dirs, files in os.walk(home):
        if "project.godot" in files:
            found.append(cur)
            dirs[:] = []
        elif len(Path(cur).relative_to(home).parts) >= depth:
            dirs[:] = []
        else:
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "node_modules")
        if len(found) >= 12 or time.time() > end:
            break
    return {"projects": found}


# only types that a viewer or editor shows; anything else just opens its folder
OPENABLE = {".gd", ".gdshader", ".gdshaderinc", ".tres", ".tscn", ".cfg", ".cpp", ".h",
            ".hpp", ".png", ".jpg", ".jpeg", ".webp"}


def open_file(root: Path, name: str) -> dict:
    name = name.removeprefix("res://").removesuffix(".import")
    f = (root / name).resolve()
    if root not in f.parents or not f.is_file():
        return {"error": f"File not found in this project: {name}"}
    target = f if f.suffix.lower() in OPENABLE else f.parent
    if sys.platform == "win32":
        os.startfile(target)
    else:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, str(target)], env=system_env(),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True}


VOICE: list = [None]  # the speech program that is talking now


PIPER = Path.home() / ".local/share/anscolouis/piper"
PIPER_SAY = """
import os, sys, wave
from piper import PiperVoice
model, out, player = sys.argv[1:4]
voice = PiperVoice.load(model)
with wave.open(out, "wb") as w:
    voice.synthesize_wav(sys.stdin.read(), w)
os.execv(player, [player, out])
"""


def speak(text: str, mood: str = "", voice: str = "", speed=155, pitch=60) -> dict:
    """Read text aloud with the OS speech program (no shell; the text goes in on stdin)."""
    if VOICE[0] and VOICE[0].poll() is None:
        VOICE[0].kill()
    text = text.replace("\u2019", "'").encode("ascii", "ignore").decode()[:300]
    if not text:
        return {"ok": True}
    if sys.platform == "win32":
        cmd = ["powershell", "-NoProfile", "-Command", "Add-Type -AssemblyName System.Speech; "
               "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak([Console]::In.ReadToEnd())"]
    elif sys.platform == "darwin":
        cmd = ["say"]
    elif not voice and (PIPER / "bin/python").is_file() and shutil.which("pw-play"):
        cmd = [str(PIPER / "bin/python"), "-c", PIPER_SAY,
               str(PIPER / "voices/en_US-lessac-medium.onnx"),
               str(PIPER / "last.wav"), shutil.which("pw-play")]
    else:
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        if not exe:
            return {"ok": False}
        if voice not in ("m1", "m3", "f2", "f4", "croak", "whisper"):
            voice = "f4" if mood == "happy" else "f2"
        speed, pitch = max(100, min(250, int(speed))), max(0, min(99, int(pitch)))
        cmd = [exe, "-v", f"en-us+{voice}", "-s", str(speed), "-p", str(pitch), "--stdin"]
    env = system_env()
    try:
        VOICE[0] = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=env,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        VOICE[0].stdin.write(text.encode())
        VOICE[0].stdin.close()
    except OSError:
        return {"ok": False}
    return {"ok": True}


def api(name: str, b: dict):
    apply_cfg(b)
    if name == "register":
        import register
        return register.register(os.environ.get("GODOT_BIN", ""))
    if name == "ping":
        LAST_PING[0] = time.time()
        return {"ok": True}
    if name == "speak":
        return speak(str(b.get("text", "")), str(b.get("mood", "")), str(b.get("voice", "")),
                     b.get("speed", 155), b.get("pitch", 60))
    if name == "talking":
        return {"talking": bool(VOICE[0] and VOICE[0].poll() is None)}
    if name == "ls":
        return ls(b.get("path"))
    if name == "find":
        return find_projects()
    if name == "key_status":
        return CH.key_status()
    if name == "key_set":
        CH.set_key(b.get("key", ""), b.get("provider", "anthropic"))
        return CH.key_status()
    if name == "key_clear":
        CH.clear_key(b.get("provider", "anthropic"))
        return CH.key_status()
    if name == "models":
        return {"models": CH.models()}
    CFG.write_text(json.dumps({k: b.get(k) for k in ("path", "godot_bin", "exclude")}))
    root = S.project_root(b.get("path"))
    if name == "open":
        return open_file(root, str(b.get("file", "")))
    if name == "chat":
        return CH.chat(b.get("messages", []), b.get("model"), root)
    if name == "audit":
        return S.audit(root, None, 500)
    if name == "fix":
        return S.fix(root, b.get("fixes"), b.get("dry_run", True),
                     b.get("allow_dirty", False), True, True, bool(b.get("measure")), b.get("only"))
    if name == "verify":
        out = {}
        if b.get("reimport"):
            out["reimport"] = S.run_godot(root, ["--import"], 600)
        out["verification"] = S.run_godot(root, ["--quit"], 120)
        return out
    if name == "bench":
        return S.run_benchmark(root, int(b.get("seconds", 10)), bool(b.get("windowed")), b.get("scene") or None)
    if name == "rollback":
        out = S.rollback_session(root)
        if any(f.endswith(".import") for f in out["restored"]):
            S.run_godot(root, ["--import"], 600)
        return out
    raise ValueError(f"unknown action {name}")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _ok(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _send(self, code: int, body: str, ctype="application/json"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.split("?")[0] != "/" or not self._ok():
            return self._send(404, "not found", "text/plain")
        cfg = json.dumps(load_cfg()).replace("</", "<\\/")
        self._send(200, UI.read_text(encoding="utf-8").replace("__TOKEN__", TOKEN).replace("__CFG__", cfg), "text/html")

    def do_POST(self):
        if not self._ok() or self.headers.get("X-Token") != TOKEN:
            return self._send(403, '{"error":"forbidden"}')
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
            out = api(self.path.removeprefix("/api/"), body)
        except Exception as e:  # shown in the UI
            out = {"error": f"{type(e).__name__}: {e}"}
        self._send(200, json.dumps(out, default=str))


BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
UI = BASE / "ui.html"


APP_BROWSERS = ["brave-browser", "brave", "chromium-browser", "chromium",
                "google-chrome", "google-chrome-stable", "microsoft-edge"]


def open_window(url: str) -> bool:
    """Open the UI in a chromeless app window if a Chromium-family browser exists."""
    for name in APP_BROWSERS:
        exe = shutil.which(name)
        if exe:
            subprocess.Popen([exe, f"--app={url}", "--window-size=1100,820"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    return False


def main() -> None:
    for name in ("stdout", "stderr"):  # windowed apps on Windows have no console
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    url = f"http://127.0.0.1:{port}"
    print(f"Godot Auto-Healer dashboard: {url}  (Ctrl+C to stop)")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if "--browser" not in sys.argv:
        try:  # native window (pywebview): no browser involved
            import webview
            if sys.platform == "linux":  # lets the desktop match the window to anscolouis.desktop (and its icon)
                try:
                    from qtpy.QtGui import QGuiApplication
                    QGuiApplication.setDesktopFileName("anscolouis")
                except Exception:
                    pass
            webview.create_window("Anscolouis · Godot Auto-Healer", url, width=1180, height=820, min_size=(900, 600))
            opts = dict(private_mode=False, storage_path=str(Path.home() / ".godot-healer-web"))
            icon = BASE / "assets" / "icon-256.png"
            try:
                webview.start(icon=str(icon), **opts) if icon.is_file() else webview.start(**opts)
            except TypeError:  # older pywebview without the icon option
                webview.start(**opts)
            srv.shutdown()
            return
        except Exception as e:
            print(f"Native window unavailable ({e}); using a browser window instead.")
    stop = threading.Event()
    if open_window(url):
        def watch():  # quit when the app window has been closed for a while
            while not stop.is_set():
                time.sleep(5)
                if LAST_PING[0] and time.time() - LAST_PING[0] > 150:
                    stop.set()
        threading.Thread(target=watch, daemon=True).start()
    else:
        webbrowser.open(url)
    try:
        while not stop.wait(1):
            pass
    except KeyboardInterrupt:
        pass
    srv.shutdown()


if __name__ == "__main__":
    if "--mcp" in sys.argv:  # Claude starts the packaged app this way
        import runpy
        runpy.run_module("server", run_name="__main__")
        sys.exit()
    main()
