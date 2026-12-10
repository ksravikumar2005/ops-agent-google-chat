#!/usr/bin/env bash
# Wrapper script for AWS CloudShell 1-line setup
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "${SCRIPT_DIR}/setup-gchat-integration.sh" "$@"
