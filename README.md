# Anscolouis · Godot Auto-Healer

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-horizontal-dark-bg.svg">
    <img src="assets/logo-horizontal-light-bg.svg" alt="Anscolouis logo" width="420">
  </picture>
</p>

<p align="center">
  <img src="docs/screenshot-1.png" alt="Anscolouis app screen" width="800">
</p>

<p align="center">
  <img src="docs/screenshot-2.png" alt="Another Anscolouis app screen" width="800">
</p>

<p align="center">
  <img src="docs/screenshot-3.png" alt="A third Anscolouis app screen" width="800">
</p>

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

## Download (Windows, 64-bit, untested)

Download the zip from the [Releases page](https://github.com/anscolouis47/godot-auto-healer/releases), extract it all, open the `Anscolouis` folder and run `Anscolouis.exe`. You need Godot 4 installed. Windows may show a security warning because the app is not signed.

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
