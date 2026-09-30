# Per-Category Thresholds Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Lower the ban threshold for spam categories (`spam_estafa` 0.50, `spam_publicidad` 0.70) and sharpen the `is_spam` noul with true/false criteria focused on scams.

**Architecture:** `Settings` resolves the effective threshold per category via `threshold_for(category)`; `is_actionable_spam` is unchanged and still receives a resolved threshold (strict `>`, `anuncio_academia` exempt). The `is_spam` question gains a `criteria` object; the instructions text is unchanged.

**Tech Stack:** Python 3.11+, aiogram 3, aiohttp, SQLite (aiosqlite), pytest + pytest-asyncio + aioresponses.

**Spec:** `docs/superpowers/specs/2026-09-30-per-category-thresholds-design.md`

## Global Constraints

- Run tests with `uv run --extra test pytest -q` from the repo root; the baseline before this work is 147 passing.
- No new dependencies. No SQLite schema change or migration. Nothing new is persisted.
- Never log or persist message bodies, captions, or model response text.
- Categories are exactly: `no_spam`, `anuncio_academia`, `spam_estafa`, `spam_publicidad`, `otro`. Only `anuncio_academia` is exempt from bans.
- Comparison stays strict `>`: ban only when `probability > effective_threshold`.
- Defaults: `spam_estafa` 0.50, `spam_publicidad` 0.70, everything else `SPAM_THRESHOLD` (0.90).

## Review Focus

- A `spam_estafa` message with `is_spam = 0.68` and the estafa threshold 0.50 must ban (this is the reported false negative).
- A `spam_publicidad` message with `is_spam = 0.68` and the publicidad threshold 0.70 must NOT ban (0.68 is not `>` 0.70).
- A `spam_estafa` message with `is_spam` exactly `0.50` must NOT ban (strict `>`).
- Settings constructed without the new fields still default to 0.50 / 0.70 (direct-construction tests and deployments must not break).
- An unknown category resolves to the default threshold, and `anuncio_academia` keeps the default threshold for its `exempt_ad` comparison.
- The private reply's `Umbral` line shows the effective (per-category) threshold, not the global default.

## File Structure

- Modify `src/telegram_spam_bot/config.py` — two new threshold fields with defaults, parsing + range validation, `threshold_for(category)`.
- Modify `src/telegram_spam_bot/services/prompts.py` — new `SPAM_CRITERIA`.
- Modify `src/telegram_spam_bot/services/jev.py` — include `criteria` in the `is_spam` question.
- Modify `src/telegram_spam_bot/services/message_processor.py` — resolve the effective threshold before the decision.
- Modify `src/telegram_spam_bot/services/inspector.py` — resolve the effective threshold; report it.
- Modify `.env.example` and `README.md` — document the new variables and behavior.
- Tests: `tests/unit/test_config.py`, `tests/unit/test_jev.py`, `tests/unit/test_message_processor.py`, `tests/unit/test_inspector.py`, `tests/unit/test_handlers.py`.

---

### Task 1: Per-category thresholds in Settings

**Files:**
- Modify: `src/telegram_spam_bot/config.py`
- Test: `tests/unit/test_config.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `Settings.spam_threshold_estafa: float` (default `0.50`), `Settings.spam_threshold_publicidad: float` (default `0.70`).
  - `Settings.threshold_for(category: str) -> float`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/unit/test_config.py`:

```python
def test_per_category_threshold_defaults(monkeypatch):
    _set_required_settings(monkeypatch)

    settings = Settings.from_env()

    assert settings.spam_threshold_estafa == 0.50
    assert settings.spam_threshold_publicidad == 0.70


def test_per_category_thresholds_parse_from_env(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("SPAM_THRESHOLD_ESTAFA", "0.4")
    monkeypatch.setenv("SPAM_THRESHOLD_PUBLICIDAD", "0.6")

    settings = Settings.from_env()

    assert settings.spam_threshold_estafa == 0.4
    assert settings.spam_threshold_publicidad == 0.6


@pytest.mark.parametrize(
    "name", ["SPAM_THRESHOLD_ESTAFA", "SPAM_THRESHOLD_PUBLICIDAD"]
)
def test_rejects_out_of_range_category_threshold_without_exposing_value(
    monkeypatch, name
):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv(name, "1.5")

    with pytest.raises(ValueError, match=name) as error:
        Settings.from_env()

    assert "1.5" not in str(error.value)


def test_threshold_for_maps_categories(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("SPAM_THRESHOLD", "0.9")
    monkeypatch.setenv("SPAM_THRESHOLD_ESTAFA", "0.5")
    monkeypatch.setenv("SPAM_THRESHOLD_PUBLICIDAD", "0.7")

    settings = Settings.from_env()

    assert settings.threshold_for("spam_estafa") == 0.5
    assert settings.threshold_for("spam_publicidad") == 0.7
    assert settings.threshold_for("no_spam") == 0.9
    assert settings.threshold_for("otro") == 0.9
    assert settings.threshold_for("anuncio_academia") == 0.9
    assert settings.threshold_for("desconocida") == 0.9
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --extra test pytest tests/unit/test_config.py -q`
Expected: FAIL — `Settings` has no `spam_threshold_estafa` / `threshold_for`.

