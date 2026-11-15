#!/usr/bin/env bash
# Get absolute path of the script  
ABSOLUTE_SCRIPT="$(readlink -f "$0")"
echo "ABSOLUTE_SCRIPT: $ABSOLUTE_SCRIPT"

# Go to the directory containing the script
SCRIPT_DIR="$(dirname "$ABSOLUTE_SCRIPT")"
echo "SCRIPT_DIR: $SCRIPT_DIR"

# From script dir, go two levels up to project root, then app/sandbox/apparmor-profile
# From deploy/ go up to AI-Agent-Platform (..), then app/sandbox/apparmor-profile
PROFILE_SOURCE="$SCRIPT_DIR/../app/sandbox/apparmor-profile"
echo "PROFILE_SOURCE: $PROFILE_SOURCE"

# Verify the file exists
if [ -f "$PROFILE_SOURCE" ]; then
    echo "FILE EXISTS: $PROFILE_SOURCE"
else
    echo "FILE NOT FOUND: $PROFILE_SOURCE"
    
    # Also try the full absolute path
    FULL_PROFILE="/home/ali/Desktop/AI-Agent-Platform-final/AI-Agent-Platform/app/sandbox/apparmor-profile"
    if [ -f "$FULL_PROFILE" ]; then
        echo "FULL PROFILE EXISTS: $FULL_PROFILE"
    fi
fi
