"""Tests for sales_report_generator.report.insights — GenAI weekly paragraph.

``google.genai.Client`` is replaced by a recording fake so nothing contacts the
real Gemini API. The tests cover the graceful-degradation contract:

* no API key configured -> ``None``, with no API call attempted;
* a clean model response (``finish_reason STOP``) -> the paragraph;
* an API failure (bad key / quota / timeout / network) -> ``None``, logged at
  WARNING, never raised;
* a truncated or blocked response (``MAX_TOKENS`` / non-``STOP``) -> ``None``
  rather than a half-generated paragraph leaking into the report.
"""

import logging
from datetime import date
from types import SimpleNamespace as N
from unittest.mock import MagicMock

import pandas as pd

import sales_report_generator.report.insights as insights
from sales_report_generator.config import Settings
from sales_report_generator.processing.transform import summarize_weekly

# Reference Wednesday 2024-01-17 -> current week Mon 2024-01-15..Sun 2024-01-21.
REF = date(2024, 1, 17)

# Current: 2*10 + 1*5 = 25.00 / 3 units; prior: 10 + 10 = 20.00 / 3 units.
_ROWS = [
    ["2024-01-15", "Widget", "North", 2, 10.00],
    ["2024-01-16", "Gadget", "South", 1, 5.00],
    ["2024-01-08", "Widget", "North", 1, 10.00],
    ["2024-01-09", "Gadget", "South", 2, 5.00],
]
_SUMMARY = summarize_weekly(
    pd.DataFrame(_ROWS, columns=["date", "product", "region", "quantity", "unit_price"]), REF
)


def _settings(**overrides: object) -> Settings:
    """Minimal valid Settings; tests override the genai fields they need."""
    return Settings(
        _env_file=None,
        smtp_username="sender@example.com",
        smtp_password="hunter2",
        report_recipient="owner@example.com",
        smtp_host="smtp.example.com",
        smtp_port=587,
        **overrides,
    )


def _resp(text: str | None, finish: str = "STOP") -> object:
    """A generate_content response stand-in for the real return type.

    ``response.text`` and ``response.candidates[0].finish_reason.name`` are the
    only attributes :func:`generate_insights` reads. ``finish`` populates the
    candidate's finish_reason enum ``name``; pass ``finish=None`` to model a
    response that surfaces no candidates at all.
    """
    if finish is None:
        return N(text=text)
    return N(text=text, candidates=[N(finish_reason=N(name=finish))])


def _ok_response_factory():
    return lambda *a, **k: _resp("South region led the week at $15.00 in revenue.")


def _patch_genai(monkeypatch, response_factory):
    """Replace ``google.genai.Client`` with a recording fake.

    ``response_factory()`` returns whatever should come back from
    ``client.models.generate_content``. Records the api_key, http_options, and
    the (model, contents, config) call so the tests assert the API was wired the
    way the spec requires -- or not wired at all.
    """
    client = MagicMock()
    client.models.generate_content.side_effect = response_factory

    def factory(*, api_key, http_options=None):
        client.api_key = api_key
        client.http_options = http_options
        return client

    monkeypatch.setattr(insights.genai, "Client", factory)
    return client


def test_no_api_key_returns_none_without_contacting_the_api(monkeypatch):
    # If anything constructed a Client or called the API, fail loudly.
    def _boom(*a, **k):
        raise AssertionError("GenAI API must not be contacted without an API key")

    monkeypatch.setattr(insights.genai, "Client", _boom)

    settings = _settings(google_genai_api_key=None)

    result = insights.generate_insights(_SUMMARY, settings)

    assert result is None


