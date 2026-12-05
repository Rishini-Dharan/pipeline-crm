"""Delivery adapters and the retry taxonomy.

Retry rule (learned the hard way in the automation-pack project): only retry what
provably never landed — connection refused / DNS failure / connect timeout, HTTP
429 or 503. A read timeout or an HTTP 500 means the request may well have been
processed, so the outcome is *unknown*: the job goes to needs_review and is never
auto-resent (at-most-once beats duplicate sends). A definitive rejection
(4xx other than 429, invalid URL) goes straight to dead_letter.
"""

import json
import socket
import urllib.error
import urllib.request
from typing import Protocol


class DeliveryError(Exception):
    def __init__(self, message: str, *, retryable: bool = False, outcome_unknown: bool = False,
                 response_code: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.outcome_unknown = outcome_unknown
        self.response_code = response_code


class DeliveryAdapter(Protocol):
    def send(self, job) -> None:
        """Deliver one job. Return None on success, raise DeliveryError otherwise."""
        ...


class DryRunAdapter:
    """Dev/test channel: records the would-be delivery, sends nothing."""

    def __init__(self):
        self.sent: list[dict] = []

    def send(self, job) -> None:
        self.sent.append({
            "job_id": job.id,
            "channel": job.channel.value,
            "template_key": job.template_key,
            "recipient": job.recipient,
            "payload": job.payload,
        })


class WebhookAdapter:
    def __init__(self, timeout_seconds: float = 10.0):
        self.timeout_seconds = timeout_seconds

    def send(self, job) -> None:
        body = json.dumps({
            "job_id": job.id,
            "tenant_id": job.tenant_id,
            "template_key": job.template_key,
            "payload": job.payload or {},
            "idempotency_key": job.idempotency_key,
        }).encode()
        req = urllib.request.Request(job.recipient, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Idempotency-Key", job.idempotency_key or job.id)
        req.add_header("X-Pipeline-Job-Id", job.id)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                resp.read()
        except urllib.error.HTTPError as e:
            code = e.code
            if code in (429, 503):
                raise DeliveryError(f"HTTP {code}: retryable", retryable=True) from e
            if 500 <= code < 600:
                raise DeliveryError(f"HTTP {code}: outcome unknown", outcome_unknown=True) from e
            raise DeliveryError(f"HTTP {code}: definitively rejected") from e
        except urllib.error.URLError as e:
            reason = e.reason
            if isinstance(reason, (ConnectionRefusedError, socket.gaierror, TimeoutError)):
                raise DeliveryError(f"connect failed ({reason!r}): provably not delivered", retryable=True) from e
            raise DeliveryError(f"URL error ({reason!r}): outcome unknown", outcome_unknown=True) from e
        except (TimeoutError, socket.timeout) as e:
            # Read timeout: the server may have processed the request already.
            raise DeliveryError(f"read timeout: outcome unknown ({e!r})", outcome_unknown=True) from e
        except (ValueError, urllib.error.HTTPError) as e:
            raise DeliveryError(f"invalid recipient URL: {e!r}") from e


def get_delivery_adapters() -> dict[str, DeliveryAdapter]:
    """DI provider (tests override this). Keys are Channel values."""
    return {
        "dry_run": DryRunAdapter(),
        "webhook": WebhookAdapter(),
    }
