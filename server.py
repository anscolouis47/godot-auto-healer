#!/usr/bin/env python3
"""Godot Auto-Healer MCP

An MCP server (FastMCP) that audits Godot 4 projects, applies conservative
fixes and verifies them with headless Godot.

Environment variables
---------------------
GODOT_PROJECT_ROOT   default project directory (contains project.godot)
GODOT_ALLOWED_ROOTS  optional, os.pathsep-separated list; project paths must be
                     inside one of them
GODOT_BIN            path to the Godot executable (default: `godot`/`godot4` on PATH)
GODOT_EXCLUDE_DIRS   folder names to skip, os.pathsep-separated (default: addons:godot-cpp)
MCP_TRANSPORT        "stdio" (default) or "http"
MCP_HOST / MCP_PORT  for http transport (default 127.0.0.1:8000)
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sys
import shutil
import struct
import subprocess
import tempfile
import time
from collections import defaultdict
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator

try:
    from fastmcp import FastMCP
except ImportError:  # desktop app: the MCP server part is not needed
    class FastMCP:
        def __init__(self, *a, **k):
            pass

        def tool(self, *a, **k):
            return a[0] if a and callable(a[0]) else (lambda f: f)

        def run(self, *a, **k):
            raise SystemExit("Install fastmcp to run the MCP server: pip install fastmcp")

try:
    import core  # optional native helper
except ImportError:  # not installed (for example in the packaged app): pure-Python fallback
    import corefallback as core

mcp = FastMCP(
    "godot-auto-healer",
    instructions=(
        "Audit first (audit_project, read-only), then preview fixes with "
        "fix_project(dry_run=True), then apply with dry_run=False. Every applied "
        "change is backed up and verified with headless Godot; regressions are "
        "rolled back automatically."
    ),
)

BACKUP_DIR = ".healer_backup"
SKIP_DIRS = {".git", ".godot", ".import", ".mono", BACKUP_DIR, "node_modules"}
MAX_DIFFS = 20

# Third-party folders the scanner/fixers never read or edit (matched by folder name,
# at any depth). Override with GODOT_EXCLUDE_DIRS (os.pathsep-separated; set it to an
# empty string to scan everything).
_exc = os.environ.get("GODOT_EXCLUDE_DIRS")
EXCLUDE_DIRS = ({x for x in _exc.split(os.pathsep) if x} if _exc is not None
                else {"addons", "godot-cpp"})

# --------------------------------------------------------------------------- #
# Paths, IO, safety
# --------------------------------------------------------------------------- #

def project_root(project_path: str | None = None) -> Path:
    raw = project_path or os.environ.get("GODOT_PROJECT_ROOT")
    if not raw:
        raise ValueError("No project_path given and GODOT_PROJECT_ROOT is not set.")
    root = Path(raw).expanduser().resolve()
    if not (root / "project.godot").is_file():
        raise ValueError(f"{root} is not a Godot project (project.godot missing).")
    allowed = [
        Path(p).expanduser().resolve()
        for p in os.environ.get("GODOT_ALLOWED_ROOTS", "").split(os.pathsep)
        if p
    ]
    if allowed and not any(root == a or a in root.parents for a in allowed):
        raise ValueError(f"{root} is outside GODOT_ALLOWED_ROOTS.")
    return root


def ensure_inside(root: Path, path: Path) -> Path:
    resolved = path.resolve()
    resolved.relative_to(root)  # raises ValueError if it escapes (symlinks, ..)
    return resolved


def rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def res_path(root: Path, p: Path) -> str:
    return "res://" + rel(root, p)


def res_to_path(root: Path, res: str) -> Path:
    return ensure_inside(root, root / res.removeprefix("res://"))


# Set only while audit() runs, so one audit lists and reads each file once.
# A ContextVar keeps the dashboard's request threads from sharing it.
_CACHE: ContextVar[dict | None] = ContextVar("healer_cache", default=None)


def _walk(root: Path) -> Iterator[Path]:
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and x not in EXCLUDE_DIRS]
        for f in files:
            yield Path(d) / f


def iter_files(root: Path, exts: set[str]) -> Iterator[Path]:
    cache = _CACHE.get()
    if cache is None:
        files = _walk(root)
    else:
        if ("files", root) not in cache:
            cache["files", root] = list(_walk(root))
        files = cache["files", root]
    for p in files:
        if p.suffix.lower() in exts:
            yield p


def read(p: Path) -> str:
    cache = _CACHE.get()
    if cache is not None and p in cache:
        return cache[p]
    with open(p, encoding="utf-8", errors="surrogateescape", newline="") as f:
        text = f.read()
    if cache is not None:
        cache[p] = text
    return text


def write(p: Path, text: str) -> None:
    with open(p, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)


def git_dirty(root: Path) -> set[str] | None:
    """Files with uncommitted changes (relative to root), or None if not a git repo."""
    try:
        p = subprocess.run(
            ["git", "-C", str(root), "diff", "--name-only", "--relative", "HEAD"],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    return {l.strip() for l in p.stdout.splitlines() if l.strip()}


# --------------------------------------------------------------------------- #
# Parsing helpers
# --------------------------------------------------------------------------- #

ATTR_RE = re.compile(r'(\w+)=(?:"([^"]*)"|([^\s\]]+))')
EXT_RE = re.compile(r"\[(?<![^\n]\[)ext_resource\s+([^\]\n]*)\]", re.M)
HEADER_RE = re.compile(r"\[(?<![^\n]\[)gd_resource\s+([^\]\n]*)\]", re.M)
SECTION_RE = re.compile(r"\[(?<![^\n]\[)(\w+)((?:\s+[^\]\n]*)?)\][ \t\r]*$", re.M)
EXTREF_RE = re.compile(r'ExtResource\(\s*"?([^")\s]+)"?\s*\)')


def attrs(s: str) -> dict[str, str]:
    return {m.group(1): (m.group(2) if m.group(2) is not None else m.group(3))
            for m in ATTR_RE.finditer(s)}


def finding(category: str, severity: str, file: str, line: int | None,
            message: str, suggestion: str, fixable: bool = False) -> dict:
    return {"category": category, "severity": severity, "file": file,
            "line": line, "message": message, "suggestion": suggestion,
            "fixable": fixable}


def normalized_body(text: str) -> str:
    """Resource text with header/ext_resource lines removed and ExtResource ids
    replaced by the paths they point to, so equal materials hash equally."""
    ids = {a["id"]: a.get("path", "") for a in
           (attrs(m.group(1)) for m in EXT_RE.finditer(text)) if "id" in a}
    lines = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("[gd_resource") or s.startswith("[ext_resource"):
            continue
        lines.append(line.rstrip())
    body = "\n".join(lines)
    return EXTREF_RE.sub(lambda m: f"ExtResource<{ids.get(m.group(1), m.group(1))}>", body)


def strip_gd_comment(line: str) -> str:
    out, q, i = [], None, 0
    while i < len(line):
        c = line[i]
        if q:
            out.append(c)
            if c == "\\" and i + 1 < len(line):
                out.append(line[i + 1])
                i += 2
                continue
            if c == q:
                q = None
        else:
            if c == "#":
                break
            if c in "\"'":
                q = c
            out.append(c)
        i += 1
    return "".join(out)


# --------------------------------------------------------------------------- #
# 1. Textures
# --------------------------------------------------------------------------- #

def png_size(p: Path) -> tuple[int, int] | None:
    try:
        with open(p, "rb") as f:
            h = f.read(24)
    except OSError:
        return None
    if h[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", h[16:24])
    return None


def textures_used_in_3d(root: Path) -> set[str]:
    """res:// paths of textures referenced by 3D materials (.tres/.tscn)."""
    used: set[str] = set()
    for f in iter_files(root, {".tres", ".tscn"}):
        text = read(f)
        if not re.search(r"StandardMaterial3D|ORMMaterial3D", text):
            continue
        for m in EXT_RE.finditer(text):
            a = attrs(m.group(1))
            if "Texture" in a.get("type", "") and a.get("path"):
                used.add(a["path"])
    return used


