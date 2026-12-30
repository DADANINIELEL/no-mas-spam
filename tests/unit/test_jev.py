import aiohttp
import asyncio
import logging
import pytest
from aioresponses import aioresponses

from telegram_spam_bot.config import Settings
from telegram_spam_bot.services.classification import Classification
from telegram_spam_bot.services.jev import JevClient, JevError
from telegram_spam_bot.services.prompts import (
    CATEGORY_CRITERIA,
    CATEGORY_QUESTION,
    SPAM_CRITERIA,
    SPAM_QUESTION,
)


ENDPOINT = "https://jev.example.test/v1/systemone"
API_KEY = "zen-test-secret"
MESSAGE = "mensaje privado que no debe aparecer en errores"


def make_settings(**overrides):
    values = {
        "bot_token": "telegram-test-secret",
        "opencode_api_key": API_KEY,
        "jev_endpoint": ENDPOINT,
        "jev_model": "jev-test-model",
        "db_path": ":memory:",
        "classify_first_n": 3,
        "spam_threshold": 0.90,
        "jev_timeout_seconds": 5.0,
        "log_level": "INFO",
        "jev_fallback_model": None,
        "jev_min_interval_seconds": 0.0,
    }
    values.update(overrides)
    return Settings(**values)


def valid_response(score=0.97, category="spam_estafa"):
    return {
        "model": "jev-test-model",
        "answers": {
            "is_spam": {"type": "noul", "noul": score},
            "category": {"type": "choice", "choice": category, "confidence": 0.8},
        },
        "usage": {"input_tokens": 10, "output_tokens": 1},
    }


def requests_for(mocked, endpoint):
    for (method, url), requests in mocked.requests.items():
        if method == "POST" and str(url) == endpoint:
            return requests
    raise AssertionError(f"No POST request recorded for {endpoint}")


@pytest.mark.asyncio
async def test_classify_posts_expected_request_and_returns_noul_score():
    settings = make_settings()
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(session, settings)

            score = await client.classify(MESSAGE)

            request = requests_for(mocked, ENDPOINT)[0]
            assert request.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
            assert request.kwargs["json"] == {
                "model": "jev-test-model",
                "state": MESSAGE,
                "questions": {
                    "is_spam": {
                        "type": "noul",
                        "instructions": SPAM_QUESTION,
                        "criteria": SPAM_CRITERIA,
                    },
                    "category": {
                        "type": "choice",
                        "instructions": CATEGORY_QUESTION,
                        "criteria": CATEGORY_CRITERIA,
                    },
                },
            }
            assert score == Classification(probability=0.97, category="spam_estafa")


@pytest.mark.parametrize(
    "body",
    [
        {"answers": {}},
        {"answers": {"is_spam": {"type": "noul"}}},
        {"answers": {"is_spam": {"type": "noul", "noul": True}}},
        {"answers": {"is_spam": {"type": "noul", "noul": "0.97"}}},
        {"answers": {"is_spam": {"type": "noul", "noul": float("nan")}}},
        {"answers": {"is_spam": {"type": "noul", "noul": float("inf")}}},
        {"answers": {"is_spam": {"type": "noul", "noul": -0.01}}},
        {"answers": {"is_spam": {"type": "noul", "noul": 1.01}}},
    ],
    ids=[
        "missing-answer",
        "missing-noul",
        "boolean",
        "string",
        "nan",
        "infinity",
        "below-zero",
        "above-one",
    ],
)
@pytest.mark.asyncio
async def test_classify_rejects_invalid_response_values_without_retry(body):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=body)
            client = JevClient(session, make_settings(), sleep_func=no_sleep)

            with pytest.raises(JevError):
                await client.classify(MESSAGE)

            assert len(requests_for(mocked, ENDPOINT)) == 1


@pytest.mark.asyncio
async def test_classify_rejects_non_json_response_without_retry():
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, body="not json", content_type="text/plain")
            client = JevClient(session, make_settings(), sleep_func=no_sleep)

            with pytest.raises(JevError) as error:
                await client.classify(MESSAGE)

            assert "not json" not in str(error.value)
            assert len(requests_for(mocked, ENDPOINT)) == 1


