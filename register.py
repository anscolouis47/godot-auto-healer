"""Add Godot Auto-Healer to the Claude desktop app's MCP config."""
import json
import os
import shutil
import sys
from pathlib import Path

NAME = "godot-auto-healer"


def config_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "Claude" / "claude_desktop_config.json"


def launch_command() -> tuple[str, list[str]]:
    """How Claude should start the MCP server, for each way the app can be run."""
    if os.environ.get("APPIMAGE"):  # sys.executable is a temporary mount inside an AppImage
        return os.environ["APPIMAGE"], ["--mcp"]
    if getattr(sys, "frozen", False):
        return sys.executable, ["--mcp"]
    return sys.executable, [str(Path(__file__).resolve().parent / "server.py")]


def register(godot_bin: str = "") -> dict:
    cfg = config_path()
    try:
        data = json.loads(cfg.read_text(encoding="utf-8")) if cfg.is_file() else {}
        servers = data.setdefault("mcpServers", {})
        env = dict(servers.get(NAME, {}).get("env", {}))  # keep what the user already set
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "XAUTHORITY"):
            if os.environ.get(key):
                env[key] = os.environ[key]
        if godot_bin:
            env["GODOT_BIN"] = godot_bin
        command, args = launch_command()
        servers[NAME] = {"command": command, "args": args}
        if env:
            servers[NAME]["env"] = env
        cfg.parent.mkdir(parents=True, exist_ok=True)
        if cfg.is_file():
            shutil.copy(cfg, cfg.with_name(cfg.name + ".bak"))
        tmp = cfg.with_name(cfg.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(cfg)  # never leaves a half-written config
    except (OSError, ValueError, AttributeError, TypeError) as e:
        return {"ok": False, "message": f"Config not changed: {e}"}
    return {"ok": True, "message": "Registered. Quit Claude fully, then reopen it."}


if __name__ == "__main__":
    print(register(os.environ.get("GODOT_BIN", ""))["message"])