MAX_TEXTURE = 2048
SIZE_LIMIT_RE = re.compile(r"(?m)^process/size_limit=(\d+)")


def plan_resize_changes(root: Path, pending: dict[Path, str]) -> tuple[dict[Path, str], list[str]]:
    """Cap oversized textures at import time. Builds on pending edits to the same file."""
    changes: dict[Path, str] = {}
    for imp in iter_files(root, {".import"}):
        text = pending.get(imp) or read(imp)
        info = parse_import(text)
        limit = SIZE_LIMIT_RE.search(text)
        if not info or not info["source"] or not limit or limit.group(1) != "0":
            continue
        try:
            size = png_size(res_to_path(root, info["source"]))
        except ValueError:
            continue
        if size and max(size) > MAX_TEXTURE:
            changes[imp] = SIZE_LIMIT_RE.sub(f"process/size_limit={MAX_TEXTURE}", text, count=1)
    note = (f"{len(changes)} texture(s) capped at {MAX_TEXTURE}px. Source images are not modified; "
            "check close-up views for lost detail.")
    return changes, [note] if changes else []


def parse_import(text: str) -> dict | None:
    imp = re.search(r'^importer="([^"]+)"', text, re.M)
    if not imp or imp.group(1) != "texture":
        return None
    src = re.search(r'^source_file="([^"]+)"', text, re.M)
    mode = re.search(r"^compress/mode=(\d+)", text, re.M)
    mips = re.search(r"^mipmaps/generate=(\w+)", text, re.M)
    return {
        "source": src.group(1) if src else None,
        "mode": int(mode.group(1)) if mode else None,
        "mipmaps": (mips.group(1) == "true") if mips else None,
        "mode_line": text[:mode.start()].count("\n") + 1 if mode else None,
    }