@pytest.mark.asyncio
async def test_http_401_is_sanitized_and_not_retried():
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=401, body=f"{MESSAGE} {API_KEY}")
            client = JevClient(session, make_settings(), sleep_func=no_sleep)

            with pytest.raises(JevError) as error:
                await client.classify(MESSAGE)

            assert MESSAGE not in str(error.value)
            assert API_KEY not in str(error.value)
            assert len(requests_for(mocked, ENDPOINT)) == 1


async def no_sleep(_seconds):
    raise AssertionError("sleep should not be called for non-retryable errors")


@pytest.mark.parametrize("status", [429, 500, 503])
@pytest.mark.asyncio
async def test_transient_http_status_gets_exactly_one_bounded_retry(status):
    delays = []

    async def record_sleep(seconds):
        delays.append(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=status, repeat=True)
            client = JevClient(session, make_settings(), sleep_func=record_sleep)

            with pytest.raises(JevError) as error:
                await client.classify(MESSAGE)

            assert MESSAGE not in str(error.value)
            assert API_KEY not in str(error.value)
            assert len(requests_for(mocked, ENDPOINT)) == 2
            assert delays == [0.5]


@pytest.mark.asyncio
async def test_network_error_gets_exactly_one_bounded_retry():
    delays = []

    async def record_sleep(seconds):
        delays.append(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(
                ENDPOINT,
                exception=aiohttp.ClientConnectionError(f"{MESSAGE} {API_KEY}"),
                repeat=True,
            )
            client = JevClient(session, make_settings(), sleep_func=record_sleep)

            with pytest.raises(JevError) as error:
                await client.classify(MESSAGE)

            assert MESSAGE not in str(error.value)
            assert API_KEY not in str(error.value)
            assert len(requests_for(mocked, ENDPOINT)) == 2
            assert delays == [0.5]


@pytest.mark.asyncio
async def test_response_payload_network_error_is_retried():
    delays = []

    async def record_sleep(seconds):
        delays.append(seconds)

    class Response:
        status = 200
        headers = {}

        def __init__(self, result=None, error=None):
            self.result = result
            self.error = error

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def json(self):
            if self.error:
                raise self.error
            return self.result

    class Session:
        def __init__(self):
            self.responses = [
                Response(error=aiohttp.ClientPayloadError("connection dropped")),
                Response(result=valid_response()),
            ]
            self.calls = 0

        def post(self, *_args, **_kwargs):
            self.calls += 1
            return self.responses.pop(0)

    session = Session()
    client = JevClient(session, make_settings(), sleep_func=record_sleep)

    assert await client.classify(MESSAGE) == Classification(0.97, "spam_estafa")
    assert session.calls == 2
    assert delays == [0.5]


@pytest.mark.asyncio
async def test_transient_http_response_context_exits_before_retry_sleep():
    class Response:
        headers = {}

        def __init__(self, status, result=None):
            self.status = status
            self.result = result
            self.exited = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            self.exited = True

        async def json(self):
            return self.result

    class Session:
        def __init__(self):
            self.responses = [Response(503), Response(200, valid_response())]

        def post(self, *_args, **_kwargs):
            return self.responses.pop(0)

    session = Session()
    first_response = session.responses[0]

    async def check_released_before_sleep(seconds):
        assert seconds == 0.5
        assert first_response.exited is True

    client = JevClient(
        session, make_settings(), sleep_func=check_released_before_sleep
    )

    assert await client.classify(MESSAGE) == Classification(0.97, "spam_estafa")
    assert first_response.exited is True


@pytest.mark.asyncio
async def test_custom_endpoint_and_model_are_used():
    endpoint = "https://custom.example.test/classifier"
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(endpoint, payload=valid_response())
            client = JevClient(
                session,
                make_settings(jev_endpoint=endpoint, jev_model="custom-model"),
            )

            await client.classify(MESSAGE)

            assert requests_for(mocked, endpoint)[0].kwargs["json"]["model"] == (
                "custom-model"
            )


async def no_wait(_seconds):
    return None


def _logged(caplog):
    return "\n".join(record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_classify_logs_successful_connection_without_content(caplog):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(session, make_settings())

            with caplog.at_level(logging.INFO):
                await client.classify(MESSAGE)

    joined = _logged(caplog)
    assert "Jev connected" in joined
    assert "status=200" in joined
    assert MESSAGE not in joined
    assert API_KEY not in joined


@pytest.mark.asyncio
async def test_classify_logs_retry_on_transient_status(caplog):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=503, repeat=True)
            client = JevClient(session, make_settings(), sleep_func=no_wait)

            with caplog.at_level(logging.INFO):
                with pytest.raises(JevError):
                    await client.classify(MESSAGE)

    joined = _logged(caplog)
    assert "Jev retry" in joined
    assert "status=503" in joined
    assert MESSAGE not in joined


@pytest.mark.asyncio
async def test_classify_logs_non_retryable_error_with_status(caplog):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=401, body=f"{MESSAGE} {API_KEY}")
            client = JevClient(session, make_settings(), sleep_func=no_wait)

            with caplog.at_level(logging.INFO):
                with pytest.raises(JevError):
                    await client.classify(MESSAGE)

    joined = _logged(caplog)
    assert "Jev error status=401" in joined
    assert MESSAGE not in joined
    assert API_KEY not in joined


