"""Generate a short natural-language insights paragraph for the weekly report.

:func:`generate_insights` asks a Google Gemini model to synthesize 2-4 sentences
highlighting the single most notable thing about the week, grounded strictly in
the :class:`WeeklySummary`'s structured numbers (current-week totals, the
week-over-week change, and the top products / regions by revenue). The model is
instructed not to invent figures that are not in the summary.

This is a *supplementary* feature. It must degrade gracefully and never block or
cancel the underlying report: if no API key is configured it returns ``None``
without contacting the API, and any failure (bad key, quota, timeout, network,
malformed/truncated response) is logged at ``WARNING`` with context and mapped
to ``None`` — :func:`generate_insights` never raises. A ``None`` insights
paragraph means the PDF and email simply omit the section; the report still goes
out.
"""

import logging

from google import genai

from sales_report_generator.config import Settings
from sales_report_generator.processing.transform import WeeklySummary
from sales_report_generator.report.pdf_generator import format_currency

logger = logging.getLogger(__name__)

# Per-request HTTP timeout for the Gemini API call, in milliseconds
# (google-genai's http_options.timeout expects ms). 30s is generous for a
# short generation while still bounding a wedged connection so the weekly run
# does not hang indefinitely on insights.
_TIMEOUT_MS = 30_000

# Generation tuning: a modest temperature keeps the prose grounded while
# allowing natural phrasing. max_output_tokens is set well above what a 2-4
# sentence paragraph needs on its own because Gemini 3.x thinking models
# spend part of this budget on internal reasoning before emitting visible
# text -- a too-small cap truncates the visible answer (finish_reason
# MAX_TOKENS), leaving a fragment rather than a paragraph. 2048 leaves
# comfortable room for both the reasoning and the answer; any residual
# truncation is caught by the finish_reason guard in _completed_text.
_GEN_CONFIG = {"max_output_tokens": 2048, "temperature": 0.4}

# Limit how many top products/regions we feed the model so the prompt stays
# lean and the synthesis focuses on the standouts (these are already revenue-
# sorted downstream; the slice only caps length).
_TOP_PRODUCTS = 5
_TOP_REGIONS = 3


def _pct_plain(change: float | None) -> str:
    """Render a fractional change as a plain signed percentage for the prompt.

    Unlike :func:`pdf_generator.format_pct` (which emits arrows / a "no prior
    data" label for display), this returns a clean ``+15.0%`` / ``-3.2%`` the
    model reads as data, or ``"no prior data"`` when the change is undefined.
    """
    if change is None:
        return "no prior data"
    pct = change * 100
    if pct > 0:
        return f"+{pct:.1f}%"
    if pct < 0:
        return f"{pct:.1f}%"
    return "0.0%"


def _top_products_block(summary: WeeklySummary) -> str:
    """Lines for the top products by revenue, or a none marker when empty."""
    rows = summary.top_products_by_revenue[:_TOP_PRODUCTS]
    if not rows:
        return "Top products by revenue: none"
    return "Top products by revenue:\n" + "\n".join(
        f"- {p.product}: {format_currency(p.revenue)} across {p.units} units" for p in rows
    )


def _top_regions_block(summary: WeeklySummary) -> str:
    """Lines for the top regions by revenue, or a none marker when empty."""
    rows = summary.top_regions_by_revenue[:_TOP_REGIONS]
    if not rows:
        return "Top regions by revenue: none"
    return "Top regions by revenue:\n" + "\n".join(
        f"- {r.region}: {format_currency(r.revenue)} across {r.units} units" for r in rows
    )


