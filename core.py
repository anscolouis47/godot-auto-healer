"""Talks to the C++ helper (healer_core). Returns None if it isn't available."""
import json
import subprocess
from pathlib import Path

BIN = Path(__file__).resolve().parent / "healer_core"


def run(*args: str) -> dict | None:
    if not BIN.is_file():
        return None
    try:
        p = subprocess.run([str(BIN), *args], capture_output=True, text=True,
                           errors="replace", timeout=10)
        return json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