def scan_textures(root: Path) -> list[dict]:
    out: list[dict] = []
    used3d = textures_used_in_3d(root)
    lossless_2d = 0
    for imp in iter_files(root, {".import"}):
        info = parse_import(read(imp))
        if not info or not info["source"]:
            continue
        r = rel(root, imp)
        in3d = info["source"] in used3d
        size = None
        try:
            size = png_size(res_to_path(root, info["source"]))
        except ValueError:
            pass
        if info["mode"] == 0:
            if in3d:
                out.append(finding(
                    "textures", "warning", r, info["mode_line"],
                    f"{info['source']} is imported Lossless (compress/mode=0) but is used by a 3D material.",
                    "Switch to VRAM Compressed (compress/mode=2) and re-import.", True))
            else:
                lossless_2d += 1
        limit = SIZE_LIMIT_RE.search(read(imp))
        capped = bool(limit) and 0 < int(limit.group(1)) <= MAX_TEXTURE
        if size and max(size) >= 4096 and not capped:
            out.append(finding(
                "textures", "warning", r, None,
                f"{info['source']} is {size[0]}x{size[1]}; very large textures inflate VRAM and bandwidth.",
                "Use the resize fix to cap it at 2048px.", True))
        elif size and max(size) >= 2048 and in3d:
            out.append(finding(
                "textures", "info", r, None,
                f"{info['source']} is {size[0]}x{size[1]} on a 3D material.",
                "Check whether 1024 or less is enough at typical view distance."))
        if in3d and info["mipmaps"] is False:
            out.append(finding(
                "textures", "info", r, None,
                f"{info['source']} has mipmaps off but is used in 3D.",
                "Enable mipmaps/generate to reduce shimmer and bandwidth."))
    if lossless_2d:
        out.append(finding(
            "textures", "info", "(project)", None,
            f"{lossless_2d} lossless textures not used by 3D materials were left alone.",
            "Lossless is correct for UI and pixel art; no action needed."))
    return out


def plan_texture_changes(root: Path) -> tuple[dict[Path, str], list[str]]:
    notes: list[str] = []
    changes: dict[Path, str] = {}
    candidates: dict[Path, str] = {}
    used3d = textures_used_in_3d(root)
    for imp in iter_files(root, {".import"}):
        text = read(imp)
        info = parse_import(text)
        if info and info["mode"] == 0 and info["source"] in used3d:
            candidates[imp] = re.sub(r"(?m)^compress/mode=0([ \t\r]*)$",
                                     r"compress/mode=2\1", text, count=1)
    if not candidates:
        return changes, notes
    proj = read(root / "project.godot")
    if not re.search(r"import_(s3tc_bptc|etc2_astc)\s*=\s*true", proj):
        notes.append(
            "Texture fix skipped: enable 'Rendering > Textures > VRAM Compression > "
            "Import S3TC BPTC' (or ETC2 ASTC) in Project Settings first, otherwise "
            "VRAM-compressed imports fail.")
        return changes, notes
    return candidates, notes


# --------------------------------------------------------------------------- #
# 2. Materials & shaders
# --------------------------------------------------------------------------- #

def find_duplicate_materials(root: Path) -> list[list[tuple[Path, str | None]]]:
    groups: dict[str, list[tuple[Path, str | None]]] = defaultdict(list)
    for p in iter_files(root, {".tres"}):
        text = read(p)
        m = HEADER_RE.search(text)
        if not m:
            continue
        a = attrs(m.group(1))
        if "Material" not in a.get("type", ""):
            continue
        key = hashlib.sha1(
            (a["type"] + "\n" + normalized_body(text)).encode("utf-8", "surrogateescape")
        ).hexdigest()
        groups[key].append((p, a.get("uid")))
    return [sorted(v, key=lambda x: (len(x[0].parts), x[0].as_posix()))
            for v in groups.values() if len(v) > 1]


def scan_materials(root: Path) -> list[dict]:
    out: list[dict] = []
    for g in find_duplicate_materials(root):
        canon = rel(root, g[0][0])
        for p, _ in g[1:]:
            out.append(finding(
                "materials", "warning", rel(root, p), 1,
                f"Duplicate material, identical to {canon}.",
                f"Point references at {canon} and delete this file.", True))
    # Inline duplicate sub_resources inside a single scene
    for p in iter_files(root, {".tscn"}):
        text = read(p)
        heads = list(SECTION_RE.finditer(text))
        seen: dict[str, int] = {}
        for i, h in enumerate(heads):
            if h.group(1) != "sub_resource":
                continue
            a = attrs(h.group(2))
            if "Material" not in a.get("type", ""):
                continue
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            body = normalized_body(text[h.end():end])
            if not body.strip():
                continue
            key = a["type"] + "\n" + body
            line = text[:h.start()].count("\n") + 1
            if key in seen:
                out.append(finding(
                    "materials", "info", rel(root, p), line,
                    f"Inline {a['type']} duplicates the one at line {seen[key]}.",
                    "Save it as a shared .tres so instances batch together."))
            else:
                seen[key] = line
    return out


def plan_material_changes(root: Path) -> tuple[dict[Path, str], list[str]]:
    remap: dict[str, tuple[str, str | None]] = {}
    dupfiles: set[Path] = set()
    for g in find_duplicate_materials(root):
        canon, cuid = g[0]
        for p, _ in g[1:]:
            remap[res_path(root, p)] = (res_path(root, canon), cuid)
            dupfiles.add(p)
    changes: dict[Path, str] = {}
    if not remap:
        return changes, []

    def sub(m: re.Match) -> str:
        line = m.group(0)
        path = attrs(m.group(1)).get("path")
        if path in remap:
            new_path, new_uid = remap[path]
            line = line.replace(f'path="{path}"', f'path="{new_path}"')
            if new_uid:
                line = re.sub(r'uid="[^"]*"', f'uid="{new_uid}"', line, count=1)
            else:
                line = re.sub(r'\s+uid="[^"]*"', "", line, count=1)
        return line

    for f in iter_files(root, {".tscn", ".tres"}):
        if f in dupfiles:
            continue
        text = read(f)
        new = EXT_RE.sub(sub, text)
        if new != text:
            changes[f] = new
    note = (f"{len(dupfiles)} duplicate material file(s) are now unreferenced; "
            "they are kept on disk and can be deleted manually.")
    return changes, [note]


