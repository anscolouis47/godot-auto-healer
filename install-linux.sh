#!/usr/bin/env bash
# Install the built app for the current user and add it to the app menu / dash.
# Usage: python build.py && ./install-linux.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
src="$here/dist/Anscolouis"
[ -x "$src/Anscolouis" ] || { echo "Build first:  python build.py"; exit 1; }
dest="$HOME/.local/opt/Anscolouis"
mkdir -p "$HOME/.local/opt" "$HOME/.local/share/applications" "$HOME/.local/share/icons/hicolor/256x256/apps"
rm -rf "$dest" && cp -r "$src" "$dest"
cp "$here/assets/icon-256.png" "$HOME/.local/share/icons/hicolor/256x256/apps/anscolouis.png"
cat > "$HOME/.local/share/applications/anscolouis.desktop" <<D
[Desktop Entry]
Type=Application
Name=Anscolouis Godot Auto-Healer
Comment=Audit, fix and benchmark Godot 4 projects
Exec=$dest/Anscolouis
Icon=anscolouis
Terminal=false
Categories=Development;
StartupWMClass=anscolouis
D
desk="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
if [ -d "$desk" ] && [ "$desk" != "$HOME" ]; then
  cp "$HOME/.local/share/applications/anscolouis.desktop" "$desk/"
  chmod +x "$desk/anscolouis.desktop"
  gio set "$desk/anscolouis.desktop" metadata::trusted true 2>/dev/null || true
fi
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
gtk-update-icon-cache -f "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
echo "Installed. Search for 'Anscolouis' in your app menu."
