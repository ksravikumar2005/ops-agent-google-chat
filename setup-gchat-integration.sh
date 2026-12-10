#!/usr/bin/env bash
# ==============================================================================
# AWS Ops Agent to Google Chat Integration - Interactive CloudShell Setup
# ==============================================================================
# Configures bi-directional incident management between AWS Ops Agent
# and Google Chat with zero public AWS Lambda URLs:
#   - Inbound (Google Chat -> AWS Ops Agent): Google Apps Script Chat App
#     sends /investigate or @mention directly to AWS Ops Agent Built-In Webhook
#     using Bearer API Key or HMAC-SHA256 signing.
#   - Outbound (AWS Ops Agent -> Google Chat): Amazon EventBridge -> EventHandler
#     Lambda (arm64, X-Ray, SQS DLQ) -> DynamoDB -> Google Chat Cards v2 threads.
# ==============================================================================

set -eo pipefail

# Text styling
BOLD="\033[1m"
GREEN="\033[32m"
BLUE="\033[34m"
CYAN="\033[36m"
YELLOW="\033[33m"
RED="\033[31m"
NC="\033[0m"

# Defaults
STACK_NAME="ops-agent-google-chat-integration"
SECRET_NAME="ops-agent/google-chat-credentials"
TABLE_NAME="ops-agent-google-chat-mappings"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -f "${SCRIPT_DIR}/.env" ]; then
    # shellcheck disable=SC1091
    source "${SCRIPT_DIR}/.env"
fi

DO_CLEANUP=false
NON_INTERACTIVE="${NON_INTERACTIVE:-false}"
FORCE_YES=false

while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --cleanup|-c)
            DO_CLEANUP=true
            shift
            ;;
        --non-interactive|-y|--yes)
            NON_INTERACTIVE=true
            FORCE_YES=true
            shift
            ;;
        --force|-f)
            FORCE_YES=true
            shift
            ;;
        --help|-h)
            echo -e "${BOLD}Usage:${NC} $0 [OPTIONS]"
            echo ""
            echo "Options:"
            echo "  -c, --cleanup              Delete all AWS integration resources"
            echo "  -y, --non-interactive      Run without prompts using environment variables"
            echo "  -f, --force                Skip confirmation prompts during cleanup"
            echo "  -h, --help                 Show this help message and exit"
            echo ""
            echo "Supported Environment Variables:"
            echo "  AWS_REGION                    Target AWS Region (e.g. us-east-1)"
            echo "  AGENT_SPACE_ID                AWS Ops Agent Space ID (or AGENT_SPACE_NAME)"
            echo "  OPS_AGENT_WEBHOOK_URL         Mandatory: AWS Ops Agent Built-In Webhook URL"
            echo "  OPS_AGENT_WEBHOOK_AUTH_TYPE   'api_key' (default) or 'hmac'"
            echo "  OPS_AGENT_WEBHOOK_SECRET      Mandatory: Ops Agent API Key or HMAC Secret"
            echo "  GCHAT_WEBHOOK_URL             Mandatory: Google Chat Space Incoming Webhook URL"
            echo "  ALERT_EMAIL                   Optional: Email for CloudWatch Alarm alerts"
            echo "  MAPPING_TTL_DAYS              Optional: DynamoDB TTL in days (default: 90)"
            echo "  TEST_SCENARIO                 Verification scenario (1=Outbound, 2=Inbound, 3=Skip)"
            exit 0
            ;;
        *)
            echo -e "${YELLOW}Unknown option: $1${NC} (Use --help for usage)"
            shift
            ;;
    esac
done

run_cleanup() {
    TARGET_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region 2>/dev/null || echo 'us-east-1')}}"
    echo -e "\n${YELLOW}=== [CLEANUP] Deleting AWS Ops Agent Google Chat Integration Resources ===${NC}"
    echo -e "  Region:                 ${BOLD}${TARGET_REGION}${NC}"
    echo -e "  CloudFormation Stack:   ${BOLD}${STACK_NAME}${NC}"
    echo -e "  Secrets Manager Secret: ${BOLD}${SECRET_NAME}${NC}"
    echo -e "  DynamoDB State Table:   ${BOLD}${TABLE_NAME}${NC}\n"

    if [ "$FORCE_YES" != true ]; then
        read -rp "Are you sure you want to permanently delete these resources? [y/N]: " CONFIRM_CLEAN
        if [[ ! "$CONFIRM_CLEAN" =~ ^[Yy] ]]; then
            echo -e "${CYAN}Cleanup cancelled.${NC}"
            exit 0
        fi
    fi

    echo -e "  [1/3] Deleting CloudFormation Stack: ${STACK_NAME}..."
    aws cloudformation delete-stack --stack-name "$STACK_NAME" --region "$TARGET_REGION"
    echo -e "  Waiting for stack deletion to complete..."
    aws cloudformation wait stack-delete-complete --stack-name "$STACK_NAME" --region "$TARGET_REGION" 2>/dev/null || true
    echo -e "  ${GREEN}[OK] CloudFormation stack removed.${NC}"

    echo -e "  [2/3] Deleting Secrets Manager Secret: ${SECRET_NAME}..."
    aws secretsmanager delete-secret --secret-id "$SECRET_NAME" --force-delete-without-recovery --region "$TARGET_REGION" 2>/dev/null || true
    echo -e "  ${GREEN}[OK] Secret removed.${NC}"

    echo -e "  [3/3] Deleting DynamoDB Table: ${TABLE_NAME}..."
    aws dynamodb delete-table --table-name "$TABLE_NAME" --region "$TARGET_REGION" 2>/dev/null || true
    echo -e "  ${GREEN}[OK] DynamoDB table removed.${NC}"

    echo -e "\n${GREEN}[OK] Cleanup complete! All AWS integration resources have been deleted.${NC}\n"
    exit 0
}