def scan_shaders(root: Path) -> list[dict]:
    out: list[dict] = []
    for p in iter_files(root, {".gdshader"}):
        r = rel(root, p)
        tex_calls = 0
        for i, raw in enumerate(read(p).splitlines(), 1):
            code = raw.split("//")[0]
            if re.search(r"\bdiscard\s*;", code):
                out.append(finding("shaders", "info", r, i,
                    "discard disables early-Z for this material.",
                    "Prefer alpha scissor/hash via material settings where possible."))
            if re.search(r"hint_screen_texture|SCREEN_TEXTURE", code):
                out.append(finding("shaders", "info", r, i,
                    "Screen texture read forces a framebuffer copy.",
                    "Limit to few objects or use a single full-screen pass."))
            m = re.search(r"for\s*\([^;]*;[^;<]*<\s*(\d+)", code)
            if m and int(m.group(1)) >= 32:
                out.append(finding("shaders", "warning", r, i,
                    f"Loop with {m.group(1)} iterations in a shader.",
                    "Reduce iterations or bake the result into a texture."))
            tex_calls += len(re.findall(r"\btexture(?:Lod)?\s*\(", code))
        if tex_calls >= 12:
            out.append(finding("shaders", "info", r, None,
                f"{tex_calls} texture samples in one shader.",
                "Pack channels or reduce samples."))
    return out


# --------------------------------------------------------------------------- #
# 3. GDScript hot loops
# --------------------------------------------------------------------------- #

FUNC_RE = re.compile(r"^(?P<ind>[ \t]*)(?:static\s+)?func\s+(?P<name>_process|_physics_process)\s*\(")
HOT_PATTERNS = [
    (re.compile(r"\bget_node(?:_or_null)?\s*\("), "warning", "get_node() lookup",
     "Cache the node in an @onready var.", False),
    (re.compile(r"\$\s*(?:\"[^\"]*\"|[A-Za-z_][\w/]*)"), "warning", "$NodePath lookup",
     "Cache the node in an @onready var.", False),
    (re.compile(r"\.instantiate\s*\("), "warning", "instantiate() every frame",
     "Pool objects or spawn on events/timers.", False),
    (re.compile(r"\bload\s*\("), "warning", "load() every frame",
     "Use preload() for constant paths, or cache the resource.", True),
    (re.compile(r"get_nodes_in_group\s*\("), "warning", "group query every frame",
     "Cache the array and update it on group changes.", False),
    (re.compile(r"\bfind_child(?:ren)?\s*\("), "warning", "find_child() every frame",
     "Resolve once in _ready().", False),
    (re.compile(r"\bprint(?:_debug|_verbose)?\s*\("), "info", "print() every frame",
     "Remove or guard with a debug flag.", False),
]
LOAD_LITERAL_RE = re.compile(r'(?<![\w.])load\(\s*("res://[^"]+")\s*\)')


def hot_lines(text: str) -> Iterator[tuple[int, str, str]]:
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = FUNC_RE.match(lines[i])
        if not m:
            i += 1
            continue
        ind, name, j = len(m["ind"]), m["name"], i + 1
        while j < len(lines):
            raw = lines[j]
            code = strip_gd_comment(raw)
            if not code.strip():
                j += 1
                continue
            if len(raw) - len(raw.lstrip(" \t")) <= ind:
                break
            yield j + 1, name, code
            j += 1
        i = j


def scan_scripts(root: Path) -> list[dict]:
    out: list[dict] = []
    for p in iter_files(root, {".gd"}):
        r = rel(root, p)
        for lineno, fn, code in hot_lines(read(p)):
            for rx, sev, label, tip, fixable in HOT_PATTERNS:
                if rx.search(code):
                    fix_ok = fixable and bool(LOAD_LITERAL_RE.search(code))
                    out.append(finding("scripts", sev, r, lineno,
                                       f"{label} inside {fn}().", tip, fix_ok))
    return out


def plan_script_changes(root: Path) -> tuple[dict[Path, str], list[str]]:
    changes: dict[Path, str] = {}
    for p in iter_files(root, {".gd"}):
        text = read(p)
        targets = {ln for ln, _, code in hot_lines(text) if LOAD_LITERAL_RE.search(code)}
        if not targets:
            continue
        lines = text.splitlines(keepends=True)
        for ln in targets:
            lines[ln - 1] = LOAD_LITERAL_RE.sub(r"preload(\1)", lines[ln - 1])
        changes[p] = "".join(lines)
    return changes, []


# --------------------------------------------------------------------------- #
# 3b. Native (GDExtension C++), report-only
# --------------------------------------------------------------------------- #

