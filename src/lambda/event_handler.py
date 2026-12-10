"""
AWS Ops Agent to Google Chat EventBridge Integration Handler
Handles lifecycle events from 'aws.aidevops' and posts threaded Cards v2 updates
to Google Chat via Incoming Webhooks.
State is maintained in Amazon DynamoDB to map taskId <-> Google Chat thread.name.
"""

import os
import re
import json
import time
import logging
from datetime import datetime, timezone
from typing import Dict, Any, Optional, Tuple

import boto3
from botocore.exceptions import ClientError
from gchat_client import GoogleChatClient, CardBuilder, escape_card_text


class JsonLogFormatter(logging.Formatter):
    """Zero-dependency structured JSON formatter for CloudWatch Logs Insights."""

    def format(self, record: logging.LogRecord) -> str:
        log_entry: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra_fields = getattr(record, "fields", None)
        if isinstance(extra_fields, dict):
            log_entry.update(extra_fields)
        if record.exc_info:
            log_entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_entry, default=str)


def _configure_logging() -> logging.Logger:
    root_logger = logging.getLogger()
    root_logger.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
    formatter = JsonLogFormatter()
    if root_logger.handlers:
        for handler in root_logger.handlers:
            handler.setFormatter(formatter)
    else:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)
    return root_logger


logger = _configure_logging()

# AWS Clients
secrets_client = boto3.client("secretsmanager")
dynamodb = boto3.resource("dynamodb")

# Environment configuration
SECRET_NAME = os.environ.get("GCHAT_SECRET_NAME", "ops-agent/google-chat-credentials")
DYNAMODB_TABLE_NAME = os.environ.get("DYNAMODB_TABLE_NAME", "ops-agent-google-chat-mappings")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
try:
    TTL_DAYS = max(1, int(os.environ.get("TTL_DAYS", "90")))
except (ValueError, TypeError):
    TTL_DAYS = 90

# Warm container caches
_CACHED_GCHAT_CLIENT: Optional[GoogleChatClient] = None
_CACHED_DDB_TABLE = None

# Correlation patterns for Google Chat threads
# Full resource path: spaces/AAAA12345/threads/BBBB67890
GCHAT_THREAD_PATH_RE = re.compile(r"(spaces/[A-Za-z0-9_-]+/threads/[A-Za-z0-9_.-]+)")
# Embedded tag added by Google Apps Script Chat App: [GChat SPACE_ID/THREAD_ID]
GCHAT_TAG_RE = re.compile(r"\[GChat\s+([A-Za-z0-9_-]+)/([A-Za-z0-9_.-]+)\]", re.IGNORECASE)


def _compute_ttl_epoch(days: int = TTL_DAYS) -> int:
    """Return Unix epoch seconds for DynamoDB TTL expiration."""
    return int(time.time()) + (days * 86400)


def get_gchat_client() -> GoogleChatClient:
    """Retrieve Google Chat webhook configuration from Secrets Manager with warm caching."""
    global _CACHED_GCHAT_CLIENT
    if _CACHED_GCHAT_CLIENT is not None:
        return _CACHED_GCHAT_CLIENT

    logger.info(f"Retrieving Google Chat credentials from secret: {SECRET_NAME}")
    try:
        response = secrets_client.get_secret_value(SecretId=SECRET_NAME)
        secret_data = json.loads(response["SecretString"])

        default_url = (
            secret_data.get("gchat_webhook_url")
            or secret_data.get("google_chat_webhook_url")
            or secret_data.get("webhookUrl")
            or ""
        )
        space_webhooks = secret_data.get("gchat_space_webhooks") or secret_data.get("spaceWebhooks") or {}

        if not default_url and not space_webhooks:
            raise ValueError("Secret must contain 'gchat_webhook_url' (or 'gchat_space_webhooks').")

        _CACHED_GCHAT_CLIENT = GoogleChatClient(
            default_webhook_url=default_url,
            space_webhooks=space_webhooks
        )
        return _CACHED_GCHAT_CLIENT
    except ClientError as e:
        logger.error(f"Failed to fetch secret '{SECRET_NAME}': {e}")
        raise


