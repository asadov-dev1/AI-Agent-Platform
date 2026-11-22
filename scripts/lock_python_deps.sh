#!/usr/bin/env bash
# Regenerate the hash-pinned Python locks from requirements*.txt.
#
#   scripts/lock_python_deps.sh            # re-resolve with current versions
#   scripts/lock_python_deps.sh --upgrade  # deliberately take newer versions
#
# requirements.txt / requirements-dev.txt stay the human-edited inputs. The
# locks (requirements.lock, requirements-dev.lock) are what every image and CI
# job installs, with `pip install --require-hashes --no-deps`, so a build only
# changes its dependency set when someone re-runs this script and commits the
# result. Resolution runs in the same base image as the Dockerfile
# (python:3.12-slim, linux/amd64): that is the supported runtime.
# requirements-build.lock pins the setuptools/wheel used to build the few
# sdist-only packages (see SDIST_ONLY in the Dockerfile).
# Without --upgrade, versions already in the locks are kept where possible.
set -euo pipefail
cd "$(dirname "$0")/.."
UPGRADE=""
[ "${1:-}" = "--upgrade" ] && UPGRADE="--upgrade"
PIP_TOOLS_VERSION=7.5.2
BASE="$(sed -n 's/^FROM \(python:[^ ]*\) AS builder/\1/p' Dockerfile)"
[ -n "$BASE" ] || { echo "cannot read builder base image from Dockerfile" >&2; exit 2; }

docker run --rm --platform linux/amd64 -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD:/src" -w /src "$BASE" sh -euc "
    pip install -q --user --disable-pip-version-check --no-warn-script-location pip-tools==$PIP_TOOLS_VERSION
    export PATH=/tmp/.local/bin:\$PATH
    opts='-q --generate-hashes --allow-unsafe --strip-extras --no-emit-index-url $UPGRADE'
    pip-compile \$opts -o requirements.lock requirements.txt
    # The dev lock is constrained by the prod lock so shared packages are identical.
    pip-compile \$opts -c requirements.lock -o requirements-dev.lock requirements-dev.txt
    pip-compile \$opts -o requirements-build.lock requirements-build.txt
  "
python3 scripts/check_python_lock.py
