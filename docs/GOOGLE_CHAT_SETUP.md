# Google Chat Configuration Guide (Incoming Webhooks + Apps Script Chat App)

This guide explains how to configure both directions of the Google Chat integration without exposing any public AWS Lambda Function URLs.

---

## Part 1: Outbound Setup (AWS Ops Agent -> Google Chat)

Outbound updates use **Google Chat Incoming Webhooks** with `messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD` so every update for an investigation stays grouped in a single thread.

1. Open **[Google Chat](https://chat.google.com/)** and open your Space (for example, `AWS Incidents`).
2. Click the Space title dropdown -> **Apps & integrations** -> **Webhooks** -> **+ Add webhooks**.
3. Name: `AWS Ops Agent` -> click **Save**.
4. Copy the generated webhook URL and provide it during `bash cloudshell-setup.sh`.

### Supporting Multiple Google Chat Spaces (Optional)
If your team uses multiple Google Chat Spaces (for example, `#payments-incidents` and `#platform-incidents`), you can route replies back to the exact originating Space by adding a `gchat_space_webhooks` map inside your AWS Secrets Manager secret `ops-agent/google-chat-credentials`:

```json
{
  "gchat_webhook_url": "https://chat.googleapis.com/v1/spaces/AAAA_DEFAULT/messages?key=...&token=...",
  "gchat_space_webhooks": {
    "spaces/AAAA_PAYMENTS": "https://chat.googleapis.com/v1/spaces/AAAA_PAYMENTS/messages?key=...&token=...",
    "spaces/AAAA_PLATFORM": "https://chat.googleapis.com/v1/spaces/AAAA_PLATFORM/messages?key=...&token=..."
  },
  "ops_agent_webhook_url": "https://event-ai.us-east-1.api.aws/webhook/generic/...",
  "ops_agent_webhook_auth_type": "api_key",
  "ops_agent_webhook_secret": "..."
}
```

When Lambda receives an event correlated to `spaces/AAAA_PAYMENTS/threads/BBBB123`, it automatically selects the matching webhook URL from `gchat_space_webhooks` and falls back to `gchat_webhook_url` for any unmapped Space.

---

## Part 2: Inbound Setup (Google Chat -> AWS Ops Agent via Apps Script)

Using **Google Apps Script** lets your Chat App run natively inside Google Workspace and call the **AWS Ops Agent Built-In Webhook** directly using either **API Key** (`Authorization: Bearer <key>`) or **HMAC-SHA256** (`x-amzn-event-timestamp` + `x-amzn-event-signature`).

### 1. Create the Google Apps Script Project
1. Go to **[script.google.com](https://script.google.com/)** and click **New project**.
2. Rename the project to `AWS Ops Agent Chat`.
3. Copy the entire contents of [Code.gs](../google-chat-app/Code.gs) into the editor's `Code.gs` file and click **Save**.
4. Click **Project Settings** (gear icon on the left) and check **Show "appsscript.json" manifest file in editor**.
5. Return to the **Editor**, open `appsscript.json`, and paste the contents of [appsscript.json](../google-chat-app/appsscript.json). Click **Save**.

### 2. Add Your 3 Script Properties (No Hardcoded Secrets)
1. Click **Project Settings** -> scroll down to **Script Properties** -> click **Add script property**.
2. Add these 3 properties:
   - `OPS_AGENT_WEBHOOK_URL`: `https://event-ai.<region>.api.aws/webhook/generic/<your-webhook-id>`
   - `OPS_AGENT_WEBHOOK_AUTH_TYPE`: `api_key` *(or `hmac` if you selected HMAC in AWS Ops Agent)*
   - `OPS_AGENT_WEBHOOK_SECRET`: `<Your AWS Ops Agent Webhook API Key or HMAC Secret>`
3. Click **Save script properties**.

### 3. Link a Google Cloud Project & Create an Apps Script Deployment
1. In **[Google Cloud Console](https://console.cloud.google.com/)**, create or select a Google Cloud project and note its numeric **Project Number** (on the Dashboard).
2. Enable the **Google Chat API** in that Google Cloud project (**APIs & Services > Library > Google Chat API > Enable**).
3. Back in Apps Script **Project Settings > Google Cloud Platform (GCP) Project**, click **Change project**, paste your numeric **Project Number**, and click **Set project**.
4. Click **Deploy** (top right) -> **New deployment** -> type **Add-on** -> click **Deploy** -> copy the **Deployment ID**.

### 4. Register the Chat App & Slash Commands in Google Cloud Console
1. In Google Cloud Console, open **APIs & Services > Enabled APIs & services > Google Chat API > Configuration**.
2. Fill in:
   - **App name**: `AWS Ops Agent`
   - **Avatar URL**: Any HTTPS PNG icon URL
   - **Description**: `Trigger autonomous AWS Ops Agent incident investigations and receive threaded RCA updates.`
   - **Interactive features**: Enable **Receive 1:1 messages** and **Join spaces and group conversations**.
   - **Connection settings**: Select **Apps Script project** and paste your **Deployment ID**.
   - **Commands** (click **Add a command**):
     - Command 1: Name `/investigate`, Command ID `1`, Command type `Slash command`, Description `Start an AWS Ops Agent investigation`
     - Command 2: Name `/ops-help`, Command ID `2`, Command type `Slash command`, Description `Show AWS Ops Agent usage examples`
   - **Visibility**: Restrict to your Google Workspace domain or specific test users/groups.
3. Click **Save**.

### 5. Add the App to Your Space & Use It
1. In Google Chat, open your Space -> **Apps & integrations** -> **+ Add apps** -> search for `AWS Ops Agent` -> click **Add**.
2. Test with:
   - `/investigate High latency on checkout Lambda in us-east-1`
   - `/investigate [CRITICAL] Production RDS failover detected`
   - `@AWS Ops Agent why is CloudFront returning 502 errors?`
