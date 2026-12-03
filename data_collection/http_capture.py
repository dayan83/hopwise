"""Bounded HTTP fetching shared by local and cloud collectors."""

import time
import httpx
import safe_logging  # Stable transport-log redaction.
from data_collection.config import CollectionError


CONTENT_TYPES = {"application/x-protobuf", "application/protobuf", "application/octet-stream",
                 "application/vnd.google.protobuf", "application/x-google-protobuf"}


def fetch_feed(config, feed, *, transport=None, sleep=time.sleep, monotonic=time.monotonic, deadline=None):
    """No redirects, query authentication, environment proxies or implicit retries."""
    deadline = min(monotonic() + 60, deadline) if deadline is not None else monotonic() + 60
    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as client:
        for attempt in range(config.max_retries + 1):
            attempt_started = monotonic()
            if attempt_started >= deadline:
                error = CollectionError("timeout")
                error.attempts = attempt
                raise error
            wait = min(2.0, 0.5 * (2 ** attempt))
            status = None
            try:
                remaining = max(0.001, min(config.timeout_seconds, deadline - attempt_started))
                with client.stream("GET", config.url(feed),
                        timeout=httpx.Timeout(remaining, connect=min(5, remaining)), headers={
                        "KeyID": config.key.get_secret_value(), "Accept": "application/x-protobuf"}) as response:
                    status = response.status_code
                    if status in {401, 403}:
                        error = CollectionError("authentication")
                        error.http_status = status
                        raise error
                    if status == 429:
                        retry_after = response.headers.get("Retry-After", "")
                        # Honour short waits; defer longer/date-based requests to a
                        # later external run instead of retrying earlier than requested.
                        if retry_after and (not retry_after.isascii() or not retry_after.isdecimal()
                                            or len(retry_after) > 2 or int(retry_after) > 5):
                            error = CollectionError("rate_limited")
                            error.attempts = attempt + 1
                            error.http_status = status
                            raise error
                        wait = float(retry_after) if retry_after else wait
                        category = "rate_limited"
                    elif status in {408, 500, 502, 503, 504}:
                        category = "provider_error"
                    elif status != 200:
                        error = CollectionError("http_error")
                        error.http_status = status
                        raise error
                    else:
                        content_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
                        if content_type and content_type not in CONTENT_TYPES:
                            raise CollectionError("content_type")
                        chunks, total = [], 0
                        for chunk in response.iter_bytes(chunk_size=65536):
                            if monotonic() >= deadline:
                                raise CollectionError("timeout")
                            total += len(chunk)
                            if total > config.max_bytes:
                                raise CollectionError("payload_too_large")
                            chunks.append(chunk)
                        return b"".join(chunks), attempt + 1
            except httpx.TimeoutException:
                category = "timeout"
            except httpx.RequestError:
                category = "connection"
            except CollectionError as error:
                error.attempts = attempt + 1
                raise error from None
            if attempt == config.max_retries:
                error = CollectionError(category)
                error.attempts = attempt + 1
                error.http_status = status
                raise error from None
            if monotonic() + wait >= deadline:
                error = CollectionError("timeout")
                error.attempts = attempt + 1
                raise error
            sleep(wait)

