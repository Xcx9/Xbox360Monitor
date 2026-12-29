#!/bin/sh
set -eu
cd "$(dirname "$0")"
lib="$PWD/.venv/qt-runtime/usr/lib/$(uname -m)-linux-gnu"
if [ -d "$lib" ]; then
    export LD_LIBRARY_PATH="$lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
exec .venv/bin/python Xbox360.py "$@"
