# AWS Ops Agent to Google Chat Bi-Directional Integration

[![AWS](https://img.shields.io/badge/AWS-EventBridge%20%7C%20Lambda%20%7C%20DynamoDB-orange.svg)](https://aws.amazon.com/)
[![Google Chat](https://img.shields.io/badge/Google%20Chat-Cards%20v2%20%2B%20Apps%20Script-blue.svg)](https://developers.google.com/workspace/chat)
[![CloudShell Ready](https://img.shields.io/badge/AWS%20CloudShell-Guided%20Setup-green.svg)](https://aws.amazon.com/cloudshell/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

## What This Integration Does (In Plain English)

This tool connects **Google Chat** and **AWS Ops Agent** in both directions so your team can investigate AWS incidents without leaving their chat space:

1. **From Google Chat to AWS**: Anyone in your Google Chat Space types `/investigate High 504 errors on checkout ALB` (or mentions `@AWS Ops Agent`). Google Chat sends the request straight to AWS Ops Agent. AWS Ops Agent investigates your AWS account and replies with live updates and the final Root Cause Analysis (RCA) directly inside that **same Google Chat thread**.
2. **From AWS to Google Chat**: When an AWS alarm or outage triggers an AWS Ops Agent investigation automatically, this tool starts one clean **Google Chat Cards v2** thread in your Space and posts all progress updates and the final RCA inside that same thread (no noisy channel spam).

> [!NOTE]
> **Zero Public AWS Endpoints**: Because Google Apps Script calls the managed **AWS Ops Agent Built-In Webhook** directly (supporting both **API Key** and **HMAC-SHA256** authentication), no public AWS Lambda Function URL or API Gateway is exposed to the internet.

---

## Before You Start: 3 Things to Copy to a Notepad

You do not need to install any software on your computer. The AWS side deploys from your web browser using **AWS CloudShell**, and the Google Chat side runs inside **Google Apps Script**. Collect these 3 items in Steps 1 and 2:

1. **Google Chat Space Incoming Webhook URL**: Created in Step 1 (lets AWS post threaded Cards v2 updates into your Space).
2. **AWS Ops Agent Space Name or ID**: Created or reused in Step 2.
3. **AWS Ops Agent Built-In Webhook URL & Secret**: Created in Step 2 (either **API Key** or **HMAC-SHA256** secret).

---

## 5-Step Setup Overview

```mermaid
flowchart LR
    S1["1. Create Google Chat Space Webhook"] --> S2["2. Create Ops Agent Space and Built-In Webhook"]
    S2 --> S3["3. Run Guided Setup in AWS CloudShell"]
    S3 --> S4["4. Paste Google Apps Script Chat App"]
    S4 --> S5["5. Test Both Directions"]
```

---

## Step 1: Create a Google Chat Space Incoming Webhook (2 Minutes)

1. Open **[Google Chat](https://chat.google.com/)** and open (or create) your incident response Space (for example, `AWS Incidents`).
2. Click the **Space name** at the top -> **Apps & integrations** -> **Webhooks** -> **+ Add webhooks**.
3. Name it `AWS Ops Agent` and click **Save**.
4. Copy the generated URL (starts with `https://chat.googleapis.com/v1/spaces/.../messages?key=...&token=...`) onto your notepad.

---

## Step 2: Set Up AWS Ops Agent Space & Built-In Webhook (Mandatory)

1. Open the **AWS Management Console**, choose your region (for example `us-east-1`), and open **AWS Ops Agent**.
2. Open your existing **Agent space** (or click **Create agent space** to make one, such as `gchat-integration`).
3. Inside your Agent Space, open the **Capabilities** tab -> **Webhooks** -> **Add webhook** (generic webhook).
4. Choose your preferred authentication method (our Google Apps Script supports **both**):
   - **API Key** (`Authorization: Bearer <token>`) - simplest setup
   - **HMAC** (`x-amzn-event-timestamp` + `x-amzn-event-signature`) - cryptographic request signing
5. Copy both the **Webhook URL** (`https://event-ai.<region>.api.aws/webhook/generic/...`) and the **API Key / HMAC Secret** onto your notepad.

---

## Step 3: Run the Guided Setup in AWS CloudShell

1. Open **[AWS CloudShell](https://console.aws.amazon.com/cloudshell/)** in the same AWS region as your Agent Space.
2. Paste this 1-line command and press **Enter**:
   ```bash
   git clone https://github.com/ksravikumar2005/ops-agent-google-chat.git && cd ops-agent-google-chat && bash cloudshell-setup.sh
   ```
3. Answer the prompts using your 3 notepad items:
   - **AWS Region**: Press Enter to accept your current region.
   - **Agent Space**: Press Enter to accept your discovered Agent Space.
   - **AWS Ops Agent Webhook URL, Auth Type, and Secret**: Paste from Step 2.
   - **Google Chat Incoming Webhook URL**: Paste from Step 1 (the wizard offers a 1-click connection test right away).
   - **Optional Alert Email**: Enter an email if you want CloudWatch Alarm notifications for Lambda errors or Dead-Letter Queue messages, or press Enter to skip.
4. At Step `[6/6]`, choose **1** to verify **AWS Ops Agent -> Google Chat** (or **2** to test threaded bi-directional correlation end to end).

---

## Step 4: Deploy the Google Apps Script Chat App (Inbound Commands)

This step lets anyone in Google Chat type `/investigate <problem>` or `@AWS Ops Agent <problem>` to trigger AWS Ops Agent directly.

1. Open **[Google Apps Script](https://script.google.com/)** and click **New project**. Name it `AWS Ops Agent Chat`.
2. Replace the contents of `Code.gs` with [google-chat-app/Code.gs](google-chat-app/Code.gs).
3. In **Project Settings** (gear icon), check **Show "appsscript.json" manifest file in editor**, then replace `appsscript.json` with [google-chat-app/appsscript.json](google-chat-app/appsscript.json).
4. Still in **Project Settings**, scroll down to **Script Properties** and add these 3 properties (printed at the end of Step 3):
   - `OPS_AGENT_WEBHOOK_URL`: Your AWS Ops Agent Built-In Webhook URL
   - `OPS_AGENT_WEBHOOK_AUTH_TYPE`: `api_key` or `hmac`
   - `OPS_AGENT_WEBHOOK_SECRET`: Your AWS Ops Agent API Key or HMAC Secret
5. Link your Google Cloud Project Number under **Project Settings > Google Cloud Platform (GCP) Project**, create a **Deployment** (copy its **Deployment ID**), and paste that Deployment ID into **Google Cloud Console > Google Chat API > Configuration** (register `/investigate` as Command ID `1` and `/ops-help` as Command ID `2`).
6. In Google Chat, open your Space -> **Apps & integrations** -> **+ Add apps** -> add **AWS Ops Agent**.

See [docs/GOOGLE_CHAT_SETUP.md](docs/GOOGLE_CHAT_SETUP.md) for the complete click-by-click walkthrough (including multi-Space support).

---

## Step 5: Test Both Directions

### Test 1: Google Chat -> AWS Ops Agent (Threaded Reply)
1. In your Google Chat Space, type:
   ```text
   /investigate [HIGH] Why is our checkout ALB returning 504 errors?
   ```
2. The Chat App replies immediately with a **Sent to AWS Ops Agent** card.
3. Within 15-30 seconds, AWS Ops Agent posts an **Investigation Started** card with the Task ID and AWS Console button, followed by progress updates and the final **Root Cause Analysis (RCA)** card inside that **exact same thread**.

### Test 2: AWS Ops Agent -> Google Chat
Run this in AWS CloudShell:
```bash
bash scripts/create-real-investigation.sh \
  "Investigate High Latency on Checkout API" \
  "CloudWatch metrics show elevated response times on ALB target group."
```
Watch a brand-new Cards v2 thread appear in your Google Chat Space and receive all updates inline.

---

## Troubleshooting (What If Something Does Not Work?)

| What Happened | Likely Cause | How to Fix It |
| :--- | :--- | :--- |
| **`/investigate` says "Configuration missing"** | Script Properties not saved | Open Apps Script > **Project Settings > Script Properties** and verify `OPS_AGENT_WEBHOOK_URL`, `OPS_AGENT_WEBHOOK_AUTH_TYPE`, and `OPS_AGENT_WEBHOOK_SECRET`. |
| **`/investigate` returns HTTP 401 or 403** | Wrong auth type or secret | Confirm `OPS_AGENT_WEBHOOK_AUTH_TYPE` (`api_key` vs `hmac`) matches the setting in AWS Ops Agent > Capabilities > Webhooks. |
| **Investigation finished in AWS, nothing in Google Chat** | Expired Google Chat webhook or Lambda error | Run `aws logs tail "/aws/lambda/ops-agent-google-chat-integration-EventHandler" --region us-east-1 --since 30m` in CloudShell and check the SQS DLQ. |
| **Reply created a new thread instead of replying inline** | Chat Space is not threaded or webhook URL belongs to a different Space | Ensure your Space uses Google Chat inline threading and that the webhook URL in Secrets Manager belongs to the same Space (or add it under `gchat_space_webhooks`). |

---

## Cleanup / Uninstall

To permanently remove all AWS resources (CloudFormation stack, Secrets Manager secret, and DynamoDB table):

```bash
bash cloudshell-setup.sh --cleanup
```

---

## Technical Reference (For Cloud Engineers)

### Architecture Overview

```mermaid
flowchart LR
    SRC["Non-Chat Alert Sources (CloudWatch, Console, CLI)"] -->|"Triggers Investigation"| OA["AWS Ops Agent Space (Built-In Webhook)"]
    GCHAT["Google Chat Space"] -->|"/investigate or @mention"| GAS["Google Apps Script Chat App (API Key or HMAC-SHA256)"]
    GAS -->|"Ops Agent Incident JSON + Thread Tag"| OA
    OA -->|"aws.aidevops Lifecycle Events"| EB["Amazon EventBridge Rule (5 Retries + DLQ)"]
    EB --> EH["EventHandler Lambda (arm64, X-Ray, No Public URL)"]
    EB -.->|"Delivery Failure"| DLQ["Amazon SQS Dead-Letter Queue (14d)"]
    EH -.->|"Persistent Failure"| DLQ
    EH <--> DDB["Amazon DynamoDB (PITR + 90d TTL)"]
    EH <--> SM["AWS Secrets Manager"]
    EH -->|"Threaded Cards v2 (Ack, Progress, Final RCA)"| GCHAT
    EH -.->|"JSON Logs & Metrics"| CW["CloudWatch Alarms & X-Ray"]
    DLQ -.->|"Queue Depth Metric"| CW
```

### Deployed AWS Resources (`ops-agent-google-chat-integration`)

| AWS Resource | Name | Purpose |
| :--- | :--- | :--- |
| **AWS Secrets Manager** | `ops-agent/google-chat-credentials` | KMS-encrypted Google Chat Space webhook URL(s) and Ops Agent Webhook settings. |
| **Amazon DynamoDB** | `ops-agent-google-chat-mappings` | On-demand billing, PITR enabled, encrypted at rest, 90-day TTL (`expiresAt`), `DeletionPolicy: Retain`; maps `taskId <-> gchatThreadName`. |
| **AWS Lambda** | `ops-agent-google-chat-integration-EventHandler` | Python 3.12 on **AWS Graviton2 (`arm64`)**, 256 MB, 60s timeout, **AWS X-Ray Active Tracing**, structured JSON logs, HTTP 429/5xx exponential backoff, **no public URL**. |
| **Amazon EventBridge Rule** | `ops-agent-google-chat-integration-InvestigationRule` | Matches `source: ["aws.aidevops"]` and `detail-type: [{"prefix": "Investigation"}]` with 5 retries, 1h max event age, and SQS DLQ fallback. |
| **Amazon SQS DLQ** | `ops-agent-google-chat-integration-EventHandler-DLQ` | SSE-SQS encrypted, TLS-enforced Dead-Letter Queue (14-day retention) so failed RCA events are never lost. |
| **CloudWatch Alarms & SNS** | `Errors`, `Throttles`, `DLQ-Messages` | Automated alerting on Lambda failures, throttling, or DLQ depth (optional SNS email via `AlertEmail`). |
| **IAM Execution Role** | `ops-agent-google-chat-integration-ExecutionRole` | Least-privilege permissions scoped to DynamoDB table ARN, Secrets Manager ARN, SQS DLQ ARN, X-Ray, and read-only Ops Agent telemetry APIs. |
| **CloudWatch Log Group** | `/aws/lambda/ops-agent-google-chat-integration-EventHandler` | 30-day retention structured JSON logs. |

### AWS Well-Architected Framework Alignment

- **Security**: Zero public AWS endpoints, KMS-encrypted Secrets Manager, least-privilege read-only Ops Agent IAM actions, TLS-enforced SQS/SNS resource policies, and zero secrets hardcoded in Google Apps Script.
- **Reliability**: EventBridge 5-retry policy + Lambda async `OnFailure` destination to an SQS Dead-Letter Queue (14-day retention), bounded exponential backoff with jitter + `Retry-After` handling for Google Chat HTTP `429`/`502`/`503`/`504`, DynamoDB PITR + `DeletionPolicy: Retain`, and duplicate-event idempotency guards.
- **Operational Excellence**: CloudFormation + AWS CDK TypeScript parity, 3 CloudWatch Alarms with optional SNS email notifications, AWS X-Ray Active Tracing, and structured JSON logs.
- **Performance Efficiency**: Zero external Python pip dependencies (fast cold starts), warm-container client caching, single-digit ms DynamoDB lookups, and **AWS Graviton2 (`arm64`)**.
- **Cost Optimization & Sustainability**: 100% event-driven pay-per-use serverless (~$0.40/month idle for 1 Secrets Manager secret), `arm64` Graviton2 efficiency, 30-day CloudWatch log retention, and 90-day DynamoDB TTL auto-expiration.

### Alternative Deployment Options

#### Headless CloudShell Mode
```bash
export AWS_REGION="us-east-1"
export AGENT_SPACE_NAME="gchat-integration"
export OPS_AGENT_WEBHOOK_URL="https://event-ai.us-east-1.api.aws/webhook/generic/your-webhook-id"
export OPS_AGENT_WEBHOOK_AUTH_TYPE="api_key"
export OPS_AGENT_WEBHOOK_SECRET="your_ops_agent_secret"
export GCHAT_WEBHOOK_URL="https://chat.googleapis.com/v1/spaces/AAAA.../messages?key=...&token=..."
export ALERT_EMAIL="oncall@example.com"
export TEST_SCENARIO="1"

bash cloudshell-setup.sh --non-interactive
```

#### AWS CDK (TypeScript)
```bash
cd cdk && npm install && npx cdk bootstrap && npx cdk deploy \
  --context secretName="ops-agent/google-chat-credentials" \
  --context alertEmail="oncall@example.com"
```

### Detailed Documentation
- [docs/INSTALL.md](docs/INSTALL.md) - Full step-by-step installation guide
- [docs/GOOGLE_CHAT_SETUP.md](docs/GOOGLE_CHAT_SETUP.md) - Detailed Google Chat Incoming Webhook, Apps Script Chat App, and multi-Space configuration
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) - System architecture, sequence diagram, thread correlation contract, and DynamoDB data model

### License
This project is licensed under the MIT License. See [LICENSE](LICENSE).