def get_state_table():
    """Retrieve DynamoDB Table resource with warm caching."""
    global _CACHED_DDB_TABLE
    if _CACHED_DDB_TABLE is None:
        _CACHED_DDB_TABLE = dynamodb.Table(DYNAMODB_TABLE_NAME)
    return _CACHED_DDB_TABLE


def get_task_item(task_id: str) -> Optional[Dict[str, Any]]:
    """Look up full DynamoDB item for a given Ops Agent taskId."""
    table = get_state_table()
    try:
        resp = table.get_item(Key={"taskId": task_id})
        return resp.get("Item")
    except Exception as e:
        logger.warning(f"Error querying DynamoDB for taskId {task_id}: {e}", extra={"fields": {"taskId": task_id}})
    return None


def save_mapping(
    task_id: str,
    thread_name: str,
    space_name: str,
    agent_space_id: str,
    execution_id: str,
    status: str,
    summary: str,
    thread_key: str = ""
):
    """Save taskId <-> Google Chat thread.name mapping (and reverse THREAD# lookup) with TTL."""
    table = get_state_table()
    now_iso = datetime.now(timezone.utc).isoformat()
    expires_at = _compute_ttl_epoch()
    try:
        item = {
            "taskId": task_id,
            "gchatThreadName": thread_name,
            "gchatSpaceName": space_name,
            "gchatThreadKey": thread_key or f"ops-agent-{task_id}",
            "agentSpaceId": agent_space_id,
            "executionId": execution_id,
            "status": status,
            "summary": summary[:500],
            "createdAt": now_iso,
            "updatedAt": now_iso,
            "expiresAt": expires_at
        }
        table.put_item(Item=item)

        if thread_name:
            table.put_item(
                Item={
                    "taskId": f"THREAD#{thread_name}",
                    "activeTaskId": task_id,
                    "gchatSpaceName": space_name,
                    "agentSpaceId": agent_space_id,
                    "status": "IN_PROGRESS" if status in ["INVESTIGATION_CREATED", "IN_PROGRESS"] else status,
                    "createdAt": now_iso,
                    "updatedAt": now_iso,
                    "expiresAt": expires_at
                }
            )
        logger.info(
            f"Saved mapping: {task_id} <-> {thread_name or thread_key}",
            extra={"fields": {"taskId": task_id, "threadName": thread_name, "spaceName": space_name, "status": status, "expiresAt": expires_at}}
        )
    except Exception as e:
        logger.error(
            f"Failed to save mapping to DynamoDB: {e}",
            extra={"fields": {"taskId": task_id, "threadName": thread_name}}
        )


def update_mapping_status(task_id: str, status: str, thread_name: Optional[str] = None):
    """Update investigation status, timestamp, and TTL expiration in DynamoDB."""
    table = get_state_table()
    now_iso = datetime.now(timezone.utc).isoformat()
    expires_at = _compute_ttl_epoch()
    try:
        if thread_name:
            table.update_item(
                Key={"taskId": task_id},
                UpdateExpression="SET #s = :s, updatedAt = :u, expiresAt = :ttl, gchatThreadName = :tn",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": status, ":u": now_iso, ":ttl": expires_at, ":tn": thread_name}
            )
        else:
            table.update_item(
                Key={"taskId": task_id},
                UpdateExpression="SET #s = :s, updatedAt = :u, expiresAt = :ttl",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": status, ":u": now_iso, ":ttl": expires_at}
            )
    except Exception as e:
        logger.warning(
            f"Failed to update mapping status in DynamoDB for {task_id}: {e}",
            extra={"fields": {"taskId": task_id, "status": status}}
        )


