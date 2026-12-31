from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from telegram_spam_bot.repositories import GroupRepository, UserRepository
from telegram_spam_bot.services.classification import Classification
from telegram_spam_bot.services.message_processor import MessageProcessor
from telegram_spam_bot.services.moderation import UserDisplay


class FakeClassifier:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def classify(self, text):
        self.calls.append(text)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, Classification):
            return result
        return Classification(probability=result, category="no_spam")


class FakeModeration:
    def __init__(self, users=None, spam_category=None):
        self.calls = []
        self.users = users
        self.spam_category = spam_category

    async def ban_everywhere(
        self, user_id, spam_probability, *, category=None, display=None
    ):
        self.calls.append((user_id, spam_probability, category, display))
        if self.users is not None:
            await self.users.mark_spam_detected(user_id, spam_probability)

    async def spam_category_for(self, user_id):
        return self.spam_category

    async def ban_in_group(self, user_id, chat_id, **kwargs):
        pass


def settings(*, first_n=3, threshold=0.90, estafa=0.50, publicidad=0.70):
    catalog = {"spam_estafa": estafa, "spam_publicidad": publicidad}
    return SimpleNamespace(
        classify_first_n=first_n,
        spam_threshold=threshold,
        threshold_for=lambda category: catalog.get(category, threshold),
    )


@pytest.mark.asyncio
async def test_first_n_successful_classifications_share_counter_across_groups(database):
    classifier = FakeClassifier([0.1, 0.2, 0.3])
    users = UserRepository(database)
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        classifier,
        FakeModeration(),
        settings(first_n=3),
    )

    results = [
        await processor.process(chat_id, "group", None, 42, f"message {i}")
        for i, chat_id in enumerate((-1001, -1002, -1001, -1002))
    ]

    assert [result.status for result in results] == [
        "not_spam",
        "not_spam",
        "not_spam",
        "ignored_limit",
    ]
    assert [result.classified for result in results] == [True, True, True, False]
    assert classifier.calls == ["message 0", "message 1", "message 2"]
    counters = await users.get(42)
    assert counters.eligible_message_count == 4
    assert counters.successful_analysis_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("probability", "expected_status", "moderated"),
    [(0.90, "not_spam", False), (0.901, "spam_detected", True)],
)
async def test_spam_cutoff_is_strictly_greater_than_threshold(
    database, probability, expected_status, moderated
):
    moderation = FakeModeration()
    processor = MessageProcessor(
        UserRepository(database),
        GroupRepository(database),
        FakeClassifier([probability]),
        moderation,
        settings(first_n=1),
    )

    result = await processor.process(-1001, "supergroup", "Group", 42, "hello")

    assert result.status == expected_status
    assert result.probability == probability
    assert bool(moderation.calls) is moderated


@pytest.mark.asyncio
async def test_jev_failure_does_not_consume_successful_analysis_slot_or_leak_text(
    database, caplog
):
    secret_message = "private-body-7f3c"
    classifier = FakeClassifier(
        [RuntimeError(f"failure while processing {secret_message}"), 0.2]
    )
    users = UserRepository(database)
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        classifier,
        FakeModeration(),
        settings(first_n=1),
    )

    first = await processor.process(-1001, "group", None, 42, secret_message)
    second = await processor.process(-1002, "group", None, 42, "retry text")

    assert first.status == "jevs_error"
    assert first.classified is False
    assert second.status == "not_spam"
    assert second.classified is True
    assert classifier.calls == [secret_message, "retry text"]
    assert (await users.get(42)).successful_analysis_count == 1
    assert secret_message not in caplog.text
    assert "RuntimeError" in caplog.text

    rows = await (await database.execute("SELECT * FROM users")).fetchall()
    assert secret_message not in repr([tuple(row) for row in rows])


