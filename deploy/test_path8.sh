#!/usr/bin/env bash
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
echo "SCRIPT_DIR: $SCRIPT_DIR"
PROFILE_SOURCE="$SCRIPT_DIR/../app/sandbox/apparmor-profile"
echo "PROFILE_SOURCE: $PROFILE_SOURCE"

if [ -f "$PROFILE_SOURCE" ]; then
    echo "FILE EXISTS"
else
    echo "FILE NOT FOUND"
fi