- [ ] **Step 3: Implement**

In `src/telegram_spam_bot/config.py`, add the two fields to the dataclass. They must carry defaults and sit after the last non-default field (`log_level`), before `daniel_user_id`:

```python
    classify_first_n: int
    spam_threshold: float
    jev_timeout_seconds: float
    log_level: str
    spam_threshold_estafa: float = 0.50
    spam_threshold_publicidad: float = 0.70
    daniel_user_id: int | None = None

    def threshold_for(self, category: str) -> float:
        """Return the ban threshold that applies to a category."""
        if category == "spam_estafa":
            return self.spam_threshold_estafa
        if category == "spam_publicidad":
            return self.spam_threshold_publicidad
        return self.spam_threshold
```

In `Settings.from_env`, after the existing `spam_threshold` validation, add:

```python
        spam_threshold_estafa = _float("SPAM_THRESHOLD_ESTAFA", 0.50)
        if not 0 <= spam_threshold_estafa <= 1:
            raise ValueError("SPAM_THRESHOLD_ESTAFA must be between 0 and 1")

        spam_threshold_publicidad = _float("SPAM_THRESHOLD_PUBLICIDAD", 0.70)
        if not 0 <= spam_threshold_publicidad <= 1:
            raise ValueError("SPAM_THRESHOLD_PUBLICIDAD must be between 0 and 1")
```

And add the two keyword arguments to the returned `cls(...)` call (next to `spam_threshold=spam_threshold`):

```python
            spam_threshold_estafa=spam_threshold_estafa,
            spam_threshold_publicidad=spam_threshold_publicidad,
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra test pytest tests/unit/test_config.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/telegram_spam_bot/config.py tests/unit/test_config.py
git commit -m "feat: add per-category spam thresholds to settings"
```

---

### Task 2: Sharpen the is_spam noul with criteria

