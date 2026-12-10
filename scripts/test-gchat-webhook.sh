#!/usr/bin/env bash
# ==============================================================================
# Helper: Send a Quick Verification Card to Your Google Chat Incoming Webhook
# ==============================================================================
set -eo pipefail

WEBHOOK_URL="${1:-${GCHAT_WEBHOOK_URL:-}}"
if [ -z "$WEBHOOK_URL" ]; then
    echo "Usage: bash scripts/test-gchat-webhook.sh \"https://chat.googleapis.com/v1/spaces/...\""
    exit 1
fi

HTTP_CODE=$(curl -s -o /tmp/gchat-test-resp.json -w "%{http_code}" --connect-timeout 15 \
    -H "Content-Type: application/json; charset=UTF-8" \
    -X POST \
    -d '{"text":"Test message from AWS Ops Agent Google Chat integration helper."}' \
    "$WEBHOOK_URL")

echo "HTTP Status: ${HTTP_CODE}"
cat /tmp/gchat-test-resp.json
echo ""
rm -f /tmp/gchat-test-resp.json
