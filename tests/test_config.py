"""Tests for sales_report_generator.config — settings loading and validation."""

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from sales_report_generator.config import Settings

# Every env var Settings reads. Unset for the whole module so tests are
# deterministic regardless of the host shell or a stray local .env on the path.
_ENV_VARS = (
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USERNAME",
    "SMTP_PASSWORD",
    "REPORT_RECIPIENT",
    "SALES_DATA_PATH",
    "GOOGLE_SHEETS_CREDENTIALS_PATH",
    "GOOGLE_SHEETS_SPREADSHEET_ID",
    "GOOGLE_SHEETS_WORKSHEET_NAME",
    "GOOGLE_GENAI_API_KEY",
    "GOOGLE_GENAI_MODEL",
)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def _valid_fields(**overrides: object) -> dict[str, object]:
    """Minimal valid settings fields; tests override what they need."""
    return {
        "smtp_username": "user@example.com",
        "smtp_password": "secret",
        "report_recipient": "owner@example.com",
        **overrides,
    }


def test_loads_required_fields():
    # _env_file=None disables the .env file so tests don't depend on a local one.
    settings = Settings(_env_file=None, **_valid_fields())

    assert settings.smtp_username == "user@example.com"
    assert settings.report_recipient == "owner@example.com"
    assert isinstance(settings.smtp_password, SecretStr)
    assert settings.smtp_password.get_secret_value() == "secret"


def test_applies_defaults():
    settings = Settings(_env_file=None, **_valid_fields())

    assert settings.smtp_host == "smtp.gmail.com"
    assert settings.smtp_port == 587
    assert isinstance(settings.smtp_port, int)
    assert settings.sales_data_path == Path("data/sample_sales.csv")


def test_port_coerced_to_int_from_string():
    # Values arrive as strings from the environment; pydantic coerces to int.
    settings = Settings(_env_file=None, **_valid_fields(smtp_port="465"))

    assert settings.smtp_port == 465
    assert isinstance(settings.smtp_port, int)


def test_blank_optional_fields_become_none():
    settings = Settings(
        _env_file=None,
        **_valid_fields(
            google_sheets_credentials_path="",
            google_genai_api_key="",
        ),
    )

    assert settings.google_sheets_credentials_path is None
    assert settings.google_genai_api_key is None


def test_nonblank_optional_fields_populated():
    settings = Settings(
        _env_file=None,
        **_valid_fields(
            google_sheets_credentials_path="/tmp/svc.json",
            google_genai_api_key="genai-key",
        ),
    )

    assert settings.google_sheets_credentials_path == Path("/tmp/svc.json")
    assert isinstance(settings.google_genai_api_key, SecretStr)
    assert settings.google_genai_api_key.get_secret_value() == "genai-key"


@pytest.mark.parametrize("missing", ["smtp_username", "smtp_password", "report_recipient"])
def test_missing_required_field_raises_validation_error(missing: str):
    fields = _valid_fields()
    fields.pop(missing)

    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, **fields)

    errors = exc_info.value.errors()
    assert len(errors) == 1
    assert errors[0]["loc"] == (missing,)
    assert errors[0]["type"] == "missing"


def test_google_sheets_spreadsheet_id_and_worksheet_name_defaults():
    blank = Settings(_env_file=None, **_valid_fields(google_sheets_spreadsheet_id=""))
    assert blank.google_sheets_spreadsheet_id is None
    assert blank.google_sheets_worksheet_name == "Sheet1"
    set_ = Settings(_env_file=None, **_valid_fields(google_sheets_spreadsheet_id="abc123"))
    assert set_.google_sheets_spreadsheet_id == "abc123"