**Files:**
- Modify: `src/telegram_spam_bot/services/prompts.py`
- Modify: `src/telegram_spam_bot/services/jev.py`
- Test: `tests/unit/test_jev.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `SPAM_CRITERIA: dict[str, str]` in `prompts.py`; the `is_spam` question carries a `criteria` key.

- [ ] **Step 1: Write the failing test**

In `tests/unit/test_jev.py`, add `SPAM_CRITERIA` to the prompts import:

```python
from telegram_spam_bot.services.prompts import (
    CATEGORY_CRITERIA,
    CATEGORY_QUESTION,
    SPAM_CRITERIA,
    SPAM_QUESTION,
)
```

In `test_classify_posts_expected_request_and_returns_noul_score`, change the expected `is_spam` question to include the criteria:

```python
                    "is_spam": {
                        "type": "noul",
                        "instructions": SPAM_QUESTION,
                        "criteria": SPAM_CRITERIA,
                    },
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --extra test pytest tests/unit/test_jev.py::test_classify_posts_expected_request_and_returns_noul_score -q`
Expected: FAIL — the request has no `criteria` on `is_spam`.

- [ ] **Step 3: Implement**

In `src/telegram_spam_bot/services/prompts.py`, add after `SPAM_QUESTION`:

```python
SPAM_CRITERIA = {
    "true": (
        "Promete o sugiere ganancias fáciles o garantizadas, o muestra un "
        "testimonio de éxito con cifras concretas (p. ej. «invertí 3000 y "
        "retiré 29000»); refiere a un usuario o canal de trading o inversión; "
        "presiona para invertir; o es publicidad no solicitada, reclutamiento "
        "masivo o un enlace/contacto engañoso."
    ),
    "false": (
        "Conversación normal, preguntas o peticiones de ayuda; mención de un "
        "enlace sin promesa de dinero ni captación; o un anuncio legítimo e "
        "identificable de una academia o curso."
    ),
}
```

In `src/telegram_spam_bot/services/jev.py`, update the prompts import to include `SPAM_CRITERIA` and change the `is_spam` question in the payload:

```python
from telegram_spam_bot.services.prompts import (
    CATEGORY_CRITERIA,
    CATEGORY_QUESTION,
    SPAM_CRITERIA,
    SPAM_QUESTION,
)
```

```python
                "is_spam": {
                    "type": "noul",
                    "instructions": SPAM_QUESTION,
                    "criteria": SPAM_CRITERIA,
                },
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --extra test pytest tests/unit/test_jev.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/telegram_spam_bot/services/prompts.py src/telegram_spam_bot/services/jev.py tests/unit/test_jev.py
git commit -m "feat: add scam criteria to the Jev is_spam question"
```

---

### Task 3: Apply the effective per-category threshold

**Files:**
- Modify: `src/telegram_spam_bot/services/message_processor.py`
- Modify: `src/telegram_spam_bot/services/inspector.py`
- Test: `tests/unit/test_message_processor.py`, `tests/unit/test_inspector.py`, `tests/unit/test_handlers.py`

**Interfaces:**
- Consumes: `Settings.threshold_for` (Task 1).
- Produces: `MessageProcessor` and `MessageInspector` use the category's effective threshold; `InspectionResult.threshold` is that effective value.

- [ ] **Step 1: Write the failing tests**

In `tests/unit/test_message_processor.py`, replace the `settings` helper:

```python
def settings(*, first_n=3, threshold=0.90, estafa=0.50, publicidad=0.70):
    catalog = {"spam_estafa": estafa, "spam_publicidad": publicidad}
    return SimpleNamespace(
        classify_first_n=first_n,
        spam_threshold=threshold,
        threshold_for=lambda category: catalog.get(category, threshold),
    )
```

Append these tests:

```python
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
    assert moderation.calls == [(42, 0.68)]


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
```

In `tests/unit/test_inspector.py`, replace the `settings` helper:

```python
def settings(*, threshold=0.90, estafa=0.50, publicidad=0.70):
    catalog = {"spam_estafa": estafa, "spam_publicidad": publicidad}
    return SimpleNamespace(
        spam_threshold=threshold,
        threshold_for=lambda category: catalog.get(category, threshold),
    )
```

Then fix the existing boundary test, which pinned `spam_publicidad` at the old global 0.90 but `spam_publicidad` now has its own default 0.70. Make the publicidad boundary explicit:

```python
@pytest.mark.asyncio
async def test_inspect_does_not_flag_probability_equal_to_threshold():
    inspector = MessageInspector(
        FakeClassifier(Classification(0.90, "spam_publicidad")),
        settings(threshold=0.90, publicidad=0.90),
    )

    result = await inspector.inspect("borderline")

    assert result.is_spam is False
```

(The integration test `tests/integration/test_application_flow.py` is unaffected: its `FakeJev` tags every result `no_spam`, whose effective threshold stays 0.90.)

Append these tests:

```python
@pytest.mark.asyncio
async def test_inspect_uses_category_effective_threshold():
    inspector = MessageInspector(
        FakeClassifier(Classification(0.68, "spam_estafa")),
        settings(threshold=0.90, estafa=0.50),
    )

    result = await inspector.inspect("invertí 3000")

    assert result.threshold == 0.50
    assert result.is_spam is True


@pytest.mark.asyncio
async def test_inspect_publicidad_uses_its_own_threshold():
    inspector = MessageInspector(
        FakeClassifier(Classification(0.68, "spam_publicidad")),
        settings(threshold=0.90, publicidad=0.70),
    )

    result = await inspector.inspect("oferta")

    assert result.threshold == 0.70
    assert result.is_spam is False
