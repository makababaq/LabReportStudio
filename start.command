#!/bin/bash
set -e
cd -- "$(dirname "$0")"
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"

if [[ ! -x .venv/bin/python ]]; then
    if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
        echo 'Install Python 3.11 or newer and make python3 available on PATH.' >&2
        exit 1
    fi
    if ! python3 -m venv .venv; then
        echo 'Could not create the project .venv. Check the Python output above.' >&2
        exit 1
    fi
fi

if ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
    echo 'The project .venv could not run Python 3.11 or newer. Recreate .venv and try again.' >&2
    exit 1
fi
source .venv/bin/activate
exec .venv/bin/python -m backend.launcher