CPP_EXTS = {".cpp", ".cc", ".cxx", ".h", ".hpp"}
CPP_SKIP = {"build", ".scons_cache", "obj"}
CPP_HOT_RE = re.compile(r"\b\w+::(_process|_physics_process)\s*\([^)]*\)[^{;]*\{")
CPP_PATTERNS = [
    (re.compile(r"\bget_node(?:_or_null)?\s*[<(]"), "warning", "get_node() lookup",
     "Cache the pointer when the node is ready instead of every frame."),
    (re.compile(r"ResourceLoader::get_singleton\(\)\s*->\s*load|\bload\s*\("), "warning",
     "resource load", "Load once and keep a Ref<> member."),
    (re.compile(r"\binstantiate\s*\("), "warning", "instantiate()",
     "Pool objects or spawn on events."),
    (re.compile(r"get_nodes_in_group\s*\(|\bfind_child\s*\("), "warning", "tree search",
     "Cache the result and refresh it only when the tree changes."),
    (re.compile(r"\bmemnew\s*\(|\bnew\s+[A-Za-z_]"), "info", "heap allocation",
     "Reuse objects or preallocate."),
    (re.compile(r"UtilityFunctions::print|print_line\s*\("), "info", "print call",
     "Remove or guard with a debug flag."),
]


def scan_native(root: Path) -> list[dict]:
    out: list[dict] = []
    for p in iter_files(root, CPP_EXTS):
        if CPP_SKIP & set(p.relative_to(root).parts):
            continue
        text = read(p)
        for m in CPP_HOT_RE.finditer(text):
            depth, i = 1, m.end()
            while i < len(text) and depth:
                depth += (text[i] == "{") - (text[i] == "}")
                i += 1
            base = text.count("\n", 0, m.end()) + 1
            for off, line in enumerate(text[m.end():i].splitlines()):
                code = line.split("//")[0]
                for rx, sev, label, tip in CPP_PATTERNS:
                    if rx.search(code):
                        out.append(finding("native", sev, rel(root, p), base + off,
                                           f"{label} inside {m.group(1)}().", tip))
    for g in iter_files(root, {".gdextension"}):
        for ln, line in enumerate(read(g).splitlines(), 1):
            m = re.match(r'\s*(linux[\w.]*)\s*=\s*"(res://[^"]+)"', line)
            if not m:
                continue
            try:
                exists = res_to_path(root, m.group(2)).exists()
            except ValueError:
                exists = False
            if not exists:
                out.append(finding(
                    "native", "warning", rel(root, g), ln,
                    f"Library for {m.group(1)} not found: {m.group(2)}.",
                    "Build the extension (e.g. scons platform=linux target=template_debug); "
                    "headless Godot reports load errors until it exists."))
    return out


# --------------------------------------------------------------------------- #
# Headless Godot
# --------------------------------------------------------------------------- #

ERR_RE = re.compile(r"SCRIPT ERROR|Parse Error|Compile Error|^ERROR:|Failed (?:to )?load", re.M | re.I)


def godot_binary() -> str | None:
    return os.environ.get("GODOT_BIN") or shutil.which("godot") or shutil.which("godot4")


def error_context(root: Path, output: str) -> list[dict]:
    """Source lines around each res://file:line that Godot mentions."""
    found = []
    for res, line in list(dict.fromkeys(re.findall(r"(res://[^:\n\]]+):(\d+)", output)))[:3]:
        try:
            r = core.run("context", str(res_to_path(root, res)), line)
        except ValueError:
            continue
        if r:
            found.append({"file": res, "line": int(line), "source": r["text"]})
    return found


def run_godot(root: Path, args: list[str], timeout: int = 120) -> dict:
    exe = godot_binary()
    if not exe:
        return {"status": "skipped", "ok": None, "errors": [],
                "message": "Godot binary not found. Set GODOT_BIN or add godot to PATH."}
    cmd = [exe, "--headless", "--path", str(root), *args]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "ok": False, "errors": ["timeout"], "command": cmd}
    except OSError as e:
        return {"status": "error", "ok": False, "errors": [str(e)], "command": cmd}
    out = (p.stdout or "") + "\n" + (p.stderr or "")
    errors = [l.strip() for l in out.splitlines() if ERR_RE.search(l)]
    return {"status": "ran", "ok": p.returncode == 0 and not errors,
            "exit_code": p.returncode, "errors": errors,
            "error_context": error_context(root, out),
            "output_tail": out[-3000:], "command": cmd}


BENCH_GD = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "bench.gd"


def run_benchmark(root: Path, seconds: int = 10, windowed: bool = False,
                  scene: str | None = None) -> dict:
    """Run the project's main scene under bench.gd and return frame/engine stats.
    headless = CPU-side cost only (no GPU); windowed = full run with rendering."""
    exe = godot_binary()
    if not exe:
        return {"ok": False, "error": "Godot binary not found. Set GODOT_BIN."}
    if not BENCH_GD.is_file():
        return {"ok": False, "error": f"bench.gd missing next to server.py ({BENCH_GD})."}
    seconds = max(3, min(int(seconds), 600))
    out = Path(tempfile.mkdtemp()) / "bench.json"
    cmd = [exe, *([] if windowed else ["--headless"]), "--path", str(root),
           "--script", str(BENCH_GD), "--", f"--seconds={seconds}", f"--out={out}"]
    if scene:
        res_to_path(root, scene)  # containment check
        cmd.append(f"--scene={scene}")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds + 180)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Benchmark timed out."}
    text = (p.stdout or "") + "\n" + (p.stderr or "")
    if not out.is_file():
        return {"ok": False, "error": "Godot produced no benchmark result.", "output_tail": text[-3000:]}
    res = json.loads(out.read_text())
    res["mode"] = "windowed" if windowed else "headless"
    res["engine_errors"] = [l.strip() for l in text.splitlines()
                            if re.search(r"SCRIPT ERROR|Parse Error|Failed (?:to )?load", l)][:20]
    hist = root / BACKUP_DIR / "bench"
    hist.mkdir(parents=True, exist_ok=True)
    prev = sorted(hist.glob(f"{res['mode']}-*.json"))
    if prev and res.get("ok"):
        try:
            o = json.loads(prev[-1].read_text())
            res["previous"] = {"file": prev[-1].name, "fps_avg": o.get("fps_avg"),
                               "p95": o.get("frame_ms", {}).get("p95")}
        except (OSError, ValueError):
            pass
    (hist / f"{res['mode']}-{new_session()}.json").write_text(json.dumps(res))
    return res


