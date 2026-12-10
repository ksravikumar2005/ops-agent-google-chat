# Step-by-Step Installation & Deployment Guide

This guide walks you through connecting **Google Chat** and **AWS Ops Agent** in 5 plain-English steps with zero local software installation required.

---

## Before You Start: 3 Items to Collect on a Notepad

- [ ] **Google Chat Space Incoming Webhook URL** (created in Step 1)
- [ ] **AWS Ops Agent Space Name or Space ID** (Step 2)
- [ ] **AWS Ops Agent Built-In Webhook URL & Secret** (API Key or HMAC-SHA256 secret, Step 2)

---

## Step 1: Create a Google Chat Space Incoming Webhook

1. Open **[Google Chat](https://chat.google.com/)** and go to your incident Space.
2. Click the **Space name** at the top -> **Apps & integrations** -> **Webhooks** -> **+ Add webhooks**.
3. Enter `AWS Ops Agent` as the name and click **Save**.
4. Copy the webhook URL (`https://chat.googleapis.com/v1/spaces/.../messages?key=...&token=...`) to your notepad.

---

## Step 2: Set Up AWS Ops Agent Space & Built-In Webhook

1. Sign in to the **AWS Management Console**, choose your target region (e.g. `us-east-1`), and open **AWS Ops Agent**.
2. Open your Agent Space (or click **Create agent space** to create a new one).
3. Click the **Capabilities** tab -> **Webhooks** -> **Add webhook** (generic webhook).
4. Pick either **API Key** or **HMAC** authentication (both are natively supported by the Google Apps Script Chat App).
5. Copy the **Webhook URL** and **Secret / API Key** onto your notepad.

---

## Step 3: Run the Guided Setup in AWS CloudShell

1. Open **[AWS CloudShell](https://console.aws.amazon.com/cloudshell/)** in the same AWS region as your Agent Space.
2. Paste this command and press **Enter**:
   ```bash
   git clone https://github.com/ksravikumar2005/ops-agent-google-chat.git
   cd ops-agent-google-chat
   bash cloudshell-setup.sh
   ```
3. Enter your AWS Region, Agent Space, Ops Agent Webhook details, Google Chat Webhook URL, and optional CloudWatch alert email.
4. Run Scenario `1` (Outbound) or Scenario `2` (Bi-directional threaded test) at the end of the wizard to confirm live delivery into Google Chat.

---

## Step 4: Set Up Google Apps Script for Inbound Commands (`/investigate`)

Follow [GOOGLE_CHAT_SETUP.md](GOOGLE_CHAT_SETUP.md) to paste `google-chat-app/Code.gs` and `google-chat-app/appsscript.json` into Google Apps Script, add your 3 Script Properties (`OPS_AGENT_WEBHOOK_URL`, `OPS_AGENT_WEBHOOK_AUTH_TYPE`, `OPS_AGENT_WEBHOOK_SECRET`), and enable the Google Chat API in Google Cloud Console.

---

## Step 5: Verify Both Directions

1. **Google Chat -> AWS**: Type `/investigate High 504 error rate on checkout ALB` in your Space. Confirm the instant card reply, followed 15-30 seconds later by the AWS Ops Agent Task ID card and final RCA card inside the same thread.
2. **AWS -> Google Chat**: Run `bash scripts/create-real-investigation.sh` in CloudShell and watch a new threaded Cards v2 conversation appear in Google Chat.

---

## Teardown & Clean Up

```bash
bash cloudshell-setup.sh --cleanup
```
