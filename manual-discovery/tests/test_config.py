"""Credential loading stays separate from the RAG application's configuration."""

import pytest

from manual_discovery.config import Settings


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in (
        "ATRIA_API_KEY",
        "SERPER_API_KEY",
        "ATRIA_BASE_URL",
        "ATRIA_MODEL",
        "DISCOVERY_OUTPUT_DIR",
    ):
        monkeypatch.delenv(name, raising=False)


def test_loads_explicit_module_env_without_changing_process_environment(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "ATRIA_API_KEY=fixture-atria\n"
        "SERPER_API_KEY=fixture-serper\n"
        "ATRIA_MODEL=fixture-model\n"
        f"DISCOVERY_OUTPUT_DIR={tmp_path / 'reports'}\n"
    )

    settings = Settings.load(env_file)

    assert settings.atria_api_key == "fixture-atria"
    assert settings.serper_api_key == "fixture-serper"
    assert settings.model_id == "fixture-model"
    assert settings.output_dir == tmp_path / "reports"
    assert settings.missing_keys() == []
    assert Settings.load(tmp_path / "nonexistent.env").missing_keys() == [
        "ATRIA_API_KEY",
        "SERPER_API_KEY",
    ]


def test_environment_overrides_dotenv_credentials(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("ATRIA_API_KEY=old-fixture-key\nSERPER_API_KEY=fixture-serper\n")
    monkeypatch.setenv("ATRIA_API_KEY", "environment-fixture-key")

    assert Settings.load(env_file).atria_api_key == "environment-fixture-key"


def test_credentials_are_not_in_settings_repr():
    settings = Settings(
        atria_api_key="fixture-private-atria", serper_api_key="fixture-private-serper"
    )

    assert "fixture-private" not in repr(settings)


def test_live_validation_names_missing_credentials_without_echoing_present_key():
    settings = Settings(atria_api_key="fixture-private-atria")

    with pytest.raises(ValueError, match="SERPER_API_KEY") as error:
        settings.validate_live()

    assert "fixture-private-atria" not in str(error.value)


@pytest.mark.parametrize(
    "base_url",
    [
        "http://api.example.org/v1",
        "https://username:password@api.example.org/v1",
        "https:///v1",
    ],
)
def test_live_validation_requires_https_without_embedded_credentials(base_url):
    settings = Settings(
        atria_api_key="fixture-atria", serper_api_key="fixture-serper", base_url=base_url
    )

    with pytest.raises(ValueError, match="HTTPS URL without embedded credentials"):
        settings.validate_live()


def test_live_validation_accepts_configured_https_provider():
    settings = Settings(atria_api_key="fixture-atria", serper_api_key="fixture-serper")

    settings.validate_live()


def test_model_smoke_validation_does_not_require_search_key():
    Settings(atria_api_key="fixture-atria").validate_model()


def test_model_smoke_still_rejects_plaintext_endpoint():
    with pytest.raises(ValueError, match="HTTPS"):
        Settings(atria_api_key="fixture-atria", base_url="http://example.com").validate_model()