def _build_prompt(summary: WeeklySummary) -> str:
    """Assemble the grounded context + instruction the model synthesizes from.

    Only figures present in ``summary`` are listed, so a model that follows the
    instruction cannot invent numbers. Every optional field's absence is stated
    explicitly ("no prior data", "none"), so the model has no ambiguity about
    what is and isn't available for the week.
    """
    current = summary.current_week
    prior = summary.prior_week
    prior_line = (
        f"Prior week: revenue {format_currency(prior.revenue)} across {prior.units} units."
        if prior is not None
        else "Prior week: no prior-week data."
    )
    return (
        "You are a concise business analyst. Using ONLY the sales figures below, "
        "write 2 to 4 sentences highlighting the single most notable thing about "
        "this week -- a standout product or region, or a notable week-over-week "
        "swing. Do not invent or compute numbers that are not listed here, and do "
        "not contrast against a value shown as 'no prior data'.\n\n"
        f"Week: {current.week_start} to {current.week_end}\n"
        f"This week: revenue {format_currency(current.revenue)} across {current.units} units.\n"
        f"{prior_line}\n"
        f"Revenue vs last week: {_pct_plain(summary.revenue_pct_change)}\n"
        f"Units vs last week: {_pct_plain(summary.units_pct_change)}\n"
        f"{_top_products_block(summary)}\n"
        f"{_top_regions_block(summary)}"
    )


def _extract_text(response: object) -> str | None:
    """Pull the visible text from a generate_content response, or ``None``.

    ``response.text`` returns ``None`` when no usable text was produced (e.g. a
    thinking model that consumed its output budget before emitting visible
    text), and may raise for blocked/empty responses. Both are treated as "no
    usable text", so an unusable response degrades to a missing paragraph
    rather than propagating.
    """
    try:
        return getattr(response, "text", None)
    except Exception:
        return None


def _completed_text(response: object) -> str | None:
    """Return the paragraph iff it finished cleanly, else ``None``.

    Grounding a report on a half-generated paragraph is worse than omitting it:
    a response that hit ``MAX_TOKENS`` (a thinking model that ran out of budget
    mid-sentence), was safety-blocked, or otherwise stopped short is treated as
    malformed. Only a clean finish (``STOP`` -- the model naturally ended;
    ``STOP_SEQUENCE`` is treated the same as harmless) is accepted. With no
    candidates metadata surfaced at all, a usable paragraph is accepted rather
    than dropped on a metadata quirk.
    """
    text = _extract_text(response)
    if not text or not text.strip():
        return None
    try:
        finish = response.candidates[0].finish_reason
    except AttributeError, IndexError, TypeError:
        return text.strip()
    name = getattr(finish, "name", None) or str(finish)
    if name not in {"STOP", "STOP_SEQUENCE"}:
        return None
    return text.strip()


def generate_insights(summary: WeeklySummary, settings: Settings) -> str | None:
    """Return a short insights paragraph for ``summary``, or ``None``.

    If ``settings.google_genai_api_key`` is not configured, returns ``None``
    immediately without any API call (insights are off by default). Otherwise
    builds a grounded prompt from ``summary`` and asks the configured
    ``settings.google_genai_model`` for a 2-4 sentence synthesis.

    This function **never raises**: any failure (auth/quota/timeout/network, or
    a response with no usable text) is logged at ``WARNING`` with the model
    name and is returned as ``None`` — so the report is delivered regardless;
    the insights section is simply omitted when unavailable. The API key is
    read from the ``SecretStr`` and used only for the call; it never reaches a
    log line.

    Args:
        summary: The weekly summary to describe; only its structured numbers
            are referenced.
        settings: Runtime settings. ``google_genai_api_key`` (unset -> off) and
            ``google_genai_model`` are read.

    Returns:
        A 2-4 sentence insights paragraph, or ``None`` when insights are
        disabled or unavailable for this run.
    """
    api_key = settings.google_genai_api_key
    if api_key is None:
        return None

    model = settings.google_genai_model
    try:
        client = genai.Client(
            api_key=api_key.get_secret_value(),
            http_options={"timeout": _TIMEOUT_MS},
        )
        response = client.models.generate_content(
            model=model,
            contents=_build_prompt(summary),
            config=_GEN_CONFIG,
        )
        text = _completed_text(response)
        if text is None:
            logger.warning(
                "GenAI insights: %s returned no usable text for the week of %s",
                model,
                summary.current_week.week_start,
            )
            return None
        return text
    except Exception:  # noqa: BLE001 - insights must never block the report
        # Any failure (bad key, quota, timeout, network, response parse) maps
        # to a missing paragraph; the report is still delivered without it.
        # Only the model name is logged (the API key is never logged).
        logger.warning("GenAI insights generation failed for model %s", model, exc_info=True)
        return None