def test_clean_response_returns_the_paragraph(monkeypatch):
    client = _patch_genai(monkeypatch, _ok_response_factory())
    settings = _settings(google_genai_api_key="test-key", google_genai_model="gemini-3.5-flash")

    result = insights.generate_insights(_SUMMARY, settings)

    assert result == "South region led the week at $15.00 in revenue."
    # The API was contacted exactly once, with the configured model and a
    # grounded prompt; the key was unwrapped from the SecretStr.
    client.models.generate_content.assert_called_once()
    called_model = client.models.generate_content.call_args.kwargs["model"]
    called_contents = client.models.generate_content.call_args.kwargs["contents"]
    called_config = client.models.generate_content.call_args.kwargs["config"]
    assert called_model == "gemini-3.5-flash"
    assert client.api_key == "test-key"
    assert "Using ONLY the sales figures below" in called_contents
    # The current-week revenue ($25.00 for this fixture) is grounded into the
    # prompt, so the model isn't asked to invent the headline number.
    assert format(_SUMMARY.current_week.revenue, ",.2f") in called_contents
    assert "$25.00" in called_contents
    assert called_config["max_output_tokens"] > 0
    # A per-request timeout was configured (milliseconds on this SDK).
    assert client.http_options["timeout"] == insights._TIMEOUT_MS


def test_api_failure_returns_none_logged_and_never_raises(monkeypatch, caplog):
    # Representative failure: a bad key / quota / network surfaces as a
    # google.genai.errors exception. The fake raises one; insights must catch
    # it, log at WARNING, and return None -- never raise up to the caller.
    from google.genai import errors as genai_errors

    def raising_factory():
        def _raise(*a, **k):
            raise genai_errors.ClientError(403, {"error": {"message": "API key not valid"}}, None)

        return _raise

    _patch_genai(monkeypatch, raising_factory())
    settings = _settings(google_genai_api_key="bad-key")

    with caplog.at_level(logging.WARNING, logger="sales_report_generator.report.insights"):
        result = insights.generate_insights(_SUMMARY, settings)

    assert result is None
    failures = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(failures) == 1
    # The model name is logged for context; the API key is NOT.
    assert "gemini-3.5-flash" in failures[0].getMessage()
    assert "bad-key" not in failures[0].getMessage()


def test_truncated_max_tokens_response_degrades_to_none_not_a_fragment(monkeypatch):
    # A thinking model that ran out of output budget mid-sentence returns a
    # non-empty but incomplete paragraph with finish_reason MAX_TOKENS. That
    # must NOT leak into the report -- it's treated as no usable paragraph.
    def factory():
        return lambda *a, **k: _resp(
            "South region led the week at $15.00 acros", finish="MAX_TOKENS"
        )

    _patch_genai(monkeypatch, factory())
    settings = _settings(google_genai_api_key="test-key")

    result = insights.generate_insights(_SUMMARY, settings)

    assert result is None


def test_no_text_response_degrades_to_none(monkeypatch, caplog):
    # response.text is None when the model produced no usable text at all
    # (e.g. the whole budget spent on reasoning). Degrades to None + a warning.
    def factory():
        return lambda *a, **k: _resp(None)

    _patch_genai(monkeypatch, factory())
    settings = _settings(google_genai_api_key="test-key")

    with caplog.at_level(logging.WARNING, logger="sales_report_generator.report.insights"):
        result = insights.generate_insights(_SUMMARY, settings)

    assert result is None


def test_prompt_grounded_only_in_summary_figures_and_marks_absences():
    # _build_prompt must list only figures present in the summary and state each
    # unset field explicitly, so the model can't invent numbers it wasn't given.
    # An empty week (no rows) is the cleanest fixture: zero totals, no prior
    # week, empty breakdowns -> every absence surfaces in the prompt. Built the
    # real way (not hand-assembled) so the typed sub-models are valid.
    empty_summary = summarize_weekly(
        pd.DataFrame([], columns=["date", "product", "region", "quantity", "unit_price"]), REF
    )

    prompt = insights._build_prompt(empty_summary)

    assert "no prior-week data" in prompt
    assert "Top products by revenue: none" in prompt
    assert "Top regions by revenue: none" in prompt
    assert "no prior data" in prompt  # the WoW change lines
