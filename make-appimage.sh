#!/bin/sh
# Run in the project folder after build.py
set -e
[ -x dist/Anscolouis/Anscolouis ] || { echo "Run build.py first"; exit 1; }
rm -rf build/AppDir
mkdir -p build/AppDir
cp -a dist/Anscolouis/. build/AppDir/
cp assets/icon-256.png build/AppDir/anscolouis.png
ln -s Anscolouis build/AppDir/AppRun
cat > build/AppDir/anscolouis.desktop <<DESK
[Desktop Entry]
Type=Application
Name=Anscolouis
Exec=Anscolouis
Icon=anscolouis
Categories=Development;
DESK
tool=build/appimagetool
[ -x $tool ] || { curl -fL -o $tool https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage; chmod +x $tool; }
ARCH=x86_64 $tool --appimage-extract-and-run build/AppDir dist/Anscolouis-x86_64.AppImage
echo "Built dist/Anscolouis-x86_64.AppImage"