@pytest.mark.asyncio
async def test_check_connection_reports_success(caplog):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(session, make_settings())

            with caplog.at_level(logging.INFO):
                connected = await client.check_connection()

    assert connected is True
    assert "Jev connectivity check passed" in _logged(caplog)


@pytest.mark.asyncio
async def test_check_connection_reports_failure(caplog):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=401)
            client = JevClient(session, make_settings(), sleep_func=no_wait)

            with caplog.at_level(logging.INFO):
                connected = await client.check_connection()

    assert connected is False
    assert "Jev connectivity check failed" in _logged(caplog)


@pytest.mark.asyncio
async def test_classify_normalizes_unknown_category_to_otro():
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=valid_response(category="categoria-rara"))
            client = JevClient(session, make_settings())

            result = await client.classify(MESSAGE)

    assert result == Classification(probability=0.97, category="otro")


@pytest.mark.parametrize(
    "body",
    [
        {"answers": {"is_spam": {"type": "noul", "noul": 0.5}}},
        {
            "answers": {
                "is_spam": {"type": "noul", "noul": 0.5},
                "category": {"type": "choice"},
            }
        },
        {
            "answers": {
                "is_spam": {"type": "noul", "noul": 0.5},
                "category": {"type": "choice", "choice": 7},
            }
        },
    ],
    ids=["missing-category", "missing-choice", "non-string-choice"],
)
@pytest.mark.asyncio
async def test_classify_rejects_invalid_category_without_retry(body):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=body)
            client = JevClient(session, make_settings(), sleep_func=no_sleep)

            with pytest.raises(JevError):
                await client.classify(MESSAGE)

            assert len(requests_for(mocked, ENDPOINT)) == 1


def models_used(mocked, endpoint):
    return [
        request.kwargs["json"]["model"] for request in requests_for(mocked, endpoint)
    ]


def fallback_settings(**overrides):
    return make_settings(
        jev_model="free-model",
        jev_fallback_model="paid-model",
        **overrides,
    )


@pytest.mark.asyncio
async def test_rate_limited_primary_falls_back_to_fallback_model():
    delays = []

    async def record_sleep(seconds):
        delays.append(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=429)
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(
                session, fallback_settings(), sleep_func=record_sleep
            )

            result = await client.classify(MESSAGE)

            assert result == Classification(0.97, "spam_estafa")
            assert models_used(mocked, ENDPOINT) == ["free-model", "paid-model"]
            assert delays == [0.5]


@pytest.mark.asyncio
async def test_rate_limited_fallback_model_gives_up_after_bounded_attempts():
    delays = []

    async def record_sleep(seconds):
        delays.append(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=429, repeat=True)
            client = JevClient(
                session, fallback_settings(), sleep_func=record_sleep
            )

            with pytest.raises(JevError):
                await client.classify(MESSAGE)

            assert models_used(mocked, ENDPOINT) == [
                "free-model",
                "paid-model",
                "paid-model",
            ]
            assert delays == [0.5, 1.0]