@pytest.mark.asyncio
async def test_concurrent_messages_for_same_user_respect_analysis_limit(database):
    class YieldingClassifier:
        def __init__(self):
            self.calls = []

        async def classify(self, text):
            self.calls.append(text)
            await asyncio.sleep(0)
            return Classification(0.2, "no_spam")

    classifier = YieldingClassifier()
    users = UserRepository(database)
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        classifier,
        FakeModeration(),
        settings(first_n=3),
    )

    results = await asyncio.gather(
        *(
            processor.process(chat_id, "group", None, 42, f"concurrent {i}")
            for i, chat_id in enumerate((-1001, -1002, -1003, -1004, -1005))
        )
    )

    assert len(classifier.calls) == 3
    assert sum(result.status == "ignored_limit" for result in results) == 2
    counters = await users.get(42)
    assert counters.eligible_message_count == 5
    assert counters.successful_analysis_count == 3


@pytest.mark.asyncio
async def test_concurrent_spam_detection_triggers_moderation_only_once(database):
    class YieldingClassifier:
        def __init__(self):
            self.calls = 0

        async def classify(self, text):
            self.calls += 1
            await asyncio.sleep(0)
            return Classification(0.99, "spam_estafa")

    classifier = YieldingClassifier()
    users = UserRepository(database)
    moderation = FakeModeration(users)
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        classifier,
        moderation,
        settings(first_n=3),
    )

    results = await asyncio.gather(
        *(
            processor.process(chat_id, "group", None, 42, f"spam {i}")
            for i, chat_id in enumerate((-1001, -1002, -1003, -1004))
        )
    )

    assert classifier.calls == 1
    assert moderation.calls == [(42, 0.99, "spam_estafa", None)]
    assert sum(result.status == "spam_detected" for result in results) == 4


@pytest.mark.asyncio
async def test_distinct_users_classify_concurrently(database):
    both_started = asyncio.Event()

    class ConcurrentClassifier:
        def __init__(self):
            self.started = []

        async def classify(self, text):
            self.started.append(text)
            if len(self.started) == 2:
                both_started.set()
            await both_started.wait()
            return Classification(0.1, "no_spam")

    classifier = ConcurrentClassifier()
    processor = MessageProcessor(
        UserRepository(database),
        GroupRepository(database),
        classifier,
        FakeModeration(),
        settings(first_n=1),
    )

    results = await asyncio.wait_for(
        asyncio.gather(
            processor.process(-1001, "group", None, 41, "one"),
            processor.process(-1002, "group", None, 42, "two"),
        ),
        timeout=1,
    )

    assert [result.status for result in results] == ["not_spam", "not_spam"]
    assert classifier.started == ["one", "two"]


@pytest.mark.asyncio
async def test_empty_text_and_invalid_chat_type_are_not_counted(database):
    users = UserRepository(database)
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        FakeClassifier([0.1]),
        FakeModeration(),
        settings(),
    )

    with pytest.raises(ValueError):
        await processor.process(-1001, "private", None, 42, "hello")
    with pytest.raises(ValueError):
        await processor.process(-1001, "group", None, 42, " \n ")

    assert await users.get(42) is None


@pytest.mark.asyncio
async def test_already_flagged_user_is_not_classified_by_this_invocation(database):
    users = UserRepository(database)
    await users.mark_spam_detected(99, 0.97)
    classifier = FakeClassifier([])
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        classifier,
        FakeModeration(),
        settings(),
    )

    result = await processor.process(-1001, "group", None, 99, "later message")

    assert result.status == "spam_detected"
    assert result.probability == 0.97
    assert result.classified is False
    assert classifier.calls == []


@pytest.mark.asyncio
async def test_already_flagged_user_keeps_the_stored_spam_category(database):
    users = UserRepository(database)
    await users.mark_spam_detected(99, 0.97)
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        FakeClassifier([]),
        FakeModeration(spam_category="spam_estafa"),
        settings(),
    )

    result = await processor.process(-1001, "group", None, 99, "later message")

    assert result.status == "spam_detected"
    assert result.category == "spam_estafa"


