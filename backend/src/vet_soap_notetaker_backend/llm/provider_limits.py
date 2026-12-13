"""Why a provider said no, when the answer is "it is busy".

A 429 covers two situations that call for opposite advice, and the provider's own error body
is the only thing that tells them apart:

* a **per-minute** limit (RPM/TPM). Those quotas reset on a rolling basis, so capacity comes
  back gradually and the worst case from the moment of the error is about a minute.
* a **daily** quota (RPD), which Google resets at midnight Pacific time. Waiting does
  nothing, and telling the vet to try again shortly would have them retrying every minute
  for the rest of the day without ever learning the account is simply out of requests.

A 5xx is a third thing: not a quota at all, just capacity, and the documented handling is to
back off and retry.

**Nothing but identifiers and numbers is read out of the body.** ``error.message`` quotes the
request URL, which for a provider that takes ``?key=`` carries the API key, so the quota id
goes through the same identifier allow-list ``analytics._error_code`` uses and the retry
delay through a strict duration parse. Neither the message nor the URL is read, logged or
shown.

Deliberately separate from ``http_retry._is_retryable``, which also covers transport errors:
an unreachable provider is not a busy one, and must not be answered with "try again shortly".
"""

import enum
import math
import re

import httpx


class BusyKind(enum.Enum):
    """Why the provider turned a request away, when it was not a deterministic refusal."""

    RATE_LIMITED = "rate_limited"
    QUOTA_EXHAUSTED = "quota_exhausted"
    OVERLOADED = "overloaded"


# Per-minute quotas reset on a rolling basis, so this is the window's upper bound rather than
# a guess: waiting it out always clears a per-minute limit.
ROLLING_WINDOW_SECONDS = 60
# A 5xx is capacity, not a quota. Short enough to be worth waiting out by hand, and the queue
# is retrying in the background regardless.
OVERLOADED_WAIT_SECONDS = 30
# Past this, a delay is not something to ask a vet to stand and wait for.
MAX_WAIT_SECONDS = 120
# A delay this long is the daily quota talking, whatever the body does or doesn't say.
DAILY_DELAY_SECONDS = 3600

# Same shape as analytics._error_code: identifier-ish only, so prose (which quotes the keyed
# URL) can never come out of a body.
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,64}")
# A protobuf Duration, as google.rpc.RetryInfo carries it: "41s", "7.5s".
_DURATION = re.compile(r"(\d+(?:\.\d+)?)s")


def classify(exc: Exception) -> BusyKind | None:
    """Why ``exc`` says the provider is busy, or None if it doesn't.

    None for everything else -- a deterministic 4xx, an unreachable provider, a bug -- so
    every other failure keeps its existing handling.
    """
    if not isinstance(exc, httpx.HTTPStatusError):
        return None
    status = exc.response.status_code
    if status >= 500:
        return BusyKind.OVERLOADED
    if status != 429:
        return None
    quota_id = _quota_id(exc.response)
    if quota_id is not None:
        return (
            BusyKind.QUOTA_EXHAUSTED if "perday" in quota_id.lower() else BusyKind.RATE_LIMITED
        )
    delay = _retry_delay_seconds(exc.response)
    if delay is not None and delay >= DAILY_DELAY_SECONDS:
        return BusyKind.QUOTA_EXHAUSTED
    # The safer default of the two: it asks the vet to wait a short time, which is at worst
    # too optimistic. Guessing the other way would tell them to give up for the day.
    return BusyKind.RATE_LIMITED


def retry_after_seconds(exc: Exception, kind: BusyKind) -> int | None:
    """How long to tell the caller to wait, or None when a number would be meaningless.

    An exhausted daily quota has no useful number: it resets at midnight Pacific, which is
    not a count of seconds anyone should be shown.
    """
    if kind is BusyKind.QUOTA_EXHAUSTED:
        return None
    if kind is BusyKind.OVERLOADED:
        return OVERLOADED_WAIT_SECONDS
    delay = (
        _retry_delay_seconds(exc.response) if isinstance(exc, httpx.HTTPStatusError) else None
    )
    if delay is None:
        return ROLLING_WINDOW_SECONDS
    # Up to the next 5s: the provider's delay is the earliest it will work, and a round
    # number reads better than "try again in 41 seconds".
    return min(int(math.ceil(delay / 5) * 5), MAX_WAIT_SECONDS)


def _details(response: httpx.Response) -> list:
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return []
    if not isinstance(error, dict):
        return []
    details = error.get("details")
    return details if isinstance(details, list) else []


def _quota_id(response: httpx.Response) -> str | None:
    """The dimension a google.rpc.QuotaFailure says was hit, if it is identifier-shaped."""
    for detail in _details(response):
        if not isinstance(detail, dict):
            continue
        violations = detail.get("violations")
        if not isinstance(violations, list):
            continue
        for violation in violations:
            if not isinstance(violation, dict):
                continue
            quota_id = violation.get("quotaId")
            if isinstance(quota_id, str) and _IDENTIFIER.fullmatch(quota_id):
                return quota_id
    return None


def _retry_delay_seconds(response: httpx.Response) -> float | None:
    """The seconds in a google.rpc.RetryInfo's retryDelay, if there is a plain one.

    Undocumented by Google, so it is read best-effort: anything that isn't exactly a duration
    is ignored rather than guessed at.
    """
    for detail in _details(response):
        if not isinstance(detail, dict):
            continue
        delay = detail.get("retryDelay")
        if isinstance(delay, str) and _DURATION.fullmatch(delay):
            return float(delay[:-1])
    return None


# Plain words for the vet, in the API's error body. Deliberately say nothing about what
# happens to their recording: the backend doesn't know whether the caller archived it, queued
# it or is going to retry, so each client adds that itself.
_MESSAGES = {
    BusyKind.RATE_LIMITED: (
        "Service received too many requests. Try again in about {seconds} seconds."
    ),
    BusyKind.QUOTA_EXHAUSTED: (
        "This clinic's AI account has used up today's requests. It resets at midnight "
        "Pacific time."
    ),
    BusyKind.OVERLOADED: "The AI service is busy. Try again in about {seconds} seconds.",
}


def message(kind: BusyKind, seconds: int | None) -> str:
    """What to tell the vet, for ``kind`` and the wait ``retry_after_seconds`` gave."""
    return _MESSAGES[kind].format(seconds=seconds)
