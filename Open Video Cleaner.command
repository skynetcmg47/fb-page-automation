#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
. ./macos-env.sh
if [ ! -x .venv/bin/python ]; then
    printf 'Run setup-macos.command first.\n' >&2
    exit 1
fi
exec .venv/bin/python -m video_processor.launcher "$@"