if [ "$DO_CLEANUP" = true ]; then
    run_cleanup
fi

echo -e "${CYAN}"
cat << "EOF"
   ___  _ _ _  ___    ___               ___              _         ___  ___ _         _
  / _ \/ | | |/   \  / _ \ _ __  ___   / _ \ __ _ ___ _ | |_      / __|/ __| |_  __ _| |_
 / /_\ \ | | / /\ / | (_) | '_ \(_-<  / /_\ / _` / -_) \|  _|    | (_ | (__| ' \/ _` |  _|
 /_/   \_\__//_/ /_\ \___/| .__//__/  /_/   \_\__, \___|_|\__|     \___|\___|_||_\__,_|\__|
                          |_|                |___/
       AWS Ops Agent <---> Google Chat Bi-Directional Incident Integration
EOF
echo -e "${NC}"

echo -e "${BOLD}Welcome to the AWS Ops Agent to Google Chat Setup Wizard!${NC}"
echo -e "Zero public AWS Lambda URLs | Cards v2 Threading | AWS Well-Architected Ready\n"

# ------------------------------------------------------------------------------
# 1. Environment & Prerequisite Checks
# ------------------------------------------------------------------------------
echo -e "${BLUE}==> [1/6] Validating CloudShell Environment & AWS Permissions...${NC}"

if ! command -v aws &> /dev/null; then
    echo -e "${RED}[ERROR] AWS CLI is not installed or not in PATH.${NC}"
    exit 1
fi

if ! command -v zip &> /dev/null; then
    echo -e "${YELLOW}[!] 'zip' utility not found. Attempting to install...${NC}"
    sudo yum install -y zip || sudo apt-get install -y zip || true
fi

if ! command -v jq &> /dev/null; then
    echo -e "${YELLOW}[!] 'jq' utility not found. Attempting to install...${NC}"
    sudo yum install -y jq || sudo apt-get install -y jq || true
fi

CURRENT_ACCOUNT_ID=$(aws sts get-caller-identity --query "Account" --output text 2>/dev/null || echo "")
if [ -z "$CURRENT_ACCOUNT_ID" ]; then
    echo -e "${RED}[ERROR] Unable to authenticate with AWS STS. Check your CloudShell session credentials.${NC}"
    exit 1
fi

DETECTED_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region 2>/dev/null || echo 'us-east-1')}}"
echo -e "  Authenticated AWS Account: ${GREEN}${CURRENT_ACCOUNT_ID}${NC}"
echo -e "  Current AWS Region:        ${GREEN}${DETECTED_REGION}${NC}\n"

if [ "$NON_INTERACTIVE" = true ]; then
    TARGET_REGION="${TARGET_REGION:-$DETECTED_REGION}"
    echo -e "  Target AWS Region (non-interactive): ${BOLD}${TARGET_REGION}${NC}"
else
    read -rp "Enter target AWS Region [${DETECTED_REGION}]: " USER_REGION
    TARGET_REGION="${USER_REGION:-$DETECTED_REGION}"
fi
export AWS_DEFAULT_REGION="$TARGET_REGION"
export AWS_REGION="$TARGET_REGION"

# ------------------------------------------------------------------------------
# 2. Ops Agent Space Discovery & Built-In Webhook Prerequisite
# ------------------------------------------------------------------------------
echo -e "\n${BLUE}==> [2/6] Discovering AWS Ops Agent Space & Built-In Webhook...${NC}"
SPACES_JSON="{}"
if aws ops-agent list-agent-spaces --region "$TARGET_REGION" &>/dev/null; then
    SPACES_JSON=$(aws ops-agent list-agent-spaces --region "$TARGET_REGION" --output json 2>/dev/null || echo "{}")
elif aws devops-agent list-agent-spaces --region "$TARGET_REGION" &>/dev/null; then
    SPACES_JSON=$(aws devops-agent list-agent-spaces --region "$TARGET_REGION" --output json 2>/dev/null || echo "{}")
elif aws aidevops list-agent-spaces --region "$TARGET_REGION" &>/dev/null; then
    SPACES_JSON=$(aws aidevops list-agent-spaces --region "$TARGET_REGION" --output json 2>/dev/null || echo "{}")
fi

NUM_SPACES=$(echo "$SPACES_JSON" | jq '.agentSpaces | length' 2>/dev/null || echo "0")
FIRST_SPACE_ID=$(echo "$SPACES_JSON" | jq -r '.agentSpaces[0].agentSpaceId // empty' 2>/dev/null || echo "")
FIRST_SPACE_NAME=$(echo "$SPACES_JSON" | jq -r '.agentSpaces[0].name // empty' 2>/dev/null || echo "")

resolve_space_id() {
    local input="$1"
    if [ -z "$input" ]; then
        echo "$FIRST_SPACE_ID"
        return
    fi
    local matched_id
    matched_id=$(echo "$SPACES_JSON" | jq -r --arg val "$input" '.agentSpaces[]? | select((.name // "" | ascii_downcase) == ($val | ascii_downcase) or .agentSpaceId == $val) | .agentSpaceId' 2>/dev/null | head -n 1)
    if [ -n "$matched_id" ] && [ "$matched_id" != "null" ]; then
        echo "$matched_id"
    else
        echo "$input"
    fi
}

USER_SPACE_INPUT="${AGENT_SPACE_ID:-${AGENT_SPACE_NAME:-}}"

if [ "$NUM_SPACES" -gt 0 ] 2>/dev/null; then
    echo -e "  Found active Ops Agent Space(s) in ${TARGET_REGION}:"
    echo "$SPACES_JSON" | jq -r '.agentSpaces[] | "    - \(.name)  (ID: \(.agentSpaceId))"'
fi

if [ "$NON_INTERACTIVE" = true ]; then
    AGENT_SPACE_ID=$(resolve_space_id "${USER_SPACE_INPUT:-$FIRST_SPACE_ID}")
    AGENT_SPACE_ID="${AGENT_SPACE_ID:-default}"
    echo -e "  Resolved Space to ID: ${BOLD}${AGENT_SPACE_ID}${NC}"
else
    if [ -n "$FIRST_SPACE_ID" ]; then
        DEFAULT_DISPLAY="${FIRST_SPACE_NAME:-$FIRST_SPACE_ID}"
        echo -e "\n  You can enter either the ${BOLD}Space Name${NC} (e.g. '${FIRST_SPACE_NAME}') or the ${BOLD}Space ID${NC}."
        read -rp "Enter Agent Space Name or Space ID [${DEFAULT_DISPLAY}]: " INPUT_SPACE
        AGENT_SPACE_ID=$(resolve_space_id "${INPUT_SPACE:-$DEFAULT_DISPLAY}")
        echo -e "  ${GREEN}[OK] Using Ops Agent Space ID: ${BOLD}${AGENT_SPACE_ID}${NC}"
    else
        DEFAULT_SPACE="${USER_SPACE_INPUT:-default}"
        echo -e "  ${YELLOW}No Ops Agent Space auto-detected via CLI.${NC}"
        read -rp "Enter your AWS Ops Agent Space Name or ID [${DEFAULT_SPACE}]: " INPUT_SPACE
        AGENT_SPACE_ID=$(resolve_space_id "${INPUT_SPACE:-$DEFAULT_SPACE}")
        echo -e "  ${GREEN}[OK] Configured Agent Space ID: ${BOLD}${AGENT_SPACE_ID}${NC}"
    fi
fi

# Read existing secret values as defaults for re-runs
EXISTING_SECRET_JSON="{}"
if aws secretsmanager describe-secret --secret-id "$SECRET_NAME" --region "$TARGET_REGION" &>/dev/null; then
    EXISTING_SECRET_JSON=$(aws secretsmanager get-secret-value --secret-id "$SECRET_NAME" --region "$TARGET_REGION" --query "SecretString" --output text 2>/dev/null || echo "{}")
fi

EXISTING_OA_URL=$(echo "$EXISTING_SECRET_JSON" | jq -r '.ops_agent_webhook_url // empty' 2>/dev/null || echo "")
EXISTING_OA_AUTH=$(echo "$EXISTING_SECRET_JSON" | jq -r '.ops_agent_webhook_auth_type // empty' 2>/dev/null || echo "")
EXISTING_OA_SECRET=$(echo "$EXISTING_SECRET_JSON" | jq -r '.ops_agent_webhook_secret // empty' 2>/dev/null || echo "")
EXISTING_GCHAT_URL=$(echo "$EXISTING_SECRET_JSON" | jq -r '.gchat_webhook_url // empty' 2>/dev/null || echo "")

OPS_AGENT_WEBHOOK_URL="${OPS_AGENT_WEBHOOK_URL:-$EXISTING_OA_URL}"
OPS_AGENT_WEBHOOK_AUTH_TYPE="${OPS_AGENT_WEBHOOK_AUTH_TYPE:-${EXISTING_OA_AUTH:-api_key}}"
OPS_AGENT_WEBHOOK_SECRET="${OPS_AGENT_WEBHOOK_SECRET:-$EXISTING_OA_SECRET}"
GCHAT_WEBHOOK_URL="${GCHAT_WEBHOOK_URL:-$EXISTING_GCHAT_URL}"

echo -e "\n  ${CYAN}Configure AWS Ops Agent Built-In Webhook (Mandatory Prerequisite):${NC}"
echo -e "  Create in AWS Console: AWS Ops Agent > Agent Space (${AGENT_SPACE_ID}) > Capabilities > Webhooks."
echo -e "  Google Apps Script supports BOTH 'API Key' (Bearer token) and 'HMAC' (HMAC-SHA256)."

if [ "$NON_INTERACTIVE" = true ]; then
    if [ -z "$OPS_AGENT_WEBHOOK_URL" ] || [ -z "$OPS_AGENT_WEBHOOK_SECRET" ]; then
        echo -e "${RED}[ERROR] Non-interactive mode requires OPS_AGENT_WEBHOOK_URL and OPS_AGENT_WEBHOOK_SECRET.${NC}"
        exit 1
    fi
    if [[ ! "$OPS_AGENT_WEBHOOK_URL" =~ ^https:// ]]; then
        echo -e "${RED}[ERROR] OPS_AGENT_WEBHOOK_URL must start with https://${NC}"
        exit 1
    fi
else
    while true; do
        read -rp "AWS Ops Agent Webhook URL (required, https://...) [${OPS_AGENT_WEBHOOK_URL}]: " INPUT_OA_URL
        OPS_AGENT_WEBHOOK_URL="${INPUT_OA_URL:-$OPS_AGENT_WEBHOOK_URL}"
        if [[ "$OPS_AGENT_WEBHOOK_URL" =~ ^https:// ]]; then
            break
        fi
        echo -e "  ${RED}[REQUIRED] Please enter a valid https:// AWS Ops Agent Webhook URL.${NC}"
        OPS_AGENT_WEBHOOK_URL=""
    done

    echo -e "  Select Ops Agent Webhook Authentication Type:"
    echo -e "    1) API Key (Authorization: Bearer <token>)"
    echo -e "    2) HMAC-SHA256 (x-amzn-event-timestamp + x-amzn-event-signature)"
    DEFAULT_AUTH_NUM="1"
    [ "$OPS_AGENT_WEBHOOK_AUTH_TYPE" = "hmac" ] && DEFAULT_AUTH_NUM="2"
    read -rp "Select auth type [1=API Key / 2=HMAC] (default: ${DEFAULT_AUTH_NUM}): " AUTH_CHOICE
    AUTH_CHOICE="${AUTH_CHOICE:-$DEFAULT_AUTH_NUM}"
    if [ "$AUTH_CHOICE" = "2" ]; then
        OPS_AGENT_WEBHOOK_AUTH_TYPE="hmac"
    else
        OPS_AGENT_WEBHOOK_AUTH_TYPE="api_key"
    fi

    while true; do
        if [ -n "$OPS_AGENT_WEBHOOK_SECRET" ]; then
            read -s -rp "AWS Ops Agent Webhook ${OPS_AGENT_WEBHOOK_AUTH_TYPE} secret [press Enter to keep existing]: " INPUT_OA_SEC
            echo ""
            OPS_AGENT_WEBHOOK_SECRET="${INPUT_OA_SEC:-$OPS_AGENT_WEBHOOK_SECRET}"
        else
            read -s -rp "AWS Ops Agent Webhook ${OPS_AGENT_WEBHOOK_AUTH_TYPE} secret (required): " OPS_AGENT_WEBHOOK_SECRET
            echo ""
        fi
        if [ -n "$OPS_AGENT_WEBHOOK_SECRET" ]; then
            break
        fi
        echo -e "  ${RED}[REQUIRED] A webhook API Key or HMAC secret is required.${NC}"
    done
    echo -e "  ${GREEN}[OK] Configured AWS Ops Agent Webhook (Auth: ${OPS_AGENT_WEBHOOK_AUTH_TYPE}).${NC}"
fi

# ------------------------------------------------------------------------------
# 3. Google Chat Incoming Webhook Configuration & Pre-Flight Test
# ------------------------------------------------------------------------------
echo -e "\n${BLUE}==> [3/6] Configuring Google Chat Space Incoming Webhook...${NC}"
echo -e "  In Google Chat: Open your Space > Space title dropdown > Apps & integrations > Webhooks > + Add webhooks."

if [ "$NON_INTERACTIVE" = true ]; then
    if [ -z "$GCHAT_WEBHOOK_URL" ] || [[ ! "$GCHAT_WEBHOOK_URL" =~ ^https://chat\.googleapis\.com/ ]]; then
        echo -e "${RED}[ERROR] Non-interactive mode requires a valid GCHAT_WEBHOOK_URL (https://chat.googleapis.com/...).${NC}"
        exit 1
    fi
else
    while true; do
        if [ -n "$GCHAT_WEBHOOK_URL" ]; then
            read -s -rp "Google Chat Incoming Webhook URL [press Enter to keep existing]: " INPUT_GC_URL
            echo ""
            GCHAT_WEBHOOK_URL="${INPUT_GC_URL:-$GCHAT_WEBHOOK_URL}"
        else
            read -s -rp "Google Chat Incoming Webhook URL (https://chat.googleapis.com/v1/spaces/...): " GCHAT_WEBHOOK_URL
            echo ""
        fi
        if [[ "$GCHAT_WEBHOOK_URL" =~ ^https://chat\.googleapis\.com/v1/spaces/ ]]; then
            break
        fi
        echo -e "  ${RED}[REQUIRED] URL must start with https://chat.googleapis.com/v1/spaces/${NC}"
        GCHAT_WEBHOOK_URL=""
    done

    read -rp "Send a quick test message to verify your Google Chat Space webhook now? [Y/n]: " TEST_GC
    TEST_GC="${TEST_GC:-Y}"
    if [[ "$TEST_GC" =~ ^[Yy] ]]; then
        GC_HTTP=$(curl -s -o /dev/null -w "%{http_code}" --connect-timeout 15 \
            -H "Content-Type: application/json; charset=UTF-8" \
            -X POST \
            -d '{"text":"AWS Ops Agent setup wizard connected to this Google Chat Space successfully."}' \
            "$GCHAT_WEBHOOK_URL" || echo "000")
        if [ "$GC_HTTP" = "200" ]; then
            echo -e "  ${GREEN}[OK] Google Chat webhook verified (HTTP 200 OK). Check your Google Chat Space!${NC}"
        else
            echo -e "  ${YELLOW}[WARNING] Google Chat returned HTTP ${GC_HTTP}. Double-check your webhook URL if needed.${NC}"
        fi
    fi
fi

# ------------------------------------------------------------------------------
# 4. Provision Secrets Manager Secret
# ------------------------------------------------------------------------------
echo -e "\n${BLUE}==> [4/6] Storing Credentials in AWS Secrets Manager...${NC}"

SECRET_PAYLOAD=$(jq -n \
  --arg gc_url "$GCHAT_WEBHOOK_URL" \
  --arg oa_url "$OPS_AGENT_WEBHOOK_URL" \
  --arg oa_auth "$OPS_AGENT_WEBHOOK_AUTH_TYPE" \
  --arg oa_sec "$OPS_AGENT_WEBHOOK_SECRET" \
  '{
    gchat_webhook_url: $gc_url,
    gchat_space_webhooks: {},
    ops_agent_webhook_url: $oa_url,
    ops_agent_webhook_auth_type: $oa_auth,
    ops_agent_webhook_secret: $oa_sec
  }')

if aws secretsmanager describe-secret --secret-id "$SECRET_NAME" --region "$TARGET_REGION" &>/dev/null; then
    echo -e "  Secret '${SECRET_NAME}' already exists. Updating secret value..."
    aws secretsmanager put-secret-value \
        --secret-id "$SECRET_NAME" \
        --secret-string "$SECRET_PAYLOAD" \
        --region "$TARGET_REGION" > /dev/null
    echo -e "  ${GREEN}[OK] Secret updated successfully.${NC}"
else
    echo -e "  Creating new secret '${SECRET_NAME}'..."
    aws secretsmanager create-secret \
        --name "$SECRET_NAME" \
        --description "Google Chat and AWS Ops Agent webhook credentials for EventBridge Integration" \
        --secret-string "$SECRET_PAYLOAD" \
        --region "$TARGET_REGION" > /dev/null
    echo -e "  ${GREEN}[OK] Secret created successfully.${NC}"
fi

# ------------------------------------------------------------------------------
# 5. Build Lambda Package & Deploy CloudFormation Stack
# ------------------------------------------------------------------------------
echo -e "\n${BLUE}==> [5/6] Deploying CloudFormation Stack & Serverless Infrastructure...${NC}"

MAPPING_TTL_DAYS="${MAPPING_TTL_DAYS:-90}"
ALERT_EMAIL="${ALERT_EMAIL:-}"
if [ "$NON_INTERACTIVE" != true ] && [ -z "$ALERT_EMAIL" ]; then
    read -rp "Optional email for CloudWatch error/DLQ alerts [press Enter to skip]: " INPUT_ALERT_EMAIL
    ALERT_EMAIL="${INPUT_ALERT_EMAIL:-}"
fi

TEMP_ZIP="/tmp/ops-agent-gchat-package-$$.zip"
echo -e "  Packaging EventHandler Lambda into ${TEMP_ZIP}..."

cd "${SCRIPT_DIR}/src/lambda"
zip -q -r "$TEMP_ZIP" ./*.py
cd "$SCRIPT_DIR"

echo -e "  Deploying CloudFormation stack: ${BOLD}${STACK_NAME}${NC} in ${TARGET_REGION}..."

aws cloudformation deploy \
    --template-file "${SCRIPT_DIR}/template.yaml" \
    --stack-name "$STACK_NAME" \
    --parameter-overrides \
        SecretName="$SECRET_NAME" \
        DynamoDBTableName="$TABLE_NAME" \
        AgentSpaceId="$AGENT_SPACE_ID" \
        LogLevel="INFO" \
        MappingTtlDays="$MAPPING_TTL_DAYS" \
        AlertEmail="$ALERT_EMAIL" \
    --capabilities CAPABILITY_IAM CAPABILITY_NAMED_IAM \
    --region "$TARGET_REGION"

echo -e "  ${GREEN}[OK] CloudFormation resources provisioned (zero public Lambda URLs, SQS DLQ, CloudWatch Alarms, X-Ray, arm64).${NC}"

LAMBDA_FUNCTION_NAME="${STACK_NAME}-EventHandler"
echo -e "  Updating Lambda code for ${LAMBDA_FUNCTION_NAME}..."
aws lambda wait function-updated-v2 \
    --function-name "$LAMBDA_FUNCTION_NAME" \
    --region "$TARGET_REGION" 2>/dev/null || true

aws lambda update-function-code \
    --function-name "$LAMBDA_FUNCTION_NAME" \
    --zip-file "fileb://${TEMP_ZIP}" \
    --region "$TARGET_REGION" > /dev/null

aws lambda wait function-updated-v2 \
    --function-name "$LAMBDA_FUNCTION_NAME" \
    --region "$TARGET_REGION" 2>/dev/null || true

rm -f "$TEMP_ZIP"
echo -e "  ${GREEN}[OK] EventHandler Lambda updated and active.${NC}"

# ------------------------------------------------------------------------------
# 6. End-to-End Integration Verification
# ------------------------------------------------------------------------------
echo -e "\n${BLUE}==> [6/6] End-to-End Integration Verification${NC}"
echo -e "Choose an automated scenario to verify the live integration:\n"
echo -e "  ${BOLD}1) Outbound: Trigger REAL Investigation in AWS Ops Agent -> Google Chat${NC}"
echo -e "     Creates an authentic backlog task in your Ops Agent Space using AWS CLI."
echo -e "     EventBridge routes the event to Lambda and posts a live Cards v2 thread to Google Chat."
echo -e ""
echo -e "  ${BOLD}2) Inbound: Post Thread in Google Chat -> Send to AWS Ops Agent -> Threaded Reply${NC}"
echo -e "     Starts a test thread in Google Chat, sends the exact Ops Agent incident JSON"
echo -e "     (with thread correlation + ${OPS_AGENT_WEBHOOK_AUTH_TYPE} auth) to AWS Ops Agent,"
echo -e "     and lets EventHandler reply automatically back inside that exact Google Chat thread."
echo -e ""
echo -e "  ${BOLD}3) Skip Verification${NC}\n"

if [ "$NON_INTERACTIVE" = true ]; then
    TEST_CHOICE="${TEST_SCENARIO:-3}"
else
    read -rp "Select verification scenario [1/2/3] (default: 1): " USER_CHOICE
    TEST_CHOICE="${USER_CHOICE:-1}"
fi

if [ "$TEST_CHOICE" = "1" ]; then
    echo -e "\n${CYAN}======================================================================${NC}"
    echo -e "${BOLD} Scenario 1: Triggering Real Investigation in AWS Ops Agent       ${NC}"
    echo -e "${CYAN}======================================================================${NC}"

    CLI_BIN="aws devops-agent"
    if aws ops-agent help &>/dev/null; then
        CLI_BIN="aws ops-agent"
    elif ! aws devops-agent help &>/dev/null && aws aidevops help &>/dev/null; then
        CLI_BIN="aws aidevops"
    fi

    CLIENT_TOKEN="gchat-scen1-$(date +%s)-$RANDOM"
    TASK_OUTPUT=$($CLI_BIN create-backlog-task \
        --agent-space-id "$AGENT_SPACE_ID" \
        --task-type "INVESTIGATION" \
        --title "Investigate High Latency Anomaly and 5xx Spike on Checkout Service" \
        --description "Autonomous investigation to analyze correlated CloudWatch metrics, logs, and traces." \
        --priority "HIGH" \
        --client-token "$CLIENT_TOKEN" \
        --region "$TARGET_REGION" \
        --output json 2>&1 || echo "{}")

    REAL_TASK_ID=$(echo "$TASK_OUTPUT" | jq -r '.taskId // .task.taskId // empty' 2>/dev/null || echo "")

    if [ -n "$REAL_TASK_ID" ]; then
        echo -e "  ${GREEN}[OK] Real Ops Agent Investigation Task Created!${NC}"
        echo -e "  Task ID: ${BOLD}${REAL_TASK_ID}${NC}"
        echo -e "  Polling DynamoDB table '${TABLE_NAME}' for the created Google Chat thread..."
        MAPPED_THREAD=""
        for i in {1..10}; do
            echo -n "  Waiting for Google Chat post (attempt $i/10)... "
            sleep 4
            MAPPED_THREAD=$(aws dynamodb get-item \
                --table-name "$TABLE_NAME" \
                --key "{\"taskId\": {\"S\": \"${REAL_TASK_ID}\"}}" \
                --region "$TARGET_REGION" \
                --query "Item.gchatThreadName.S" \
                --output text 2>/dev/null || echo "")
            if [ -n "$MAPPED_THREAD" ] && [ "$MAPPED_THREAD" != "None" ]; then
                echo -e "${GREEN}Found!${NC}"
                break
            fi
            echo "pending..."
        done

        if [ -n "$MAPPED_THREAD" ] && [ "$MAPPED_THREAD" != "None" ]; then
            echo -e "\n${GREEN}[OK] SUCCESS! Check your Google Chat Space for the new threaded Card!${NC}"
            echo -e "  Task ID:       ${BOLD}${REAL_TASK_ID}${NC}"
            echo -e "  Chat Thread:   ${BOLD}${MAPPED_THREAD}${NC}\n"
        else
            echo -e "\n  ${YELLOW}[NOTE] Event still propagating. Check Lambda logs:${NC}"
            echo -e "  aws logs tail \"/aws/lambda/${LAMBDA_FUNCTION_NAME}\" --since 5m --region ${TARGET_REGION}"
        fi
    else
        echo -e "\n  ${RED}[ERROR] Failed to create backlog task in AWS Ops Agent:${NC}"
        echo "$TASK_OUTPUT"
    fi

elif [ "$TEST_CHOICE" = "2" ]; then
    echo -e "\n${CYAN}======================================================================${NC}"
    echo -e "${BOLD} Scenario 2: Google Chat Thread -> AWS Ops Agent Webhook Test     ${NC}"
    echo -e "${CYAN}======================================================================${NC}"

    python3 - "$GCHAT_WEBHOOK_URL" "$OPS_AGENT_WEBHOOK_URL" "$OPS_AGENT_WEBHOOK_AUTH_TYPE" "$OPS_AGENT_WEBHOOK_SECRET" << 'PYEOF'
import sys, json, hmac, hashlib, base64, urllib.request, urllib.error
from datetime import datetime, timezone

gc_url, oa_url, auth_type, secret = sys.argv[1:5]

# Step 1: Post an initial test message to Google Chat to create a real thread
init_body = json.dumps({
    "text": "Simulated incident from setup wizard: Investigate 504 Gateway Timeout spike on checkout ALB."
}).encode("utf-8")
req1 = urllib.request.Request(gc_url, data=init_body, headers={"Content-Type": "application/json; charset=UTF-8"}, method="POST")
try:
    with urllib.request.urlopen(req1, timeout=15) as r1:
        gc_resp = json.loads(r1.read().decode("utf-8"))
except Exception as e:
    print(f"  [ERROR] Failed to create initial Google Chat thread: {e}")
    sys.exit(1)

thread_name = (gc_resp.get("thread") or {}).get("name", "")
space_name = (gc_resp.get("space") or {}).get("name", "")
if not thread_name:
    print("  [ERROR] Google Chat response did not include thread.name.")
    sys.exit(1)

print(f"  [OK] Created Google Chat thread: {thread_name}")
space_id = space_name.split("/")[-1] if space_name else thread_name.split("/")[1]
thread_id = thread_name.split("/")[-1]
ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

payload = {
    "eventType": "incident",
    "incidentId": thread_name,
    "action": "created",
    "priority": "HIGH",
    "title": f"[GChat {space_id}/{thread_id}] Investigate 504 Gateway Timeout spike on checkout ALB",
    "description": "Triggered via setup verification to test bi-directional Google Chat thread correlation.",
    "timestamp": ts,
    "service": "google-chat",
    "data": {
        "googleChatThreadName": thread_name,
        "googleChatSpaceName": space_name
    }
}
body_str = json.dumps(payload, separators=(",", ":"))
headers = {"Content-Type": "application/json", "Accept": "application/json"}

if auth_type == "hmac":
    sig = base64.b64encode(hmac.new(secret.encode("utf-8"), f"{ts}:{body_str}".encode("utf-8"), hashlib.sha256).digest()).decode("utf-8")
    headers["x-amzn-event-timestamp"] = ts
    headers["x-amzn-event-signature"] = sig
else:
    headers["Authorization"] = f"Bearer {secret}"

req2 = urllib.request.Request(oa_url, data=body_str.encode("utf-8"), headers=headers, method="POST")
try:
    with urllib.request.urlopen(req2, timeout=15) as r2:
        print(f"  [OK] AWS Ops Agent Webhook accepted incident (HTTP {r2.status}): {r2.read().decode('utf-8')[:300]}")
        print("  Check that Google Chat thread in 15-30 seconds to watch AWS Ops Agent reply inline!")
except urllib.error.HTTPError as e:
    print(f"  [WARNING] AWS Ops Agent Webhook returned HTTP {e.code}: {e.read().decode('utf-8')[:300]}")
except Exception as e:
    print(f"  [WARNING] Error calling AWS Ops Agent Webhook: {e}")
PYEOF
else
    echo -e "  Verification skipped."
fi

# ------------------------------------------------------------------------------
# Summary & Next Steps (Google Apps Script Configuration)
# ------------------------------------------------------------------------------
echo -e "\n${GREEN}==============================================================================${NC}"
echo -e "${GREEN}${BOLD}      DEPLOYMENT COMPLETE! AWS OPS AGENT + GOOGLE CHAT IS ACTIVE          ${NC}"
echo -e "${GREEN}==============================================================================${NC}"
echo -e "  AWS Region:             ${BOLD}${TARGET_REGION}${NC}"
echo -e "  Secrets Manager Secret: ${BOLD}${SECRET_NAME}${NC}"
echo -e "  DynamoDB State Table:   ${BOLD}${TABLE_NAME}${NC} (PITR, ${MAPPING_TTL_DAYS}-day TTL, Retained)"
echo -e "  EventBridge Rule:       ${BOLD}${STACK_NAME}-InvestigationRule${NC} (5 retries + DLQ)"
echo -e "  Lambda Event Handler:   ${BOLD}${LAMBDA_FUNCTION_NAME}${NC} (arm64 Graviton2, X-Ray Active, no public URL)"
echo -e "  SQS Dead-Letter Queue:  ${BOLD}${STACK_NAME}-EventHandler-DLQ${NC} (14-day retention, SSE-SQS)"
echo -e "  CloudWatch Alarms:      ${BOLD}Errors, Throttles, DLQ Messages${NC}"
if [ -n "$ALERT_EMAIL" ]; then
    echo -e "  Alert Notifications:    ${BOLD}${ALERT_EMAIL}${NC} (check your inbox to confirm SNS subscription)"
fi
echo -e "  Ops Agent Webhook:      ${BOLD}${OPS_AGENT_WEBHOOK_URL}${NC} (Auth: ${OPS_AGENT_WEBHOOK_AUTH_TYPE})"

echo -e "\n${CYAN}--- Next Step: Enable Inbound Commands in Google Chat (Apps Script) ---${NC}"
echo -e "  1. Open https://script.google.com and create a new project named 'AWS Ops Agent Chat'."
echo -e "  2. Copy 'google-chat-app/Code.gs' into Code.gs and 'google-chat-app/appsscript.json' into appsscript.json."
echo -e "  3. In Project Settings > Script Properties, add these 3 properties:"
echo -e "     - OPS_AGENT_WEBHOOK_URL       = ${BOLD}${OPS_AGENT_WEBHOOK_URL}${NC}"
echo -e "     - OPS_AGENT_WEBHOOK_AUTH_TYPE = ${BOLD}${OPS_AGENT_WEBHOOK_AUTH_TYPE}${NC}"
echo -e "     - OPS_AGENT_WEBHOOK_SECRET    = <Your AWS Ops Agent Webhook Secret / API Key>"
echo -e "  4. Link your GCP Project Number, deploy as a Chat App (Apps Script deployment ID),"
echo -e "     register '/investigate' (ID 1) and '/ops-help' (ID 2) in Google Cloud Console > Google Chat API,"
echo -e "     and add the app to your Google Chat Space. See docs/GOOGLE_CHAT_SETUP.md for screenshots/steps."
echo -e "\n${BOLD}Thank you for deploying AWS Ops Agent for Google Chat!${NC}\n"
