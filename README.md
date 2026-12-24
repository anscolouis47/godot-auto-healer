# Anscolouis · Godot Auto-Healer

A free desktop app that checks Godot 4 projects for performance problems and walks you through them one at a time, with a helpful monkey.

## What it does

- Audits textures, materials, shaders, scripts, lighting and project settings.
- Shows each automatic change before making it, backs up the files and lets you undo.
- Benchmarks your game and explains the numbers.
- Optional AI chat using your own API key, or Ollama on your computer.
- Also works as an MCP server.

## Download (Linux, x86_64)

Get the AppImage from the [Releases page](../../releases), then:

```bash
chmod +x Anscolouis-x86_64.AppImage
./Anscolouis-x86_64.AppImage
```

You need Godot 4 installed to verify and benchmark projects. For the monkey’s voice, install `espeak-ng`.

## Run from source

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-desktop.txt
.venv/bin/python dashboard.py
```

## Before you apply fixes

Commit your project to git first. The app makes its own backups, but it is early software (v0.1).

## License

MIT. See [LICENSE](LICENSE).
