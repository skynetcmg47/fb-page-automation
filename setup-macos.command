#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
. ./macos-env.sh
if ! command -v brew >/dev/null 2>&1; then
    printf 'Homebrew required. Install Homebrew, then run this setup again.\n' >&2
    exit 1
fi
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1
missing=()
for formula in python@3.13 python-tk@3.13 ffmpeg scrcpy tesseract; do
    if ! brew list --versions "$formula" >/dev/null 2>&1; then
        missing+=("$formula")
    fi
done
if [ "${#missing[@]}" -gt 0 ]; then
    brew install "${missing[@]}"
fi
if ! command -v node >/dev/null 2>&1; then
    brew install node
fi
node -e 'const [major, minor] = process.versions.node.split(".").map(Number); if (major < 22 || (major === 22 && minor < 12)) throw new Error("Node.js 22.12+ required for macros. Upgrade Node.js, then rerun setup.")'
python="$(brew --prefix python@3.13)/bin/python3.13"
"$python" -m venv .venv
.venv/bin/python -m pip install -e '.[desktop]'
.venv/bin/python -m video_processor.launcher --check
printf '\nSetup complete. Open android-tools.command to start.\n'