def _find_gchat_thread_in_dict(obj: Any) -> Tuple[Optional[str], Optional[str]]:
    """
    Search known webhook/task fields for an originating Google Chat thread.name and space.name.
    Returns (thread_name, space_name).
    """
    if not isinstance(obj, dict):
        return None, None

    # 1. Explicit fields sent by Google Apps Script Chat App
    for field in ("googleChatThreadName", "gchatThreadName", "threadName", "incidentId", "incident_id", "referenceId", "externalId"):
        val = obj.get(field)
        if isinstance(val, str):
            match = GCHAT_THREAD_PATH_RE.search(val.strip())
            if match:
                tname = match.group(1)
                sname = tname.split("/threads/")[0]
                return tname, sname

    # 2. Nested dictionaries
    for nested_key in ("data", "object", "metadata", "supportMetadata", "reference"):
        nested = obj.get(nested_key)
        if isinstance(nested, dict):
            tname, sname = _find_gchat_thread_in_dict(nested)
            if tname:
                return tname, sname

    # 3. Embedded tag in title / symptom / description: [GChat SPACE_ID/THREAD_ID] or full spaces/.../threads/...
    for text_field in ("title", "symptom", "summary", "description"):
        val = obj.get(text_field)
        if isinstance(val, str):
            path_match = GCHAT_THREAD_PATH_RE.search(val)
            if path_match:
                tname = path_match.group(1)
                sname = tname.split("/threads/")[0]
                return tname, sname
            tag_match = GCHAT_TAG_RE.search(val)
            if tag_match:
                space_id, thread_id = tag_match.group(1), tag_match.group(2)
                sname = f"spaces/{space_id}"
                tname = f"spaces/{space_id}/threads/{thread_id}"
                return tname, sname

    return None, None


def _get_ops_agent_client(region: str):
    """Instantiate the AWS Ops Agent boto3 client with backward-compatible service names."""
    for c_name in ("ops-agent", "devops-agent", "aidevops"):
        try:
            return boto3.client(c_name, region_name=region)
        except Exception:
            continue
    return None


def discover_originating_gchat_thread(
    event: Dict[str, Any],
    agent_space_id: str,
    task_id: str,
    region: str
) -> Tuple[Optional[str], Optional[str]]:
    """
    Detect if an investigation was triggered from an existing Google Chat thread
    (via the Google Apps Script Chat App calling AWS Ops Agent's built-in webhook).
    """
    detail = event.get("detail", {})
    thread_name, space_name = _find_gchat_thread_in_dict(detail)

    if not thread_name and agent_space_id and task_id and agent_space_id != "UNKNOWN_SPACE" and task_id != "UNKNOWN_TASK":
        client = _get_ops_agent_client(region)
        if client:
            try:
                task_resp = client.get_backlog_task(agentSpaceId=agent_space_id, taskId=task_id)
                task = task_resp.get("task", {})
                thread_name, space_name = _find_gchat_thread_in_dict(task)
            except Exception as e:
                logger.debug(f"Could not inspect backlog task {task_id} for Google Chat correlation: {e}")

    if thread_name:
        logger.info(
            f"Correlated investigation '{task_id}' to originating Google Chat thread '{thread_name}'.",
            extra={"fields": {"taskId": task_id, "threadName": thread_name, "spaceName": space_name}}
        )
    return thread_name, space_name


def build_console_url(agent_space_id: str, task_id: str, region: str = "us-east-1") -> str:
    """Generate AWS Console deep link for the Ops Agent Space / Task."""
    return f"https://{region}.console.aws.amazon.com/aidevops/home?region={region}#/spaces/{agent_space_id}/tasks/{task_id}"


