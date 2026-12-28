import pytest

from telegram_spam_bot.config import Settings


@pytest.fixture(autouse=True)
def isolate_dotenv_loading(monkeypatch):
    monkeypatch.setattr("telegram_spam_bot.config.load_dotenv", lambda: None)


def _set_required_settings(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:test")
    monkeypatch.setenv("OPENCODE_API_KEY", "zen-test")


def test_defaults_and_required_secrets(monkeypatch, tmp_path):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "state" / "bot.sqlite3"))

    settings = Settings.from_env()

    assert settings.bot_token == "123:test"
    assert settings.opencode_api_key == "zen-test"
    assert settings.jev_endpoint == "https://opencode.ai/zen/v1/systemone"
    assert settings.jev_model == "jev-1.14"
    assert settings.db_path == str(tmp_path / "state" / "bot.sqlite3")
    assert settings.classify_first_n == 3
    assert settings.spam_threshold == 0.90


@pytest.mark.parametrize("name", ["BOT_TOKEN", "OPENCODE_API_KEY"])
def test_rejects_missing_required_secrets_without_exposing_values(monkeypatch, name):
    _set_required_settings(monkeypatch)
    monkeypatch.delenv(name)

    with pytest.raises(ValueError, match=name) as error:
        Settings.from_env()

    assert "123:test" not in str(error.value)
    assert "zen-test" not in str(error.value)


def test_missing_secret_is_independent_of_dotenv_contents(monkeypatch):
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)

    with pytest.raises(ValueError, match="BOT_TOKEN"):
        Settings.from_env()


def test_rejects_out_of_range_threshold_without_exposing_value(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("SPAM_THRESHOLD", "1.1")

    with pytest.raises(ValueError, match="SPAM_THRESHOLD") as error:
        Settings.from_env()

    assert "1.1" not in str(error.value)


@pytest.mark.parametrize("value", ["0", "-1"])
def test_rejects_non_positive_classification_count(monkeypatch, value):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("CLASSIFY_FIRST_N", value)

    with pytest.raises(ValueError, match="CLASSIFY_FIRST_N"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["0", "-1"])
def test_rejects_non_positive_jev_timeout(monkeypatch, value):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("JEV_TIMEOUT_SECONDS", value)

    with pytest.raises(ValueError, match="JEV_TIMEOUT_SECONDS"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["nan", "inf"])
def test_rejects_non_finite_jev_timeout(monkeypatch, value):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("JEV_TIMEOUT_SECONDS", value)

    with pytest.raises(ValueError, match="JEV_TIMEOUT_SECONDS"):
        Settings.from_env()


def test_invalid_numeric_setting_does_not_expose_value_in_exception_chain(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("JEV_TIMEOUT_SECONDS", "private-timeout-value")

    with pytest.raises(ValueError, match="JEV_TIMEOUT_SECONDS") as error:
        Settings.from_env()

    assert error.value.__cause__ is None


@pytest.mark.parametrize("endpoint", ["http://example.com/classify", "not a URL"])
def test_rejects_non_https_jev_endpoint(monkeypatch, endpoint):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("JEV_ENDPOINT", endpoint)

    with pytest.raises(ValueError, match="JEV_ENDPOINT"):
        Settings.from_env()


def test_jev_fallback_model_defaults_to_none_when_unset(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.delenv("JEV_FALLBACK_MODEL", raising=False)

    assert Settings.from_env().jev_fallback_model is None


def test_jev_fallback_model_parses_from_env(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("JEV_FALLBACK_MODEL", "jev-1.14")

    assert Settings.from_env().jev_fallback_model == "jev-1.14"


def test_jev_fallback_model_treats_blank_as_unset(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("JEV_FALLBACK_MODEL", "   ")

    assert Settings.from_env().jev_fallback_model is None


def test_jev_min_interval_defaults_to_five_seconds(monkeypatch):
    _set_required_settings(monkeypatch)

    assert Settings.from_env().jev_min_interval_seconds == 5.0


def test_jev_min_interval_parses_from_env(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("JEV_MIN_INTERVAL_SECONDS", "2.5")

    assert Settings.from_env().jev_min_interval_seconds == 2.5


def test_jev_min_interval_allows_zero_to_disable_pacing(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("JEV_MIN_INTERVAL_SECONDS", "0")

    assert Settings.from_env().jev_min_interval_seconds == 0.0


@pytest.mark.parametrize("value", ["-1", "nan", "inf"])
def test_rejects_invalid_jev_min_interval(monkeypatch, value):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("JEV_MIN_INTERVAL_SECONDS", value)

    with pytest.raises(ValueError, match="JEV_MIN_INTERVAL_SECONDS"):
        Settings.from_env()


def test_proprietario_user_id_defaults_to_none_when_unset(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.delenv("PROPIETARIO", raising=False)

    assert Settings.from_env().proprietario_user_id is None


def test_proprietario_user_id_parses_integer(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("PROPIETARIO", "123456789")

    assert Settings.from_env().proprietario_user_id == 123456789


def test_proprietario_user_id_treats_blank_as_unset(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("PROPIETARIO", "   ")

    assert Settings.from_env().proprietario_user_id is None


def test_rejects_non_integer_proprietario_without_exposing_value(monkeypatch):
    _set_required_settings(monkeypatch)
    monkeypatch.setenv("PROPIETARIO", "private-proprietario-value")

    with pytest.raises(ValueError, match="PROPIETARIO") as error:
        Settings.from_env()

    assert "private-proprietario-value" not in str(error.value)
    assert error.value.__cause__ is None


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
