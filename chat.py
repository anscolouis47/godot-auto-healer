"""Chat backend for the dashboard: bring-your-own API key, several providers (stdlib only).

The model gets READ-ONLY tools (audit, preview fixes, benchmark, verify). It can never
apply fixes: that is a button the user presses in the Fixes view.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import server as S

# name: (base URL, key environment variable). All but anthropic speak the OpenAI format.
PROVIDERS = {
    "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "deepseek": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    "ollama": ("http://localhost:11434/v1", ""),  # runs on your computer, no key
}
NOT_CHAT = ("embed", "whisper", "tts", "audio", "image", "moderation", "realtime",
            "dall-e", "transcribe", "guard", "sora", "veo", "imagen")
KEYFILE = Path.home() / ".godot-healer-key"
SERVICE = "godot-auto-healer"
FALLBACK_MODELS = [
    {"id": "claude-haiku-5-5", "name": "Haiku 5.5 · fastest, cheapest"},
    {"id": "claude-sonnet-5-5", "name": "Sonnet 5.5 · best balance for coding"},
    {"id": "claude-opus-5-5", "name": "Opus 5.5 · hardest problems"},
    {"id": "claude-fable-5-2", "name": "Fable 5.2 · top tier"},
]
MAX_ROUNDS = 8

SYSTEM = (
    "You are the assistant inside Godot Auto-Healer, a tool for Godot 4 projects "
    "(GDScript and GDExtension C++). Reply to greetings and general questions directly, "
    "without tools. For questions about the user's project, inspect it first; do not guess. You cannot change files: if fixes would help, run "
    "preview_fixes and tell the user to review and press Apply in the Fixes tab. "
    "Headless benchmarks measure CPU only, so do not quote their FPS as real. "
    "Keep answers short and concrete, with file paths and line numbers."
)

TOOLS = [
    {"name": "audit_project", "description": "Read-only audit: textures, materials, shaders, GDScript hot loops, C++ GDExtension hot paths, lighting, render settings, repeated objects.",
     "input_schema": {"type": "object", "properties": {"categories": {"type": "array", "items": {"type": "string", "enum": ["textures", "materials", "shaders", "scripts", "native", "lighting", "settings", "instances"]}}}}},
    {"name": "preview_fixes", "description": "Dry run of the automatic fixes; returns diffs, changes nothing.",
     "input_schema": {"type": "object", "properties": {"fixes": {"type": "array", "items": {"type": "string", "enum": ["textures", "materials", "scripts", "resize"]}}}}},
    {"name": "benchmark", "description": "Run the main scene and report frame times and engine monitors. windowed=true opens the game (real GPU numbers).",
     "input_schema": {"type": "object", "properties": {"seconds": {"type": "integer"}, "windowed": {"type": "boolean"}}}},
    {"name": "verify_project", "description": "Run headless Godot and report script/scene/load errors.",
     "input_schema": {"type": "object", "properties": {}}},
]


# ---- key storage ---------------------------------------------------------- #

def _keyring():
    try:
        import keyring  # optional
        return keyring
    except Exception:
        return None


def _keyfile(provider: str) -> Path:
    return KEYFILE if provider == "anthropic" else KEYFILE.with_name(f"{KEYFILE.name}-{provider}")


def get_key(provider: str) -> tuple[str | None, str]:
    if provider == "ollama":
        return "ollama", "local"
    env = PROVIDERS[provider][1]
    if os.environ.get(env):
        return os.environ[env], "environment"
    kr = _keyring()
    if kr:
        try:
            k = kr.get_password(SERVICE, provider)
            if k:
                return k, "system keychain"
        except Exception:
            pass
    if _keyfile(provider).is_file():
        return _keyfile(provider).read_text().strip(), "local file (chmod 600)"
    return None, ""


def set_key(key: str, provider: str = "anthropic") -> None:
    key = key.strip()
    if provider not in PROVIDERS or provider == "ollama":
        raise ValueError("That provider does not take a key.")
    if not key:
        raise ValueError("Paste a key first.")
    if provider == "anthropic" and not key.startswith("sk-ant-"):
        raise ValueError("That does not look like an Anthropic API key (should start with sk-ant-).")
    kr = _keyring()
    if kr:
        try:
            kr.set_password(SERVICE, provider, key)
            _keyfile(provider).unlink(missing_ok=True)
            return
        except Exception:
            pass
    fd = os.open(_keyfile(provider), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)


def clear_key(provider: str = "anthropic") -> None:
    kr = _keyring()
    if kr:
        try:
            kr.delete_password(SERVICE, provider)
        except Exception:
            pass
    _keyfile(provider).unlink(missing_ok=True)


def key_status() -> dict:
    found = {p: get_key(p)[1] for p in PROVIDERS if p != "ollama" and get_key(p)[0]}
    return {"has_key": bool(found), "providers": found}


# ---- API ------------------------------------------------------------------ #

def _call(provider: str, path: str, payload: dict | None, key: str, timeout: int = 180, retries: int = 2) -> dict:
    headers = {"content-type": "application/json", "user-agent": "godot-auto-healer/0.2"}
    if provider == "anthropic":
        headers |= {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:
        headers["authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        PROVIDERS[provider][0] + path,
        data=None if payload is None else json.dumps(payload).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (500, 502, 503) and retries:  # provider busy: wait, then try again
            time.sleep(3)
            return _call(provider, path, payload, key, timeout, retries - 1)
        try:
            body = json.load(e)
            msg = (body[0] if isinstance(body, list) else body)["error"]["message"]
        except Exception:
            msg = ""
        raise RuntimeError(f"{provider} API error {e.code}: {msg or e.reason}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Cannot reach {provider}: {e.reason}") from None


def models() -> list[dict]:
    """Models from every provider that has a key (plus Ollama if it is running)."""
    out = []
    for p in PROVIDERS:
        key, _ = get_key(p)
        if not key:
            continue
        try:
            data = _call(p, "/models?limit=100" if p == "anthropic" else "/models",
                         None, key, 15).get("data", [])
        except Exception:
            data = FALLBACK_MODELS if p == "anthropic" else []
        ids = [m["id"] for m in data if not any(x in m["id"].lower() for x in NOT_CHAT)]
        if p == "gemini":  # drop the "models/" prefix and list Flash models first
            ids = [i.removeprefix("models/") for i in ids]
            ids.sort(key=lambda i: ("flash" not in i, not i.startswith("gemini")))
        if p == "openrouter":
            ids.sort(key=lambda i: (not i.endswith(":free"), i))
        out += [{"id": f"{p}:{i}", "name": i, "provider": p} for i in ids]
    return out


def run_tool(name: str, inp: dict, root: Path) -> dict:
    if name == "audit_project":
        return S.audit(root, inp.get("categories"), 40)
    if name == "preview_fixes":
        r = S.fix(root, inp.get("fixes"), True, True, False, False)
        r["diffs"] = [{"file": d["file"], "diff": d["diff"][:1500]} for d in r.get("diffs", [])[:6]]
        return r
    if name == "benchmark":
        return S.run_benchmark(root, int(inp.get("seconds", 10)), bool(inp.get("windowed")))
    if name == "verify_project":
        return S.run_godot(root, ["--quit"])
    raise ValueError(f"unknown tool {name}")


def _fit(result: dict, limit: int = 12000) -> str:
    """JSON within the size limit. Drops whole findings (least severe first) instead of cutting one in half."""
    text = json.dumps(result, default=str)
    if len(text) > limit and result.get("findings"):
        result = dict(result, findings=list(result["findings"]))
        while len(text) > limit and result["findings"]:
            result["findings"].pop()
            result["truncated"] = result.get("truncated", 0) + 1
            text = json.dumps(result, default=str)
    return text[:limit]


def _run(name: str, inp: dict, root: Path) -> tuple[str, bool]:
    try:
        return _fit(run_tool(name, inp, root)), False
    except Exception as e:
        return f"{type(e).__name__}: {e}", True


def _chat_openai(provider: str, model: str, key: str, msgs: list, system: str, root: Path) -> dict:
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                               "parameters": t["input_schema"]}} for t in TOOLS]
    msgs = [{"role": "system", "content": system}, *msgs]
    steps, tin, tout = [], 0, 0
    for _ in range(MAX_ROUNDS):
        r = _call(provider, "/chat/completions",
                  {"model": model, "messages": msgs, "tools": tools}, key)
        usage = r.get("usage") or {}
        tin += usage.get("prompt_tokens", 0)
        tout += usage.get("completion_tokens", 0)
        m = r["choices"][0]["message"]
        msgs.append(m)  # sent back unchanged: some providers need their extra fields
        if not m.get("tool_calls"):
            return {"reply": m.get("content") or "", "steps": steps,
                    "usage": {"input": tin, "output": tout}}
        for c in m["tool_calls"]:
            name = c["function"]["name"]
            try:
                inp = json.loads(c["function"].get("arguments") or "{}")
                content, _err = _run(name, inp, root)
            except ValueError:
                inp, content = {}, "Invalid JSON arguments."
            steps.append({"tool": name, "input": inp})
            msgs.append({"role": "tool", "tool_call_id": c["id"], "content": content})
    return {"reply": "Stopped after too many tool rounds. Ask again more narrowly.",
            "steps": steps, "usage": {"input": tin, "output": tout}}


IMG_RE = re.compile(r"^data:(image/(?:png|jpeg|webp|gif));base64,([A-Za-z0-9+/=]+)$")


def _images(m: dict) -> list[tuple[str, str]]:
    out = []
    for u in (m.get("images") or [])[:4]:
        mm = IMG_RE.match(u) if isinstance(u, str) else None
        if mm and len(mm.group(2)) < 7_000_000:
            out.append((mm.group(1), mm.group(2)))
    return out


def _content(provider: str, text: str, imgs: list):
    if not imgs:
        return text
    if provider == "anthropic":
        blocks = [{"type": "image", "source": {"type": "base64", "media_type": mt, "data": d}} for mt, d in imgs]
    else:
        blocks = [{"type": "image_url", "image_url": {"url": f"data:{mt};base64,{d}"}} for mt, d in imgs]
    return blocks + [{"type": "text", "text": text}]


def chat(messages: list, model: str | None, root: Path) -> dict:
    try:
        return _chat(messages, model, root)
    except RuntimeError as e:
        last = messages[-1] if messages else {}
        if isinstance(last, dict) and last.get("images"):
            raise RuntimeError(f"{e}. If this model cannot read images, pick a vision-capable model "
                               "(for example a Claude, GPT-4o or Gemini model).") from None
        raise


def _chat(messages: list, model: str | None, root: Path) -> dict:
    provider, _, model = (model or "").partition(":")
    if provider not in PROVIDERS or not model:
        raise ValueError("Pick a model first. Add an API key in Settings.")
    key, _ = get_key(provider)
    if not key:
        raise ValueError(f"No {provider} API key set. Add one in Settings.")
    clean = [m for m in messages
             if isinstance(m, dict) and m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
    if not clean or clean[-1]["role"] != "user":
        raise ValueError("Nothing to answer.")
    keep = {i for i, m in enumerate(clean) if m["role"] == "user" and _images(m)}
    keep = set(sorted(keep)[-2:])  # images cost tokens: resend only the last two screenshots
    msgs = [{"role": m["role"], "content": _content(provider, m["content"], _images(m)) if i in keep else m["content"]}
            for i, m in enumerate(clean)]
    steps, tin, tout = [], 0, 0
    system = SYSTEM + f"\nProject: {root}"
    if provider != "anthropic":
        return _chat_openai(provider, model, key, msgs, system, root)
    for _ in range(MAX_ROUNDS):
        r = _call(provider, "/messages", {"model": model, "max_tokens": 2500, "system": system,
                                "tools": TOOLS, "messages": msgs}, key)
        tin += r.get("usage", {}).get("input_tokens", 0)
        tout += r.get("usage", {}).get("output_tokens", 0)
        msgs.append({"role": "assistant", "content": r["content"]})
        uses = [b for b in r["content"] if b.get("type") == "tool_use"]
        if not uses:
            text = "".join(b.get("text", "") for b in r["content"] if b.get("type") == "text")
            return {"reply": text, "steps": steps, "usage": {"input": tin, "output": tout}}
        results = []
        for u in uses:
            steps.append({"tool": u["name"], "input": u["input"]})
            content, err = _run(u["name"], u["input"], root)
            results.append({"type": "tool_result", "tool_use_id": u["id"], "content": content, "is_error": err})
        msgs.append({"role": "user", "content": results})
    return {"reply": "Stopped after too many tool rounds. Ask again more narrowly.",
            "steps": steps, "usage": {"input": tin, "output": tout}}