# --------------------------------------------------------------------------- #
# Backups / rollback / apply
# --------------------------------------------------------------------------- #

def new_session() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def apply_changes(root: Path, changes: dict[Path, str], session: str) -> list[str]:
    bdir = root / BACKUP_DIR / session
    written: list[str] = []
    for p, new in changes.items():
        p = ensure_inside(root, p)
        r = rel(root, p)
        dest = bdir / r
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.copy2(p, dest)
        write(p, new)
        written.append(r)
    (bdir / "manifest.json").write_text(json.dumps(written, indent=2))
    return written


def rollback_session(root: Path, session: str | None = None) -> dict:
    base = root / BACKUP_DIR
    sessions = sorted(d.name for d in base.iterdir()
                      if (d / "manifest.json").is_file()) if base.is_dir() else []
    if not sessions:
        return {"restored": [], "message": "No backups found."}
    session = session or sessions[-1]
    bdir = base / session
    if not (bdir / "manifest.json").is_file():
        return {"restored": [], "message": f"Unknown backup session {session}."}
    restored = []
    for r in json.loads((bdir / "manifest.json").read_text()):
        target = ensure_inside(root, root / r)
        shutil.copy2(bdir / r, target)
        restored.append(r)
    return {"session": session, "restored": restored, "available_sessions": sessions}


def make_diffs(root: Path, changes: dict[Path, str]) -> list[dict]:
    diffs = []
    for p, new in list(changes.items())[:MAX_DIFFS]:
        old = read(p)
        d = "".join(difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True),
            f"a/{rel(root, p)}", f"b/{rel(root, p)}", n=1))
        diffs.append({"file": rel(root, p), "diff": d[:4000]})
    return diffs


def summarize(findings: list[dict]) -> dict:
    s: dict = {"total": len(findings), "by_category": defaultdict(int),
               "by_severity": defaultdict(int), "fixable": 0}
    for f in findings:
        s["by_category"][f["category"]] += 1
        s["by_severity"][f["severity"]] += 1
        s["fixable"] += int(f["fixable"])
    s["by_category"], s["by_severity"] = dict(s["by_category"]), dict(s["by_severity"])
    return s


# Read-only performance hints. There is deliberately no planner for these, so no
# fix can ever edit what they report. Thresholds are rough rules of thumb.
NODE_RE = re.compile(r'^\[(node|sub_resource|resource)\b([^\n]*)\]\s*$')


def sections(text: str) -> Iterator[tuple[int, str, dict, str]]:
    """(line, kind, header attributes, body) for each section of a text scene or resource."""
    head, body = None, []
    for i, line in enumerate(text.splitlines() + ["["], 1):
        if line.startswith("["):
            if head:
                yield (*head, "\n".join(body))
            m = NODE_RE.match(line)
            head, body = ((i, m[1], {**attrs(m[2]), "_raw": m[2]}) if m else None), []
        elif head:
            body.append(line)


def scan_lighting(root: Path) -> list[dict]:
    out: list[dict] = []
    for p in iter_files(root, {".tscn"}):
        r, shadowed = rel(root, p), 0
        for line, _, a, body in sections(read(p)):
            kind = a.get("type")
            if kind not in ("OmniLight3D", "SpotLight3D", "DirectionalLight3D"):
                continue
            if not re.search(r"^shadow_enabled = true", body, re.M):
                continue
            if kind != "DirectionalLight3D":
                shadowed += 1
                continue
            d = re.search(r"^directional_shadow_max_distance = ([\d.]+)", body, re.M)
            if d and float(d[1]) > 200:
                out.append(finding("lighting", "warning", r, line,
                    f"Sun shadows reach {float(d[1]):.0f} m.",
                    "Try a shorter shadow distance and check how it looks."))
        if shadowed > 4:
            out.append(finding("lighting", "warning", r, None,
                f"{shadowed} omni/spot lights cast shadows in this scene.",
                "Turn shadows off on small or distant lights and compare."))
    return out