def fetch_investigation_details(
    agent_space_id: str,
    task_id: str,
    execution_id: Optional[str] = None,
    region: str = "us-east-1"
) -> Dict[str, Any]:
    """
    Query AWS Ops Agent read-only APIs to extract full Root Cause Analysis (RCA),
    recommendations, diagnostic evidence, and affected AWS resources.
    """
    results: Dict[str, Any] = {
        "root_cause": None,
        "recommendations": [],
        "affected_resources": [],
        "findings": [],
        "execution_id": execution_id
    }

    client = _get_ops_agent_client(region)
    if not client:
        logger.warning("Could not instantiate AWS Ops Agent boto3 client for RCA extraction.")
        return results

    # 1. Fetch Backlog Task Details
    try:
        task_resp = client.get_backlog_task(agentSpaceId=agent_space_id, taskId=task_id)
        task = task_resp.get("task", {})
        if not results["execution_id"]:
            results["execution_id"] = task.get("executionId")

        status_reason = task.get("statusReason")
        if status_reason and not results["root_cause"]:
            results["root_cause"] = status_reason

        meta = task.get("metadata") or {}
        if isinstance(meta, dict):
            for k in ("rootCause", "root_cause", "findings", "summary", "conclusion"):
                if meta.get(k):
                    results["root_cause"] = meta.get(k)
                    break
            if isinstance(meta.get("recommendations"), list):
                results["recommendations"].extend(meta["recommendations"])
            if isinstance(meta.get("affectedResources"), list):
                results["affected_resources"].extend(meta["affectedResources"])
    except Exception as e:
        logger.warning(f"Error calling get_backlog_task for {task_id}: {e}", extra={"fields": {"taskId": task_id}})

    # 2. Fetch Recommendations
    try:
        recs_resp = client.list_recommendations(agentSpaceId=agent_space_id, taskId=task_id)
        for rec in recs_resp.get("recommendations", []):
            rec_title = rec.get("title", "")
            rec_priority = rec.get("priority", "HIGH")
            rec_content = rec.get("content", {})
            summary = rec_content.get("summary", "")
            spec = rec_content.get("spec", "")

            rec_text = f"[{rec_priority}] {rec_title}"
            if summary and summary != rec_title:
                rec_text += f" - {summary}"
            if spec:
                rec_text += f" (Remediation: {spec[:300]})"
            results["recommendations"].append(rec_text)
    except Exception as e:
        logger.warning(f"Error calling list_recommendations for {task_id}: {e}", extra={"fields": {"taskId": task_id}})

    # 3. Fetch Journal Records
    active_exec_id = results["execution_id"]
    if active_exec_id:
        try:
            j_resp = client.list_journal_records(
                agentSpaceId=agent_space_id,
                executionId=active_exec_id,
                order="DESC",
                maxItems=25
            )
            for r in j_resp.get("records", []):
                content = r.get("content")
                rtype = str(r.get("recordType", "")).upper()
                text = ""
                if isinstance(content, str):
                    text = content
                elif isinstance(content, dict):
                    text = (
                        content.get("summary")
                        or content.get("text")
                        or content.get("analysis")
                        or content.get("findings")
                        or content.get("message")
                        or json.dumps(content)
                    )

                if text:
                    if any(k in rtype for k in ("CONCLUSION", "SUMMARY", "HYPOTHESIS", "ANALYSIS", "RCA", "RESULT")):
                        if not results["root_cause"] or len(text) > len(str(results["root_cause"])):
                            results["root_cause"] = text
                    if len(text) > 20 and not any(text in f for f in results["findings"]):
                        results["findings"].append(f"[{rtype}] {text[:400]}")
        except Exception as e:
            logger.warning(f"Error calling list_journal_records for execution {active_exec_id}: {e}")

    return results


