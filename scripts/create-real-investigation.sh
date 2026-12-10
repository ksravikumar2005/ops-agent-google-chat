#!/usr/bin/env bash
# ==============================================================================
# Helper: Trigger a Real AWS Ops Agent Investigation (Outbound -> Google Chat)
# ==============================================================================
set -eo pipefail

TITLE="${1:-Investigate High Latency Anomaly on Checkout Service}"
DESCRIPTION="${2:-CloudWatch metrics indicate elevated p99 latency and 5xx errors on ALB target group.}"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region 2>/dev/null || echo 'us-east-1')}}"

CLI_BIN="aws devops-agent"
if aws ops-agent help &>/dev/null; then
    CLI_BIN="aws ops-agent"
elif ! aws devops-agent help &>/dev/null && aws aidevops help &>/dev/null; then
    CLI_BIN="aws aidevops"
fi

AGENT_SPACE_ID="${AGENT_SPACE_ID:-}"
if [ -z "$AGENT_SPACE_ID" ]; then
    AGENT_SPACE_ID=$($CLI_BIN list-agent-spaces --region "$REGION" --query "agentSpaces[0].agentSpaceId" --output text 2>/dev/null || echo "")
fi

if [ -z "$AGENT_SPACE_ID" ] || [ "$AGENT_SPACE_ID" = "None" ]; then
    echo "[ERROR] Could not auto-detect AGENT_SPACE_ID. Export AGENT_SPACE_ID and retry."
    exit 1
fi

CLIENT_TOKEN="gchat-manual-$(date +%s)-$RANDOM"
echo "Triggering AWS Ops Agent investigation in space '${AGENT_SPACE_ID}' (${REGION})..."
$CLI_BIN create-backlog-task \
    --agent-space-id "$AGENT_SPACE_ID" \
    --task-type "INVESTIGATION" \
    --title "$TITLE" \
    --description "$DESCRIPTION" \
    --priority "HIGH" \
    --client-token "$CLIENT_TOKEN" \
    --region "$REGION"

echo "Done! Check your Google Chat Space in 15-30 seconds for the live Cards v2 thread."