def scan_settings(root: Path) -> list[dict]:
    out: list[dict] = []
    cfg = root / "project.godot"
    if cfg.is_file():
        for i, line in enumerate(read(cfg).splitlines(), 1):
            key, _, value = line.strip().partition("=")
            if not value.isdigit():
                continue
            if key.endswith("anti_aliasing/quality/msaa_3d") and int(value) >= 2:
                out.append(finding("settings", "warning", "project.godot", i,
                    f"3D MSAA is set to {2 ** int(value)}x.", "Compare with 2x or off."))
            if key.endswith(("directional_shadow/size", "positional_shadow/atlas_size")) and int(value) > 4096:
                out.append(finding("settings", "warning", "project.godot", i,
                    f"Shadow map size is {value}.", "Compare with 4096 or 2048."))
    effects = ("sdfgi", "ssao", "ssil", "ssr", "volumetric_fog")
    renderer = "forward_plus"
    if cfg.is_file():
        m = re.search(r'^renderer/rendering_method="(\w+)"', read(cfg), re.M)
        if m:
            renderer = m[1]
    supported = {"forward_plus": set(effects), "mobile": set(),
                 "gl_compatibility": {"ssao"}}.get(renderer, set(effects))
    for p in iter_files(root, {".tscn", ".tres"}):
        for i, line in enumerate(read(p).splitlines(), 1):
            for e in effects:
                if line.strip() != f"{e}_enabled = true":
                    continue
                if e in supported:
                    msg = f"{e.upper()} is enabled, which has a GPU cost."
                    tip = "Benchmark with it on and off, then decide."
                else:
                    msg = f"{e.upper()} is enabled, but the {renderer} renderer does not support it."
                    tip = "It has no effect with this renderer. No performance test needed."
                out.append(finding("settings", "info", rel(root, p), i, msg, tip))
    return out


def scan_instances(root: Path) -> list[dict]:
    """Repeats placed in one scene file. Objects spawned by code are not seen."""
    out: list[dict] = []
    for p in iter_files(root, {".tscn"}):
        text = read(p)
        paths = {}
        for m in EXT_RE.finditer(text):
            a = attrs(m[1])
            paths[a.get("id")] = a.get("path")
        counts: dict[str, int] = defaultdict(int)
        for _, kind, a, body in sections(text):
            if kind != "node":
                continue
            m = re.search(r'instance=ExtResource\(\s*"?([^")\s]+)', a["_raw"])
            if m:
                counts[paths.get(m[1]) or m[1]] += 1
            elif a.get("type") == "MeshInstance3D":
                mesh = re.search(r'^mesh = (Ext|Sub)Resource\(\s*"?([^")\s]+)', body, re.M)
                if mesh:
                    name = paths.get(mesh[2]) if mesh[1] == "Ext" else None
                    counts[name or f"mesh {mesh[2]}"] += 1
        for name, n in counts.items():
            if n >= 50:
                out.append(finding("instances", "warning", rel(root, p), None,
                    f"{name} is placed {n} times as separate nodes.",
                    "If they are static scenery, consider MultiMeshInstance3D. It drops per-object "
                    "collision, scripts and culling, so try it on a copy first."))
    return out


SCANNERS = {"textures": scan_textures, "materials": scan_materials,
            "shaders": scan_shaders, "scripts": scan_scripts, "native": scan_native,
            "lighting": scan_lighting, "settings": scan_settings, "instances": scan_instances}
PLANNERS = {"textures": plan_texture_changes, "materials": plan_material_changes,
            "scripts": plan_script_changes}


def audit(root: Path, categories: list[str] | None, max_findings: int) -> dict:
    cats = [c for c in (categories or list(SCANNERS)) if c in SCANNERS]
    findings: list[dict] = []
    token = _CACHE.set({})
    try:
        for c in cats:
            findings += SCANNERS[c](root)
    finally:
        _CACHE.reset(token)
    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (order.get(f["severity"], 3), f["category"], f["file"], f["line"] or 0))
    return {"project": str(root), "summary": summarize(findings),
            "findings": findings[:max_findings],
            "truncated": max(0, len(findings) - max_findings)}


def compare_runs(before: dict, after: dict) -> dict:
    """Before/after table for two benchmark results (lower is better for every row)."""
    for label, r in (("before", before), ("after", after)):
        if not r.get("ok"):
            return {"rows": [], "error": f"Benchmark {label} fixes failed: {r.get('error')}"}

    def avg(r: dict, key: str) -> float | None:
        return r.get("monitors", {}).get(key, {}).get("avg")

    rows = []
    for name, get in (("Frame time avg (ms)", lambda r: r["frame_ms"]["avg"]),
                      ("Frame time p95 (ms)", lambda r: r["frame_ms"]["p95"]),
                      ("VRAM (MB)", lambda r: avg(r, "vram_mb")),
                      ("Draw calls", lambda r: avg(r, "draw_calls"))):
        a, b = get(before), get(after)
        if a is None or b is None:
            continue
        rows.append({"metric": name, "before": round(a, 2), "after": round(b, 2),
                     "change_pct": round((b - a) / a * 100, 1) if a else None})
    return {"rows": rows}


