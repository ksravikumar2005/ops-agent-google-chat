"""
Google Chat Incoming Webhook Client (Cards v2 + Threading)
Zero-dependency client using Python standard library (urllib.request).
Designed for AWS Lambda runtime without external pip packaging requirements.
"""

import os
import html
import json
import time
import random
import logging
import urllib.request
import urllib.error
import urllib.parse
from typing import Dict, Any, Optional, List

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())

RETRYABLE_HTTP_STATUS_CODES = {429, 502, 503, 504}
MAX_RETRY_AFTER_SECONDS = 15.0


class GoogleChatClientError(Exception):
    """Custom exception for Google Chat webhook client errors."""
    def __init__(self, message: str, status_code: Optional[int] = None, response_body: Optional[str] = None):
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body


def escape_card_text(text: str, max_length: int = 1800) -> str:
    """Safely escape HTML entities for Google Chat Cards v2 text widgets."""
    clean = str(text or "").strip()
    if len(clean) > max_length:
        clean = clean[: max_length - 3].rstrip() + "..."
    return html.escape(clean, quote=False)


class GoogleChatClient:
    """
    Client for posting threaded text and Cards v2 messages to Google Chat
    via Incoming Webhooks (supports default space webhook plus optional per-space webhooks).
    """

    def __init__(
        self,
        default_webhook_url: str,
        space_webhooks: Optional[Dict[str, str]] = None,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 8.0
    ):
        self.default_webhook_url = (default_webhook_url or "").strip()
        self.space_webhooks: Dict[str, str] = {}
        if isinstance(space_webhooks, dict):
            for space_key, url in space_webhooks.items():
                if isinstance(space_key, str) and isinstance(url, str) and url.strip():
                    self.space_webhooks[space_key.strip()] = url.strip()

        self.max_retries = max(0, int(max_retries))
        self.base_backoff_seconds = max(0.1, float(base_backoff_seconds))
        self.max_backoff_seconds = max(self.base_backoff_seconds, float(max_backoff_seconds))

    def resolve_webhook_url(self, space_name: Optional[str] = None) -> str:
        """Select per-space webhook if configured; otherwise fall back to the default space webhook."""
        if space_name:
            key = space_name.strip()
            if key in self.space_webhooks:
                return self.space_webhooks[key]
            # Also match bare space ID (e.g. 'AAAA123' vs 'spaces/AAAA123')
            short_id = key.split("/")[-1]
            if short_id in self.space_webhooks:
                return self.space_webhooks[short_id]
            full_name = f"spaces/{short_id}"
            if full_name in self.space_webhooks:
                return self.space_webhooks[full_name]
        if not self.default_webhook_url:
            raise GoogleChatClientError("No Google Chat webhook URL configured.")
        return self.default_webhook_url

    @staticmethod
    def _with_reply_option(webhook_url: str, reply_option: str = "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD") -> str:
        """Append messageReplyOption query parameter cleanly without breaking existing key/token params."""
        parsed = urllib.parse.urlsplit(webhook_url)
        query_params = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        filtered = [(k, v) for (k, v) in query_params if k != "messageReplyOption"]
        filtered.append(("messageReplyOption", reply_option))
        new_query = urllib.parse.urlencode(filtered)
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))

    @staticmethod
    def _redact_url(webhook_url: str) -> str:
        """Remove key/token query parameters before logging URLs."""
        parsed = urllib.parse.urlsplit(webhook_url)
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

    def _compute_retry_delay(self, attempt: int, retry_after_header: Optional[str] = None) -> float:
        """Compute bounded exponential backoff with full jitter, honoring Retry-After when present."""
        if retry_after_header:
            try:
                parsed = float(str(retry_after_header).strip())
                if parsed > 0:
                    return min(parsed, MAX_RETRY_AFTER_SECONDS)
            except (ValueError, TypeError):
                pass
        ceiling = min(self.max_backoff_seconds, self.base_backoff_seconds * (2 ** attempt))
        return random.uniform(0.1, ceiling)

    def send_message(
        self,
        payload: Dict[str, Any],
        thread_name: Optional[str] = None,
        thread_key: Optional[str] = None,
        space_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Post a message or Cards v2 payload to Google Chat.
        - If thread_name is supplied ('spaces/.../threads/...'), replies directly inside that thread.
        - Else if thread_key is supplied, groups messages into a stable thread by key.
        Returns the Google Chat Message response JSON (including thread.name).
        """
        target_space = space_name
        if not target_space and thread_name and thread_name.startswith("spaces/") and "/threads/" in thread_name:
            target_space = thread_name.split("/threads/")[0]

        base_url = self.resolve_webhook_url(target_space)
        body_payload = dict(payload)

        if thread_name:
            body_payload["thread"] = {"name": thread_name}
            request_url = self._with_reply_option(base_url, "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD")
        elif thread_key:
            body_payload["thread"] = {"threadKey": thread_key}
            request_url = self._with_reply_option(base_url, "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD")
        else:
            request_url = base_url

        safe_url = self._redact_url(request_url)
        data_bytes = json.dumps(body_payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=UTF-8",
            "Accept": "application/json",
            "User-Agent": "AWS-Ops-Agent-GoogleChat-Integration/1.0"
        }

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(request_url, data=data_bytes, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read().decode("utf-8")
                    if not raw:
                        return {}
                    return json.loads(raw)
            except urllib.error.HTTPError as e:
                err_body = e.read().decode("utf-8") if e.fp else ""
                if e.code in RETRYABLE_HTTP_STATUS_CODES and attempt < self.max_retries:
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    delay = self._compute_retry_delay(attempt, retry_after)
                    logger.warning(
                        f"Transient Google Chat HTTP {e.code} on {safe_url}; retrying in {delay:.2f}s "
                        f"(attempt {attempt + 1}/{self.max_retries}).",
                        extra={"fields": {"endpoint": safe_url, "statusCode": e.code, "attempt": attempt + 1}}
                    )
                    time.sleep(delay)
                    continue
                logger.error(
                    f"Google Chat HTTPError {e.code} on {safe_url}: {err_body[:500]}",
                    extra={"fields": {"endpoint": safe_url, "statusCode": e.code}}
                )
                raise GoogleChatClientError(
                    f"Google Chat API Error [{e.code}]: {err_body}",
                    status_code=e.code,
                    response_body=err_body
                )
            except (urllib.error.URLError, TimeoutError) as e:
                reason = getattr(e, "reason", str(e))
                if attempt < self.max_retries:
                    delay = self._compute_retry_delay(attempt)
                    logger.warning(
                        f"Transient Google Chat network error on {safe_url}: {reason}; retrying in {delay:.2f}s "
                        f"(attempt {attempt + 1}/{self.max_retries}).",
                        extra={"fields": {"endpoint": safe_url, "attempt": attempt + 1}}
                    )
                    time.sleep(delay)
                    continue
                logger.error(
                    f"Google Chat URLError on {safe_url}: {reason}",
                    extra={"fields": {"endpoint": safe_url}}
                )
                raise GoogleChatClientError(f"Google Chat Network Error: {reason}")
            except Exception as e:
                logger.error(
                    f"Unexpected error calling Google Chat {safe_url}: {str(e)}",
                    extra={"fields": {"endpoint": safe_url}}
                )
                raise GoogleChatClientError(f"Unexpected Error: {str(e)}")

        raise GoogleChatClientError(f"Google Chat retries exhausted for {safe_url}")


class CardBuilder:
    """Helper to construct Google Chat Cards v2 payloads."""

    @staticmethod
    def decorated_text(top_label: str, text: str, known_icon: Optional[str] = None, wrap_text: bool = True) -> Dict[str, Any]:
        widget: Dict[str, Any] = {
            "topLabel": escape_card_text(top_label, 120),
            "text": text,
            "wrapText": wrap_text
        }
        if known_icon:
            widget["startIcon"] = {"knownIcon": known_icon}
        return {"decoratedText": widget}

    @staticmethod
    def text_paragraph(text: str) -> Dict[str, Any]:
        return {"textParagraph": {"text": text}}

    @staticmethod
    def link_button(button_text: str, url: str) -> Dict[str, Any]:
        return {
            "buttonList": {
                "buttons": [
                    {
                        "text": escape_card_text(button_text, 60),
                        "onClick": {
                            "openLink": {
                                "url": url
                            }
                        }
                    }
                ]
            }
        }

    @staticmethod
    def build_card_payload(
        card_id: str,
        title: str,
        subtitle: str,
        sections: List[Dict[str, Any]],
        fallback_text: Optional[str] = None
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "cardsV2": [
                {
                    "cardId": card_id,
                    "card": {
                        "header": {
                            "title": escape_card_text(title, 180),
                            "subtitle": escape_card_text(subtitle, 180)
                        },
                        "sections": sections
                    }
                }
            ]
        }
        if fallback_text:
            payload["text"] = fallback_text[:4000]
        return payload