@pytest.mark.asyncio
async def test_process_logs_analysis_with_ids_and_without_text(database, caplog):
    users = UserRepository(database)
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        FakeClassifier([0.1]),
        FakeModeration(),
        settings(),
    )
    secret = "private-message-body-not-logged"

    with caplog.at_level(logging.INFO):
        await processor.process(-1001, "group", "Example", 42, secret)

    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert "message analyzed" in joined
    assert "user_id=42" in joined
    assert "chat_id=-1001" in joined
    assert "status=not_spam" in joined
    assert "category=no_spam" in joined
    assert secret not in joined


@pytest.mark.asyncio
async def test_academy_ad_above_threshold_is_exempt_and_counted(database):
    moderation = FakeModeration()
    users = UserRepository(database)
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        FakeClassifier([Classification(0.97, "anuncio_academia")]),
        moderation,
        settings(first_n=1),
    )

    result = await processor.process(-1001, "group", None, 42, "curso de python")

    assert result.status == "exempt_ad"
    assert result.category == "anuncio_academia"
    assert result.classified is True
    assert moderation.calls == []
    assert (await users.get(42)).successful_analysis_count == 1


@pytest.mark.asyncio
async def test_spam_category_above_threshold_is_moderated(database):
    moderation = FakeModeration()
    processor = MessageProcessor(
        UserRepository(database),
        GroupRepository(database),
        FakeClassifier([Classification(0.97, "spam_estafa")]),
        moderation,
        settings(first_n=1),
    )

    result = await processor.process(-1001, "group", None, 42, "gana cripto")

    assert result.status == "spam_detected"
    assert result.category == "spam_estafa"
    assert moderation.calls == [(42, 0.97, "spam_estafa", None)]


@pytest.mark.asyncio
async def test_spam_detection_forwards_category_and_display_to_moderation(database):
    display = UserDisplay(username="ana", first_name="Ana", last_name=None)
    moderation = FakeModeration()
    processor = MessageProcessor(
        UserRepository(database),
        GroupRepository(database),
        FakeClassifier([Classification(0.97, "spam_publicidad")]),
        moderation,
        settings(first_n=1),
    )

    result = await processor.process(
        -1001, "group", None, 42, "oferta", display=display
    )

    assert result.status == "spam_detected"
    assert moderation.calls == [(42, 0.97, "spam_publicidad", display)]


@pytest.mark.asyncio
async def test_academy_category_below_threshold_is_not_spam(database):
    processor = MessageProcessor(
        UserRepository(database),
        GroupRepository(database),
        FakeClassifier([Classification(0.10, "anuncio_academia")]),
        FakeModeration(),
        settings(first_n=1),
    )

    result = await processor.process(-1001, "group", None, 42, "curso de python")

    assert result.status == "not_spam"
    assert result.category == "anuncio_academia"


@pytest.mark.asyncio
async def test_estafa_below_default_threshold_is_moderated(database):
    moderation = FakeModeration()
    processor = MessageProcessor(
        UserRepository(database),
        GroupRepository(database),
        FakeClassifier([Classification(0.68, "spam_estafa")]),
        moderation,
        settings(first_n=1, threshold=0.90, estafa=0.50),
    )

    result = await processor.process(-1001, "group", None, 42, "invertí 3000")

    assert result.status == "spam_detected"
    assert result.category == "spam_estafa"
    assert moderation.calls == [(42, 0.68, "spam_estafa", None)]


@pytest.mark.asyncio
async def test_publicidad_below_its_own_threshold_is_not_spam(database):
    processor = MessageProcessor(
        UserRepository(database),
        GroupRepository(database),
        FakeClassifier([Classification(0.68, "spam_publicidad")]),
        FakeModeration(),
        settings(first_n=1, threshold=0.90, publicidad=0.70),
    )

    result = await processor.process(-1001, "group", None, 42, "oferta")

    assert result.status == "not_spam"


@pytest.mark.asyncio
async def test_estafa_at_exact_threshold_is_not_spam(database):
    processor = MessageProcessor(
        UserRepository(database),
        GroupRepository(database),
        FakeClassifier([Classification(0.50, "spam_estafa")]),
        FakeModeration(),
        settings(first_n=1, threshold=0.90, estafa=0.50),
    )

    result = await processor.process(-1001, "group", None, 42, "dudoso")

    assert result.status == "not_spam"