def fix(root: Path, fixes: list[str] | None, dry_run: bool, allow_dirty: bool,
        verify: bool, rollback_on_failure: bool, measure: bool = False,
        only: str | None = None) -> dict:
    kinds = [k for k in (fixes or list(PLANNERS)) if k in PLANNERS]
    changes: dict[Path, str] = {}
    notes: list[str] = []
    for k in kinds:
        c, n = PLANNERS[k](root)
        changes.update(c)
        notes += n
    if "resize" in (fixes or []):  # opt-in: it reduces image quality
        c, n = plan_resize_changes(root, changes)
        changes.update(c)
        notes += n

    if only:  # one file (textures are changed through their .import file)
        changes = {p: v for p, v in changes.items() if rel(root, p) in (only, only + ".import")}

    skipped_dirty: list[str] = []
    dirty = git_dirty(root)
    if dirty is not None and not allow_dirty:
        for p in list(changes):
            if rel(root, p) in dirty:
                skipped_dirty.append(rel(root, p))
                del changes[p]
        if skipped_dirty:
            notes.append("Skipped files with uncommitted git changes (use allow_dirty=True to override).")

    result: dict = {"dry_run": dry_run, "files_to_change": [rel(root, p) for p in changes],
                    "skipped_dirty": skipped_dirty, "notes": notes}
    if dry_run:
        result["diffs"] = make_diffs(root, changes)
        return result
    if not changes:
        result["message"] = "Nothing to change."
        return result

    baseline = run_godot(root, ["--quit"]) if verify else None
    if baseline and baseline["status"] == "skipped":
        result["message"] = "Nothing applied, changes cannot be verified. " + baseline.get("message", "")
        return result
    before = run_benchmark(root, windowed=True) if measure else None
    session = new_session()
    result["backup_session"] = session
    result["written"] = apply_changes(root, changes, session)

    if verify:
        if any(p.suffix == ".import" for p in changes):
            result["reimport"] = run_godot(root, ["--import"], timeout=600)
        after = run_godot(root, ["--quit"])
        result["verification"] = after
        if after["status"] == "skipped":
            result["warning"] = "Changes applied but NOT verified: Godot binary not found."
        else:
            def key(e):
                return re.sub(r"(res://[^:]+):\d+", r"\1", e)
            old = {key(e) for e in (baseline or {}).get("errors", [])}
            new_errors = [e for e in after["errors"] if key(e) not in old]
            result["new_errors"] = new_errors
            if new_errors and rollback_on_failure:
                result["rollback"] = rollback_session(root, session)
                result["message"] = "Verification found new errors; changes were rolled back."
                if any(p.suffix == ".import" for p in changes):
                    run_godot(root, ["--import"], timeout=600)
            else:
                result["message"] = "Applied and verified." if not new_errors else \
                    "Applied; new errors detected (rollback disabled)."
    if before is not None and "rollback" not in result:
        result["comparison"] = compare_runs(before, run_benchmark(root, windowed=True))
    return result


# --------------------------------------------------------------------------- #
# MCP tools
# --------------------------------------------------------------------------- #

@mcp.tool(annotations={"readOnlyHint": True})
def audit_project(project_path: str | None = None,
                  categories: list[str] | None = None,
                  max_findings: int = 50) -> dict:
    """Read-only audit of a Godot 4 project.

    categories: any of "textures", "materials", "shaders", "scripts", "native", "lighting",
    "settings", "instances" (default all). The last three are warnings only.
    Returns findings with file, line, severity, message, suggestion and whether
    fix_project can repair it automatically.
    """
    return audit(project_root(project_path), categories, max_findings)


@mcp.tool()
def fix_project(project_path: str | None = None,
                fixes: list[str] | None = None,
                dry_run: bool = True,
                allow_dirty: bool = False,
                verify: bool = True,
                rollback_on_failure: bool = True,
                measure: bool = False) -> dict:
    """Apply safe fixes. Defaults to a dry run that returns diffs only.

    fixes: any of "textures" (VRAM-compress textures used by 3D materials),
    "materials" (re-point duplicate .tres materials at one canonical file),
    "scripts" (load("res://...") -> preload in _process/_physics_process),
    "resize" (cap textures over 2048px; only when listed explicitly).
    On apply: files are backed up under .healer_backup/, textures are
    re-imported, the project is verified headlessly and rolled back if new
    errors appear. Files with uncommitted git changes are skipped unless
    allow_dirty=True. measure=True opens the game before and after applying
    and reports the change in frame time, VRAM and draw calls.
    """
    return fix(project_root(project_path), fixes, dry_run, allow_dirty, verify, rollback_on_failure, measure)


@mcp.tool(annotations={"readOnlyHint": True})
def verify_project(project_path: str | None = None,
                   reimport: bool = False,
                   timeout: int = 120) -> dict:
    """Run `godot --headless --path <project> --quit` and report script/scene/startup errors.
    Set reimport=True to run `--import` first."""
    root = project_root(project_path)
    res: dict = {}
    if reimport:
        res["reimport"] = run_godot(root, ["--import"], timeout=max(timeout, 600))
    res["verification"] = run_godot(root, ["--quit"], timeout=timeout)
    return res


@mcp.tool(annotations={"readOnlyHint": True})
def benchmark_project(project_path: str | None = None, seconds: int = 10,
                      windowed: bool = False, scene: str | None = None) -> dict:
    """Performance test: runs the main scene (or `scene`, a res:// path) for `seconds`
    and reports FPS, frame-time percentiles (p50/p95/p99/max), hitch count, script and
    physics time, node/orphan counts, and (windowed only) draw calls and VRAM.
    windowed=False is CPU-only and headless; windowed=True opens a game window and
    needs a display. GDExtension libraries load normally, so their cost is included in
    the totals, but per-function C++ timing needs a profiler (perf/Tracy).
    Compares against the previous run of the same mode."""
    return run_benchmark(project_root(project_path), seconds, windowed, scene)


@mcp.tool()
def rollback(project_path: str | None = None, session: str | None = None) -> dict:
    """Restore files from a backup session (default: the most recent one)."""
    return rollback_session(project_root(project_path), session)


def main() -> None:
    if os.environ.get("MCP_TRANSPORT", "stdio") == "http":
        mcp.run(transport="http",
                host=os.environ.get("MCP_HOST", "127.0.0.1"),
                port=int(os.environ.get("MCP_PORT", "8000")))
    else:
        mcp.run()


if __name__ == "__main__":
    main()