@pytest.mark.asyncio
async def test_server_error_on_primary_falls_back_to_fallback_model():
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=503)
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(session, fallback_settings(), sleep_func=no_wait)

            result = await client.classify(MESSAGE)

            assert result == Classification(0.97, "spam_estafa")
            assert models_used(mocked, ENDPOINT) == ["free-model", "paid-model"]


@pytest.mark.asyncio
async def test_network_error_on_primary_falls_back_to_fallback_model():
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(
                ENDPOINT, exception=aiohttp.ClientConnectionError("connection lost")
            )
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(session, fallback_settings(), sleep_func=no_wait)

            result = await client.classify(MESSAGE)

            assert result == Classification(0.97, "spam_estafa")
            assert models_used(mocked, ENDPOINT) == ["free-model", "paid-model"]


@pytest.mark.asyncio
async def test_invalid_response_does_not_fall_back_to_fallback_model():
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload={"answers": {}})
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(session, fallback_settings(), sleep_func=no_sleep)

            with pytest.raises(JevError):
                await client.classify(MESSAGE)

            assert len(requests_for(mocked, ENDPOINT)) == 1


@pytest.mark.asyncio
async def test_unauthorized_primary_does_not_fall_back_to_fallback_model():
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=401, body=f"{MESSAGE} {API_KEY}")
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(session, fallback_settings(), sleep_func=no_sleep)

            with pytest.raises(JevError):
                await client.classify(MESSAGE)

            assert len(requests_for(mocked, ENDPOINT)) == 1


@pytest.mark.asyncio
async def test_fallback_model_equal_to_primary_is_never_used():
    delays = []

    async def record_sleep(seconds):
        delays.append(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=429, repeat=True)
            client = JevClient(
                session,
                make_settings(jev_model="same-model", jev_fallback_model="same-model"),
                sleep_func=record_sleep,
            )

            with pytest.raises(JevError):
                await client.classify(MESSAGE)

            assert models_used(mocked, ENDPOINT) == ["same-model", "same-model"]
            assert delays == [0.5]


@pytest.mark.asyncio
async def test_retry_after_header_replaces_the_backoff_delay():
    delays = []

    async def record_sleep(seconds):
        delays.append(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=429, headers={"Retry-After": "7"})
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(
                session, fallback_settings(), sleep_func=record_sleep
            )

            result = await client.classify(MESSAGE)

            assert result == Classification(0.97, "spam_estafa")
            assert delays == [7.0]


@pytest.mark.asyncio
async def test_retry_after_header_is_capped():
    delays = []

    async def record_sleep(seconds):
        delays.append(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=429, headers={"Retry-After": "999"})
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(
                session, fallback_settings(), sleep_func=record_sleep
            )

            await client.classify(MESSAGE)

            assert delays == [30.0]


@pytest.mark.asyncio
async def test_malformed_retry_after_header_keeps_the_backoff_delay():
    delays = []

    async def record_sleep(seconds):
        delays.append(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=429, headers={"Retry-After": "later"})
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(
                session, fallback_settings(), sleep_func=record_sleep
            )

            await client.classify(MESSAGE)

            assert delays == [0.5]


@pytest.mark.asyncio
async def test_fallback_model_is_logged_without_leaking_content(caplog):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=429)
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(session, fallback_settings(), sleep_func=no_wait)

            with caplog.at_level(logging.INFO):
                await client.classify(MESSAGE)

    joined = _logged(caplog)
    assert "Jev fallback" in joined
    assert "paid-model" in joined
    assert "free-model" in joined
    assert MESSAGE not in joined
    assert API_KEY not in joined


class FakeClock:
    """Monotonic clock that only moves forward when the fake sleep runs."""

    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.mark.asyncio
