"""Pure-Python stand-in for the optional `core` helper (used when `core` is not installed)."""
from pathlib import Path


def run(op: str, *args):
    try:
        if op == "context":
            path, line = args[0], int(args[1])
            lines = Path(path).read_text(errors="replace").splitlines()
            lo, hi = max(0, line - 4), min(len(lines), line + 3)
            return {"text": "\n".join(f"{i + 1}: {lines[i][:300]}" for i in range(lo, hi))}
    except (OSError, ValueError, IndexError):
        pass
    return None  # "ls" and anything else: callers fall back to their own code