def handle_investigation_created(event: Dict[str, Any], gchat: GoogleChatClient):
    """
    Handle 'Investigation Created' event:
    - Skip if taskId already mapped (idempotency guard).
    - If originated from Google Chat, reply directly inside that exact thread.
    - Otherwise, start a brand-new Google Chat thread with Cards v2 and store thread.name.
    """
    detail = event.get("detail", {})
    metadata = detail.get("metadata", {})
    data = detail.get("data", {})
    region = event.get("region", AWS_REGION)
    account_id = event.get("account", "Unknown")

    task_id = metadata.get("task_id") or metadata.get("taskId") or "UNKNOWN_TASK"
    agent_space_id = metadata.get("agent_space_id") or metadata.get("agentSpaceId") or "UNKNOWN_SPACE"
    execution_id = metadata.get("execution_id") or metadata.get("executionId") or "UNKNOWN_EXECUTION"

    existing_item = get_task_item(task_id)
    if existing_item:
        logger.info(
            f"Idempotency Guard: Task '{task_id}' already mapped to thread '{existing_item.get('gchatThreadName')}'. Skipping duplicate.",
            extra={"fields": {"taskId": task_id}}
        )
        return

    symptom = (
        data.get("symptom")
        or data.get("title")
        or data.get("description")
        or f"Autonomous Operational Investigation for Space {agent_space_id}"
    )
    # Strip internal correlation tag for clean human-facing display
    clean_symptom = GCHAT_TAG_RE.sub("", symptom).strip() or symptom
    priority = str(data.get("priority", "HIGH")).upper()
    console_link = build_console_url(agent_space_id, task_id, region)

    originating_thread, originating_space = discover_originating_gchat_thread(event, agent_space_id, task_id, region)
    thread_key = f"ops-agent-{task_id}"

    sections = [
        {
            "header": "Investigation Context",
            "widgets": [
                CardBuilder.decorated_text("Symptom", f"<b>{escape_card_text(clean_symptom, 500)}</b>", "DESCRIPTION"),
                CardBuilder.decorated_text("Priority", escape_card_text(priority, 40), "BOOKMARK"),
                CardBuilder.decorated_text("AWS Account / Region", f"{escape_card_text(account_id)} / {escape_card_text(region)}", "MAP_PIN"),
                CardBuilder.decorated_text("Task ID", escape_card_text(task_id, 120), "TICKET"),
                CardBuilder.decorated_text("Agent Space ID", escape_card_text(agent_space_id, 120), "STAR"),
                CardBuilder.link_button("Open in AWS Ops Agent", console_link)
            ]
        }
    ]

    if originating_thread:
        card_payload = CardBuilder.build_card_payload(
            card_id=f"ops-agent-ack-{task_id}",
            title="AWS Ops Agent Investigation Started",
            subtitle="Correlated with this Google Chat thread",
            sections=sections,
            fallback_text=f"AWS Ops Agent investigation started (Task ID: {task_id}): {clean_symptom}"
        )
        resp = gchat.send_message(card_payload, thread_name=originating_thread, space_name=originating_space)
        resolved_thread = (resp.get("thread") or {}).get("name") or originating_thread
        resolved_space = (resp.get("space") or {}).get("name") or originating_space or ""
    else:
        card_payload = CardBuilder.build_card_payload(
            card_id=f"ops-agent-created-{task_id}",
            title="AWS Ops Agent Investigation Started",
            subtitle=f"Priority: {priority} | Automated AWS Detection",
            sections=sections,
            fallback_text=f"[AWS Ops Agent] Investigation Started ({priority}): {clean_symptom}"
        )
        resp = gchat.send_message(card_payload, thread_key=thread_key)
        resolved_thread = (resp.get("thread") or {}).get("name") or ""
        resolved_space = (resp.get("space") or {}).get("name") or ""

    save_mapping(
        task_id=task_id,
        thread_name=resolved_thread,
        space_name=resolved_space,
        agent_space_id=agent_space_id,
        execution_id=execution_id,
        status="INVESTIGATION_CREATED",
        summary=clean_symptom,
        thread_key=thread_key
    )


