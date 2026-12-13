"""Telling a momentarily busy provider from one that is out of requests for the day.

Both arrive as a 429, and the advice to the vet is opposite: a per-minute window frees up
within about a minute, while a daily quota does not reset until midnight Pacific, so
"try again shortly" would have them retrying every minute for the rest of the day.
"""

import httpx
import pytest

from vet_soap_notetaker_backend.llm import provider_limits
from vet_soap_notetaker_backend.llm.provider_limits import BusyKind

# Real shape of a Gemini 429: google.rpc.QuotaFailure names the dimension that was hit and
# google.rpc.RetryInfo carries a protobuf duration. The message is the dangerous part -- it
# quotes the request URL, which for a provider that takes ?key= carries the API key.
_KEYED_URL = "https://generativelanguage.googleapis.com/v1beta/models/x:generate?key=SECRET_KEY"


def _body(*, quota_id=None, retry_delay=None, status="RESOURCE_EXHAUSTED"):
    details = []
    if quota_id is not None:
        details.append(
            {
                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                "violations": [{"quotaMetric": "generate_requests", "quotaId": quota_id}],
            }
        )
    if retry_delay is not None:
        details.append(
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay}
        )
    return {
        "error": {
            "code": 429,
            "status": status,
            "message": f"Quota exceeded for {_KEYED_URL}",
            "details": details,
        }
    }


def _status_error(status, body=None):
    request = httpx.Request("POST", _KEYED_URL)
    response = httpx.Response(status, json=body if body is not None else {}, request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


# --- classify ---------------------------------------------------------------


def test_a_per_minute_quota_is_a_rate_limit():
    exc = _status_error(
        429,
        _body(quota_id="GenerateRequestsPerMinutePerProjectPerModel", retry_delay="41s"),
    )

    assert provider_limits.classify(exc) is BusyKind.RATE_LIMITED


def test_a_per_day_quota_is_exhausted_not_rate_limited():
    # The one that matters: waiting does nothing here, so it must not be told to wait.
    exc = _status_error(
        429, _body(quota_id="GenerateRequestsPerDayPerProjectPerModel", retry_delay="30s")
    )

    assert provider_limits.classify(exc) is BusyKind.QUOTA_EXHAUSTED


def test_a_long_retry_delay_means_the_daily_quota_even_with_no_quota_id():
    # Not every 429 carries a QuotaFailure; a delay measured in hours says the same thing.
    exc = _status_error(429, _body(retry_delay="7200s"))

    assert provider_limits.classify(exc) is BusyKind.QUOTA_EXHAUSTED


def test_a_bare_429_is_treated_as_a_rate_limit():
    # The safe default of the two: it tells the vet to wait a short time, which is wrong only
    # in that it is too optimistic, where the reverse would tell them to give up for the day.
    assert provider_limits.classify(_status_error(429)) is BusyKind.RATE_LIMITED


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_a_server_error_is_overloaded_rather_than_a_quota(status):
    assert provider_limits.classify(_status_error(status)) is BusyKind.OVERLOADED


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_a_deterministic_client_error_is_not_a_busy_provider(status):
    # These fail the same way however long you wait, so they keep today's 502 and wording.
    assert provider_limits.classify(_status_error(status)) is None


def test_an_unreachable_provider_is_not_a_busy_provider():
    # The distinction http_retry deliberately does not make: it retries transport errors too.
    # Telling the vet to try again in a minute when the backend cannot reach the provider at
    # all would have them retrying forever.
    exc = httpx.ConnectError("connect failed", request=httpx.Request("POST", _KEYED_URL))

    assert provider_limits.classify(exc) is None


def test_something_that_is_not_an_http_error_is_not_a_busy_provider():
    assert provider_limits.classify(ValueError("nope")) is None


# --- retry_after_seconds ----------------------------------------------------


def test_the_providers_own_retry_delay_is_used_rounded_up():
    exc = _status_error(429, _body(quota_id="...PerMinute...", retry_delay="41s"))

    assert provider_limits.retry_after_seconds(exc, BusyKind.RATE_LIMITED) == 45


def test_a_fractional_retry_delay_still_rounds_up():
    exc = _status_error(429, _body(quota_id="...PerMinute...", retry_delay="7.5s"))

    assert provider_limits.retry_after_seconds(exc, BusyKind.RATE_LIMITED) == 10


def test_an_absurd_retry_delay_is_capped():
    exc = _status_error(429, _body(quota_id="...PerMinute...", retry_delay="9999s"))

    assert provider_limits.retry_after_seconds(exc, BusyKind.RATE_LIMITED) == 120


def test_a_rate_limit_with_no_delay_given_waits_out_the_rolling_minute():
    # Per-minute quotas reset on a rolling basis, so 60s is the window's upper bound.
    assert provider_limits.retry_after_seconds(_status_error(429), BusyKind.RATE_LIMITED) == 60


def test_an_overloaded_provider_gets_the_short_wait():
    assert provider_limits.retry_after_seconds(_status_error(503), BusyKind.OVERLOADED) == 30


def test_an_exhausted_daily_quota_is_not_given_a_wait_in_seconds():
    # It resets at midnight Pacific, which is not a number of seconds worth showing anyone.
    exc = _status_error(429, _body(quota_id="...PerDay...", retry_delay="30s"))

    assert provider_limits.retry_after_seconds(exc, BusyKind.QUOTA_EXHAUSTED) is None


# --- the body is read for identifiers and numbers only ----------------------


@pytest.mark.parametrize(
    "value",
    ["not a duration", "41", "41ms", "", "   ", None, 41, {"seconds": 41}, "41s; SECRET_KEY"],
)
def test_a_retry_delay_that_is_not_a_plain_duration_is_ignored(value):
    exc = _status_error(429, _body(quota_id="...PerMinute...", retry_delay=value))

    assert provider_limits.retry_after_seconds(exc, BusyKind.RATE_LIMITED) == 60


def test_a_quota_id_that_is_not_identifier_shaped_is_ignored():
    # Only identifier-shaped values come out of a provider body, as in analytics._error_code:
    # anything with spaces or punctuation could be prose, and prose quotes the keyed URL.
    exc = _status_error(429, _body(quota_id="per day quota for " + _KEYED_URL))

    assert provider_limits.classify(exc) is BusyKind.RATE_LIMITED


def test_a_non_json_body_classifies_on_the_status_alone():
    request = httpx.Request("POST", _KEYED_URL)
    response = httpx.Response(429, text="<html>429</html>", request=request)
    exc = httpx.HTTPStatusError("boom", request=request, response=response)

    assert provider_limits.classify(exc) is BusyKind.RATE_LIMITED
    assert provider_limits.retry_after_seconds(exc, BusyKind.RATE_LIMITED) == 60