@pytest.mark.asyncio
async def test_academy_exemption_uses_the_default_threshold(database):
    processor = MessageProcessor(
        UserRepository(database),
        GroupRepository(database),
        FakeClassifier([Classification(0.95, "anuncio_academia")]),
        FakeModeration(),
        settings(first_n=1, threshold=0.90),
    )

    result = await processor.process(-1001, "group", None, 42, "curso")

    assert result.status == "exempt_ad"


@pytest.mark.asyncio
async def test_blacklisted_message_after_limit_is_moderated_only_when_ai_confirms(
    database,
):
    moderation = FakeModeration()
    users = UserRepository(database)
    classifier = FakeClassifier(
        [
            0.1,
            0.2,
            Classification(0.95, "spam_publicidad"),
        ]
    )
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        classifier,
        moderation,
        settings(first_n=2),
    )

    first = await processor.process(-1001, "group", None, 42, "hola a todos")
    second = await processor.process(-1001, "group", None, 42, "buenas tardes")
    clean_after_limit = await processor.process(
        -1001, "group", None, 42, "alguien tiene los apuntes de ayer"
    )
    blacklisted_after_limit = await processor.process(
        -1001, "group", None, 42, "nos mudamos a https://t.me/+abc123"
    )

    assert [first.status, second.status] == ["not_spam", "not_spam"]
    assert clean_after_limit.status == "ignored_limit"
    assert clean_after_limit.classified is False
    assert blacklisted_after_limit.status == "spam_detected"
    assert blacklisted_after_limit.classified is True
    assert blacklisted_after_limit.category == "spam_publicidad"
    assert classifier.calls == [
        "hola a todos",
        "buenas tardes",
        "nos mudamos a https://t.me/+abc123",
    ]
    assert moderation.calls == [(42, 0.95, "spam_publicidad", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("classification", "text", "expected_status"),
    [
        (Classification(0.40, "no_spam"), "alguien sabe que es cripto", "not_spam"),
        (
            Classification(0.95, "anuncio_academia"),
            "nos mudamos al aula del curso",
            "exempt_ad",
        ),
    ],
)
async def test_blacklisted_message_after_limit_is_not_moderated_without_ai_confirmation(
    database, classification, text, expected_status
):
    moderation = FakeModeration()
    users = UserRepository(database)
    classifier = FakeClassifier([0.1, classification])
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        classifier,
        moderation,
        settings(first_n=1),
    )

    await processor.process(-1001, "group", None, 42, "primer mensaje")
    result = await processor.process(-1001, "group", None, 42, text)

    assert result.status == expected_status
    assert result.classified is True
    assert classifier.calls == ["primer mensaje", text]
    assert moderation.calls == []
    assert (await users.get(42)).spam_detected_at is None


@pytest.mark.asyncio
async def test_blacklisted_message_after_limit_fails_open_on_jev_error(
    database, caplog
):
    moderation = FakeModeration()
    users = UserRepository(database)
    secret_text = "cripto secreto-body-99"
    classifier = FakeClassifier([0.1, RuntimeError("boom")])
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        classifier,
        moderation,
        settings(first_n=1),
    )

    await processor.process(-1001, "group", None, 42, "hola")
    result = await processor.process(-1001, "group", None, 42, secret_text)

    assert result.status == "jevs_error"
    assert result.classified is False
    assert moderation.calls == []
    assert (await users.get(42)).spam_detected_at is None
    assert secret_text not in caplog.text


@pytest.mark.asyncio
async def test_already_flagged_user_with_blacklisted_message_skips_ai(database):
    users = UserRepository(database)
    await users.mark_spam_detected(99, 0.97)
    classifier = FakeClassifier([])
    processor = MessageProcessor(
        users,
        GroupRepository(database),
        classifier,
        FakeModeration(),
        settings(first_n=1),
    )

    result = await processor.process(
        -1001, "group", None, 99, "nos mudamos a t.me/+xyz"
    )

    assert result.status == "spam_detected"
    assert result.classified is False
    assert classifier.calls == []