def handle_investigation_in_progress(event: Dict[str, Any], gchat: GoogleChatClient):
    """Handle 'Investigation In Progress' event by replying inside the mapped Google Chat thread."""
    detail = event.get("detail", {})
    metadata = detail.get("metadata", {})
    data = detail.get("data", {})
    region = event.get("region", AWS_REGION)

    task_id = metadata.get("task_id") or metadata.get("taskId")
    agent_space_id = metadata.get("agent_space_id") or metadata.get("agentSpaceId") or ""
    execution_id = metadata.get("execution_id") or metadata.get("executionId") or ""

    if not task_id:
        logger.warning("No taskId found in In Progress event")
        return

    item = get_task_item(task_id)
    thread_name = item.get("gchatThreadName") if item else None
    space_name = item.get("gchatSpaceName") if item else None
    thread_key = item.get("gchatThreadKey") if item else f"ops-agent-{task_id}"

    if not thread_name:
        originating_thread, originating_space = discover_originating_gchat_thread(event, agent_space_id, task_id, region)
        if originating_thread:
            thread_name = originating_thread
            space_name = originating_space or ""
            save_mapping(
                task_id=task_id,
                thread_name=thread_name,
                space_name=space_name,
                agent_space_id=agent_space_id,
                execution_id=execution_id,
                status="IN_PROGRESS",
                summary="Investigation In Progress",
                thread_key=thread_key
            )

    phase = data.get("phase") or data.get("current_step") or "Collecting CloudWatch metrics, logs, and traces"
    console_link = build_console_url(agent_space_id, task_id, region)

    card_payload = CardBuilder.build_card_payload(
        card_id=f"ops-agent-progress-{task_id}-{int(time.time())}",
        title="AWS Ops Agent Progress Update",
        subtitle=f"Task ID: {task_id}",
        sections=[
            {
                "widgets": [
                    CardBuilder.decorated_text("Current Step", escape_card_text(phase, 600), "CLOCK"),
                    CardBuilder.text_paragraph("AWS Ops Agent is correlating AWS telemetry, logs, and recent changes to isolate root cause."),
                    CardBuilder.link_button("Watch Live in AWS Console", console_link)
                ]
            }
        ],
        fallback_text=f"AWS Ops Agent update ({task_id}): {phase}"
    )

    resp = gchat.send_message(
        card_payload,
        thread_name=thread_name,
        thread_key=None if thread_name else thread_key,
        space_name=space_name
    )
    resolved_thread = (resp.get("thread") or {}).get("name") or thread_name
    if item:
        update_mapping_status(task_id, "IN_PROGRESS", thread_name=resolved_thread)
    else:
        save_mapping(
            task_id=task_id,
            thread_name=resolved_thread or "",
            space_name=(resp.get("space") or {}).get("name") or space_name or "",
            agent_space_id=agent_space_id,
            execution_id=execution_id,
            status="IN_PROGRESS",
            summary=phase,
            thread_key=thread_key
        )