```

In `tests/unit/test_handlers.py`, append:

```python
@pytest.mark.asyncio
async def test_private_reply_shows_effective_category_threshold():
    inspector = SimpleNamespace(
        inspect=AsyncMock(
            return_value=InspectionResult(
                probability=0.68,
                category="spam_estafa",
                is_spam=True,
                threshold=0.50,
            )
        )
    )
    callback = _register_private(inspector, allowed_user_id=42)
    message = _private_message(text="invertí 3000")

    await callback(message)

    message.answer.assert_awaited_once_with(
        "Spam: sí\nCategoría: spam_estafa\nProbabilidad: 0.6800\nUmbral: 0.50"
    )
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --extra test pytest tests/unit/test_message_processor.py tests/unit/test_inspector.py tests/unit/test_handlers.py -q`
Expected: FAIL — `SimpleNamespace` settings lack `threshold_for`, and the decision still uses `spam_threshold`.

- [ ] **Step 3: Implement the processor**

In `src/telegram_spam_bot/services/message_processor.py`, in `_process_locked`, replace the decision block:

```python
        if is_actionable_spam(classification, self._settings.spam_threshold):
            await self._moderation.ban_everywhere(user_id, probability)
            return ProcessResult(
                "spam_detected", probability, True, classification.category
            )
        await self._users.record_analysis(user_id, probability)
        if probability > self._settings.spam_threshold:
            return ProcessResult(
                "exempt_ad", probability, True, classification.category
            )
        return ProcessResult("not_spam", probability, True, classification.category)
```

with:

```python
        threshold = self._settings.threshold_for(classification.category)

        if is_actionable_spam(classification, threshold):
            await self._moderation.ban_everywhere(user_id, probability)
            return ProcessResult(
                "spam_detected", probability, True, classification.category
            )
        await self._users.record_analysis(user_id, probability)
        if probability > threshold:
            return ProcessResult(
                "exempt_ad", probability, True, classification.category
            )
        return ProcessResult("not_spam", probability, True, classification.category)
```

- [ ] **Step 4: Implement the inspector**

In `src/telegram_spam_bot/services/inspector.py`, replace the body of `inspect` with:

```python
        classification = await self._classifier.classify(text)
        threshold = self._settings.threshold_for(classification.category)
        return InspectionResult(
            probability=classification.probability,
            category=classification.category,
            is_spam=is_actionable_spam(classification, threshold),
            threshold=threshold,
        )
```

- [ ] **Step 5: Run the full suite to verify it passes**

Run: `uv run --extra test pytest -q`
Expected: PASS (all tests green).

- [ ] **Step 6: Commit**

```bash
git add src/telegram_spam_bot/services/message_processor.py src/telegram_spam_bot/services/inspector.py tests/unit/test_message_processor.py tests/unit/test_inspector.py tests/unit/test_handlers.py
git commit -m "feat: apply per-category thresholds to the ban decision"
```

---

### Task 4: Document the new thresholds

**Files:**
- Modify: `.env.example`
- Modify: `README.md`

**Interfaces:**
- Consumes: the behavior from Tasks 1–3.
- Produces: user-facing documentation only.

- [ ] **Step 1: Update `.env.example`**

Add after the `SPAM_THRESHOLD=0.90` line:

```
SPAM_THRESHOLD_ESTAFA=0.50
SPAM_THRESHOLD_PUBLICIDAD=0.70
```

- [ ] **Step 2: Update the README configuration table**

In `README.md`, replace the `SPAM_THRESHOLD` row with:

```markdown
| `SPAM_THRESHOLD` | No | `0.90`; default ban threshold for `no_spam` and `otro`. |
| `SPAM_THRESHOLD_ESTAFA` | No | `0.50`; ban threshold applied to `spam_estafa`. |
| `SPAM_THRESHOLD_PUBLICIDAD` | No | `0.70`; ban threshold applied to `spam_publicidad`. |
```

- [ ] **Step 3: Update the behavior paragraph**

In `README.md`, find the sentence that begins `A ban is attempted only when` and replace it with:

```markdown
A ban is attempted only when `is_spam` is strictly above the threshold that
applies to its category (`spam_estafa` 0.50, `spam_publicidad` 0.70, otherwise
`SPAM_THRESHOLD`) **and** the category is not `anuncio_academia`, so legitimate
academy and course advertisements (computer science, public-exam prep,
languages) are treated as valid.
```

- [ ] **Step 4: Mention the scam criteria**

In `README.md`, extend the privacy/behavior description of the classifier with one sentence after the categories sentence:

```markdown
The `is_spam` question carries explicit criteria that treat guaranteed-return
testimonials, trading/investment referrals, and unsolicited recruitment as
spam, so scam patterns are scored higher.
```

- [ ] **Step 5: Run the full suite**

Run: `uv run --extra test pytest -q`
Expected: PASS (documentation changes do not affect tests).

- [ ] **Step 6: Commit**

```bash
git add .env.example README.md
git commit -m "docs: describe per-category thresholds and scam criteria"
```
