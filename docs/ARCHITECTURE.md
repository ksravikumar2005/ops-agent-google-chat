# Technical Architecture & Event Specifications

This document details the bi-directional architecture, thread correlation protocol, DynamoDB data model, and AWS Well-Architected design connecting **Google Chat** and **AWS Ops Agent** with zero public AWS Lambda endpoints.

---

## 1. System Architecture & Bi-Directional Flow

1. **Inbound Trigger (Google Chat -> AWS Ops Agent)**:
   - A responder runs `/investigate <symptom>` or `@AWS Ops Agent <symptom>` in a Google Chat Space.
   - The **Google Apps Script Chat App** (`google-chat-app/Code.gs`) captures `event.message.thread.name` (`spaces/{spaceId}/threads/{threadId}`), builds the exact AWS Ops Agent incident JSON payload (tagging `[GChat {spaceId}/{threadId}]` and `data.googleChatThreadName`), and sends it directly to the **AWS Ops Agent Built-In Webhook** using either **API Key (`Authorization: Bearer <key>`)** or **HMAC-SHA256 (`x-amzn-event-timestamp` + `x-amzn-event-signature`)**.
   - Apps Script immediately returns a synchronous Cards v2 acknowledgment right inside that thread.
2. **Outbound Updates & RCA (AWS Ops Agent -> Google Chat)**:
   - AWS Ops Agent emits native `aws.aidevops` events to **Amazon EventBridge**.
   - EventBridge invokes `EventHandler` Lambda (`arm64`, X-Ray Active, 5 EventBridge retries + 2 Lambda async retries + **SQS Dead-Letter Queue** fallback).
   - If the investigation correlates to an originating Google Chat thread (`spaces/.../threads/...`), `EventHandler` posts Cards v2 updates directly into that **exact same thread** using `thread.name` + `messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD`.
   - If the investigation originated from a non-Chat AWS alert (CloudWatch Alarm, Console, CLI), `EventHandler` starts a single new thread using `thread.threadKey = "ops-agent-<taskId>"`, persists the returned `thread.name` in DynamoDB, and replies to that thread for every subsequent update and final RCA.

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

---

## 2. End-to-End Event Sequence

```mermaid
sequenceDiagram
    autonumber
    participant GC as Google Chat Space
    participant GAS as Google Apps Script Chat App
    participant OA as AWS Ops Agent
    participant EB as Amazon EventBridge
    participant L as EventHandler Lambda
    participant DDB as Amazon DynamoDB

    GC->>GAS: User runs /investigate (carries thread.name)
    GAS->>OA: POST Built-In Webhook (API Key or HMAC-SHA256 + thread tag)
    GAS-->>GC: Instant Cards v2 Ack in thread
    OA->>EB: Emit Investigation Created (aws.aidevops)
    EB->>L: Trigger EventHandler Lambda
    L->>DDB: Check taskId (Idempotency Guard)
    L->>OA: Optional get-backlog-task for thread correlation
    L->>GC: POST Cards v2 Ack into exact thread.name
    L->>DDB: Save taskId <-> thread.name with 90-day TTL
    OA->>EB: Emit Investigation Completed (aws.aidevops)
    EB->>L: Trigger EventHandler Lambda
    L->>OA: Query get-backlog-task, list-recommendations, list-journal-records
    L->>GC: POST Cards v2 Full RCA & Remediations into same thread.name
    L->>DDB: Update status to COMPLETED and refresh TTL
```

---

## 3. Inbound Ops Agent Webhook Payload Contract

```json
{
  "eventType": "incident",
  "incidentId": "spaces/AAAA12345/threads/BBBB67890",
  "action": "created",
  "priority": "HIGH",
  "title": "[GChat AAAA12345/BBBB67890] High 504 errors on checkout ALB",
  "description": "Requested from Google Chat (AWS Incidents) by Engineer Name:\nHigh 504 errors on checkout ALB",
  "timestamp": "2026-12-10T16:30:00.000Z",
  "service": "AWS Incidents",
  "data": {
    "googleChatThreadName": "spaces/AAAA12345/threads/BBBB67890",
    "googleChatSpaceName": "spaces/AAAA12345",
    "googleChatSpaceDisplayName": "AWS Incidents",
    "requester": "Engineer Name"
  }
}
```

---

## 4. DynamoDB Data Model

Table Name: `ops-agent-google-chat-mappings`  
Billing Mode: `PAY_PER_REQUEST` (On-Demand), PITR enabled, SSE enabled, `DeletionPolicy: Retain`, TTL on `expiresAt`.

| Attribute | Type | Description |
| :--- | :--- | :--- |
| `taskId` (**Partition Key**) | `String` | AWS Ops Agent task ID (`tsk-xxxx`) or reverse lookup (`THREAD#spaces/.../threads/...`). |
| `gchatThreadName` | `String` | Full Google Chat thread resource name (`spaces/{spaceId}/threads/{threadId}`). |
| `gchatSpaceName` | `String` | Google Chat space resource name (`spaces/{spaceId}`) for multi-space webhook routing. |
| `gchatThreadKey` | `String` | Fallback thread key (`ops-agent-<taskId>`) for AWS-initiated threads. |
| `agentSpaceId` | `String` | AWS Ops Agent Space identifier. |
| `executionId` | `String` | AWS Ops Agent execution identifier. |
| `status` | `String` | `INVESTIGATION_CREATED`, `IN_PROGRESS`, `COMPLETED`, or `FAILED`. |
| `summary` | `String` | Short incident summary. |
| `createdAt` | `String` | ISO 8601 UTC creation timestamp. |
| `updatedAt` | `String` | ISO 8601 UTC last update timestamp. |
| `expiresAt` | `Number` | Unix epoch timestamp for automatic DynamoDB TTL cleanup (default: 90 days). |

---

## 5. AWS Well-Architected Security, Reliability & Observability Controls

1. **Zero Public AWS Endpoints**: No public Lambda Function URL or API Gateway is deployed.
2. **Least-Privilege IAM**: Lambda execution role grants only read-only Ops Agent telemetry actions (`GetBacklogTask`, `ListRecommendations`, `ListJournalRecords`, `GetAgentSpace`, `ListAgentSpaces`), scoped DynamoDB access, scoped Secrets Manager read access, SQS DLQ send access, and X-Ray tracing.
3. **Secrets & Transport Security**: Google Chat webhook URLs (which contain `key` and `token` query parameters) are stored in KMS-encrypted Secrets Manager and redacted before logging. SQS and SNS resource policies enforce `aws:SecureTransport: true`.
4. **Failure Isolation**: EventBridge 5-retry policy + Lambda async `OnFailure` destination to an encrypted **SQS Dead-Letter Queue** (14-day retention) + bounded exponential backoff with jitter (`Retry-After` aware) in `gchat_client.py` for Google Chat HTTP `429`/`502`/`503`/`504` responses.
5. **Observability**: Structured JSON logs (30-day retention), **AWS X-Ray Active Tracing**, and 3 **CloudWatch Alarms** (`Errors`, `Throttles`, `DLQ-Messages`) with optional SNS email notifications.
6. **Efficiency & Sustainability**: Pure Python standard-library Lambda on **AWS Graviton2 (`arm64`)** and 90-day DynamoDB TTL auto-expiration.