def handle_investigation_completed(event: Dict[str, Any], gchat: GoogleChatClient):
    """
    Handle 'Investigation Completed' event:
    Query AWS Ops Agent APIs for full RCA + recommendations and reply with a rich Cards v2 summary.
    """
    detail = event.get("detail", {})
    metadata = detail.get("metadata", {})
    data = detail.get("data", {})
    region = event.get("region", AWS_REGION)

    task_id = metadata.get("task_id") or metadata.get("taskId")
    agent_space_id = metadata.get("agent_space_id") or metadata.get("agentSpaceId") or ""
    execution_id = metadata.get("execution_id") or metadata.get("executionId") or ""

    if not task_id:
        logger.warning("No taskId found in Completed event")
        return

    item = get_task_item(task_id)
    if item and item.get("status") == "COMPLETED":
        logger.info(
            f"Idempotency Guard: Task '{task_id}' already COMPLETED. Skipping duplicate RCA card.",
            extra={"fields": {"taskId": task_id}}
        )
        return

    thread_name = item.get("gchatThreadName") if item else None
    space_name = item.get("gchatSpaceName") if item else None
    thread_key = item.get("gchatThreadKey") if item else f"ops-agent-{task_id}"

    if not thread_name:
        originating_thread, originating_space = discover_originating_gchat_thread(event, agent_space_id, task_id, region)
        if originating_thread:
            thread_name = originating_thread
            space_name = originating_space or ""

    root_cause = data.get("root_cause") or data.get("findings") or data.get("summary") or data.get("conclusion")
    recommendations = list(data.get("recommendations", []))
    affected_resources = list(data.get("affected_resources", []))
    findings_list = []

    if agent_space_id and task_id:
        logger.info(f"Querying AWS Ops Agent API for full RCA on task {task_id}", extra={"fields": {"taskId": task_id, "agentSpaceId": agent_space_id}})
        api_details = fetch_investigation_details(agent_space_id, task_id, execution_id, region)
        if api_details.get("root_cause"):
            root_cause = api_details["root_cause"]
        if api_details.get("recommendations"):
            recommendations = list(dict.fromkeys(recommendations + api_details["recommendations"]))
        if api_details.get("affected_resources"):
            affected_resources = list(dict.fromkeys(affected_resources + api_details["affected_resources"]))
        if api_details.get("findings"):
            findings_list = api_details["findings"][:4]

    if not root_cause:
        if recommendations:
            root_cause = f"Autonomous analysis complete. AWS Ops Agent identified {len(recommendations)} recommended remediation actions."
        elif findings_list:
            root_cause = "Autonomous diagnostic investigation completed with the findings listed below."
        else:
            root_cause = "Automated investigation concluded. Review full journal and telemetry trace in the AWS Ops Agent console."

    console_link = build_console_url(agent_space_id, task_id, region)

    sections = [
        {
            "header": "Root Cause Analysis (RCA)",
            "widgets": [
                CardBuilder.text_paragraph(escape_card_text(str(root_cause), 1800))
            ]
        }
    ]

    if recommendations:
        rec_lines = "<br>".join([f"- {escape_card_text(str(r), 450)}" for r in recommendations[:6]])
        sections.append({
            "header": "Recommended Remediations",
            "widgets": [CardBuilder.text_paragraph(rec_lines)]
        })

    if findings_list:
        finding_lines = "<br>".join([f"- {escape_card_text(str(f), 350)}" for f in findings_list])
        sections.append({
            "header": "Diagnostic Evidence",
            "collapsible": True,
            "widgets": [CardBuilder.text_paragraph(finding_lines)]
        })

    if affected_resources:
        res_lines = "<br>".join([f"- {escape_card_text(str(r), 200)}" for r in affected_resources[:8]])
        sections.append({
            "header": "Affected AWS Resources",
            "widgets": [CardBuilder.text_paragraph(res_lines)]
        })

    sections.append({
        "widgets": [
            CardBuilder.decorated_text("Task ID", escape_card_text(task_id, 120), "TICKET"),
            CardBuilder.link_button("View Full RCA in AWS Ops Agent", console_link)
        ]
    })

    card_payload = CardBuilder.build_card_payload(
        card_id=f"ops-agent-rca-{task_id}",
        title="AWS Ops Agent Investigation Completed",
        subtitle="Root Cause Analysis & Recommendations Ready",
        sections=sections,
        fallback_text=f"AWS Ops Agent RCA Ready ({task_id}): {str(root_cause)[:300]}"
    )

    resp = gchat.send_message(
        card_payload,
        thread_name=thread_name,
        thread_key=None if thread_name else thread_key,
        space_name=space_name
    )
    resolved_thread = (resp.get("thread") or {}).get("name") or thread_name or ""
    resolved_space = (resp.get("space") or {}).get("name") or space_name or ""

    if item:
        update_mapping_status(task_id, "COMPLETED", thread_name=resolved_thread)
    else:
        save_mapping(
            task_id=task_id,
            thread_name=resolved_thread,
            space_name=resolved_space,
            agent_space_id=agent_space_id,
            execution_id=execution_id,
            status="COMPLETED",
            summary=str(root_cause)[:250],
            thread_key=thread_key
        )
    logger.info(
        f"Posted RCA card to Google Chat thread '{resolved_thread}' for task '{task_id}'.",
        extra={"fields": {"taskId": task_id, "threadName": resolved_thread}}
    )


