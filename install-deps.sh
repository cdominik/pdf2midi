#!/bin/sh
# Install what pdf2midi needs: poppler (pdftoppm), Audiveris, and the
# English text-recognition data Audiveris uses to tell lyrics from music.
# Usage: sh install-deps.sh [audiveris-version]
set -e
VER="${1:-5.11.0}"
BASE="https://github.com/Audiveris/audiveris/releases/download/$VER"
TESS="https://github.com/tesseract-ocr/tessdata/raw/4.1.0/eng.traineddata"
OS="$(uname -s)"
ARCH="$(uname -m)"

say() { printf '==> %s\n' "$*"; }

if command -v pdftoppm >/dev/null 2>&1; then
    say "poppler: already installed"
elif [ "$OS" = Darwin ]; then
    command -v brew >/dev/null 2>&1 || { echo "Homebrew is needed to install poppler: https://brew.sh"; exit 1; }
    say "poppler: installing with Homebrew"
    brew install poppler
else
    echo "Please install poppler first, e.g.:  sudo apt install poppler-utils"; exit 1
fi

if [ "$OS" = Darwin ]; then
    APP="/Applications/Audiveris.app"
    [ -d "$APP" ] || APP="$HOME/Applications/Audiveris.app"
    if [ -d "$APP" ]; then
        say "Audiveris: already installed in $APP"
    else
        [ "$ARCH" = arm64 ] && A=arm64 || A=x86_64
        TMP="$(mktemp -d)"
        say "Audiveris $VER: downloading (85 MB)"
        curl -fL --progress-bar -o "$TMP/audiveris.dmg" "$BASE/Audiveris-$VER-macosx-$A.dmg"
        say "Audiveris: installing (this accepts its AGPL licence prompt)"
        yes | PAGER=cat hdiutil attach -nobrowse -readonly -mountpoint "$TMP/mnt" "$TMP/audiveris.dmg" >/dev/null
        DEST=/Applications
        [ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }
        cp -R "$TMP/mnt/Audiveris.app" "$DEST/"
        hdiutil detach "$TMP/mnt" >/dev/null
        rm -rf "$TMP"
        say "Audiveris: installed in $DEST"
    fi
    DATA="$HOME/Library/Application Support/AudiverisLtd/audiveris/tessdata"
else
    if command -v Audiveris >/dev/null 2>&1 || command -v audiveris >/dev/null 2>&1 || [ -x /opt/audiveris/bin/Audiveris ]; then
        say "Audiveris: already installed"
    else
        echo "Please install Audiveris $VER from"
        echo "  https://github.com/Audiveris/audiveris/releases/tag/$VER"
        echo "(a .deb for Ubuntu is provided), then run this again."
        exit 1
    fi
    DATA="${XDG_DATA_HOME:-$HOME/.local/share}/AudiverisLtd/audiveris/tessdata"
fi

if [ -s "$DATA/eng.traineddata" ]; then
    say "text recognition data: already installed"
else
    say "text recognition data: downloading (23 MB)"
    mkdir -p "$DATA"
    curl -fL --progress-bar -o "$DATA/eng.traineddata" "$TESS"
fi
say "done"
