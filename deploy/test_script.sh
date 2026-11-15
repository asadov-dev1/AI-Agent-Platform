#!/usr/bin/env bash
SOURCE="${BASH_SOURCE[0]}"
DIR="$(cd "$(dirname "$SOURCE")" && pwd)"
echo "DIR: $DIR"
PROFILE_SOURCE="$(cd "$(dirname "$SOURCE")/../app/sandbox/apparmor-profile" && pwd)/apparmor-profile"
echo "PROFILE_SOURCE: $PROFILE_SOURCE"