def handle_investigation_failed(event: Dict[str, Any], gchat: GoogleChatClient):
    """Handle 'Investigation Failed / Timed Out / Cancelled' event."""
    detail = event.get("detail", {})
    metadata = detail.get("metadata", {})
    data = detail.get("data", {})
    region = event.get("region", AWS_REGION)

    task_id = metadata.get("task_id") or metadata.get("taskId")
    agent_space_id = metadata.get("agent_space_id") or metadata.get("agentSpaceId") or ""
    reason = data.get("error_message") or data.get("reason") or "Investigation timed out or encountered diagnostic limits."

    if not task_id:
        return

    item = get_task_item(task_id)
    if item and item.get("status") == "FAILED":
        logger.info(f"Idempotency Guard: Task '{task_id}' already marked FAILED. Skipping duplicate card.")
        return

    thread_name = item.get("gchatThreadName") if item else None
    space_name = item.get("gchatSpaceName") if item else None
    thread_key = item.get("gchatThreadKey") if item else f"ops-agent-{task_id}"

    if not thread_name:
        originating_thread, originating_space = discover_originating_gchat_thread(event, agent_space_id, task_id, region)
        if originating_thread:
            thread_name = originating_thread
            space_name = originating_space or ""

    console_link = build_console_url(agent_space_id, task_id, region)
    card_payload = CardBuilder.build_card_payload(
        card_id=f"ops-agent-failed-{task_id}",
        title="AWS Ops Agent Investigation Failed",
        subtitle="Manual responder triage required",
        sections=[
            {
                "widgets": [
                    CardBuilder.decorated_text("Reason", escape_card_text(str(reason), 800), "DESCRIPTION"),
                    CardBuilder.decorated_text("Task ID", escape_card_text(task_id, 120), "TICKET"),
                    CardBuilder.link_button("Inspect in AWS Ops Agent", console_link)
                ]
            }
        ],
        fallback_text=f"AWS Ops Agent investigation failed ({task_id}): {reason}"
    )

    resp = gchat.send_message(
        card_payload,
        thread_name=thread_name,
        thread_key=None if thread_name else thread_key,
        space_name=space_name
    )
    resolved_thread = (resp.get("thread") or {}).get("name") or thread_name or ""
    if item:
        update_mapping_status(task_id, "FAILED", thread_name=resolved_thread)
    else:
        save_mapping(
            task_id=task_id,
            thread_name=resolved_thread,
            space_name=(resp.get("space") or {}).get("name") or space_name or "",
            agent_space_id=agent_space_id,
            execution_id="",
            status="FAILED",
            summary=str(reason)[:250],
            thread_key=thread_key
        )


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """AWS Lambda entry point for Amazon EventBridge 'aws.aidevops' events."""
    detail_type = event.get("detail-type", "")
    metadata = (event.get("detail") or {}).get("metadata") or {}
    task_id = metadata.get("task_id") or metadata.get("taskId") or ""
    agent_space_id = metadata.get("agent_space_id") or metadata.get("agentSpaceId") or ""
    request_id = getattr(context, "aws_request_id", "") if context else ""
    log_ctx = {
        "detailType": detail_type,
        "eventSource": event.get("source", ""),
        "taskId": task_id,
        "agentSpaceId": agent_space_id,
        "requestId": request_id
    }

    logger.info("Received EventBridge event", extra={"fields": {**log_ctx, "eventId": event.get("id", "")}})

    gchat = get_gchat_client()

    try:
        if detail_type == "Investigation Created":
            handle_investigation_created(event, gchat)
        elif detail_type in ["Investigation In Progress", "Investigation Updated"]:
            handle_investigation_in_progress(event, gchat)
        elif detail_type == "Investigation Completed":
            handle_investigation_completed(event, gchat)
        elif detail_type in ["Investigation Failed", "Investigation Timed Out", "Investigation Cancelled"]:
            handle_investigation_failed(event, gchat)
        else:
            logger.info(
                f"Unhandled detail-type '{detail_type}'. Checking prefix 'Investigation'...",
                extra={"fields": log_ctx}
            )
            if detail_type.startswith("Investigation"):
                handle_investigation_in_progress(event, gchat)
            else:
                logger.info(f"Ignoring non-investigation event detail-type: {detail_type}", extra={"fields": log_ctx})

        logger.info(f"Successfully processed {detail_type}", extra={"fields": log_ctx})
        return {"statusCode": 200, "message": f"Successfully processed {detail_type}"}
    except Exception as e:
        logger.error(f"Error handling event {detail_type}: {str(e)}", exc_info=True, extra={"fields": log_ctx})
        raise