async def test_pacing_spaces_consecutive_requests():
    clock = FakeClock()
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)
        clock.advance(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=valid_response(), repeat=True)
            client = JevClient(
                session,
                make_settings(jev_min_interval_seconds=5.0),
                sleep_func=fake_sleep,
                clock=clock,
            )

            await client.classify(MESSAGE)
            await client.classify(MESSAGE)

    assert delays == [5.0]


@pytest.mark.asyncio
async def test_pacing_disabled_adds_no_delay():
    clock = FakeClock()
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)
        clock.advance(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=valid_response(), repeat=True)
            client = JevClient(
                session,
                make_settings(jev_min_interval_seconds=0.0),
                sleep_func=fake_sleep,
                clock=clock,
            )

            await client.classify(MESSAGE)
            await client.classify(MESSAGE)

    assert delays == []


@pytest.mark.asyncio
async def test_concurrent_classifications_wait_for_the_pacing_interval():
    clock = FakeClock()
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)
        clock.advance(seconds)

    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=valid_response(), repeat=True)
            client = JevClient(
                session,
                make_settings(jev_min_interval_seconds=5.0),
                sleep_func=fake_sleep,
                clock=clock,
            )

            await asyncio.gather(
                client.classify(MESSAGE), client.classify(MESSAGE)
            )

    assert delays == [5.0]


@pytest.mark.parametrize("status", [400, 403, 404])
@pytest.mark.asyncio
async def test_rejected_primary_falls_back_to_fallback_model(status):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=status)
            mocked.post(ENDPOINT, payload=valid_response())
            client = JevClient(session, fallback_settings(), sleep_func=no_wait)

            result = await client.classify(MESSAGE)

            assert result == Classification(0.97, "spam_estafa")
            assert models_used(mocked, ENDPOINT) == ["free-model", "paid-model"]


@pytest.mark.parametrize("status", [400, 403, 404])
@pytest.mark.asyncio
async def test_rejected_fallback_model_is_not_retried(status):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=status, repeat=True)
            client = JevClient(session, fallback_settings(), sleep_func=no_wait)

            with pytest.raises(JevError):
                await client.classify(MESSAGE)

            assert models_used(mocked, ENDPOINT) == ["free-model", "paid-model"]


@pytest.mark.parametrize("status", [400, 403, 404])
@pytest.mark.asyncio
async def test_rejected_model_without_fallback_is_not_retried(status):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, status=status, repeat=True)
            client = JevClient(session, make_settings(), sleep_func=no_sleep)

            with pytest.raises(JevError):
                await client.classify(MESSAGE)

            assert len(requests_for(mocked, ENDPOINT)) == 1


@pytest.mark.asyncio
async def test_check_connection_probes_both_models(caplog):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            mocked.post(ENDPOINT, payload=valid_response(), repeat=True)
            client = JevClient(session, fallback_settings(), sleep_func=no_sleep)

            with caplog.at_level(logging.INFO):
                connected = await client.check_connection()

            assert connected is True
            assert models_used(mocked, ENDPOINT) == ["free-model", "paid-model"]

    joined = _logged(caplog)
    assert "Jev connectivity check passed model=free-model" in joined
    assert "Jev connectivity check passed model=paid-model" in joined


@pytest.mark.parametrize(
    ("statuses", "broken", "healthy"),
    [
        ((404, 200), "free-model", "paid-model"),
        ((200, 404), "paid-model", "free-model"),
    ],
)
@pytest.mark.asyncio
async def test_check_connection_reports_each_model_on_its_own(
    caplog, statuses, broken, healthy
):
    async with aiohttp.ClientSession() as session:
        with aioresponses() as mocked:
            for status in statuses:
                mocked.post(ENDPOINT, status=status, payload=valid_response())
            client = JevClient(session, fallback_settings(), sleep_func=no_sleep)

            with caplog.at_level(logging.INFO):
                connected = await client.check_connection()

            assert connected is False
            assert models_used(mocked, ENDPOINT) == ["free-model", "paid-model"]

    joined = _logged(caplog)
    assert f"Jev connectivity check failed model={broken}" in joined
    assert f"Jev connectivity check passed model={healthy}" in joined
