"""Rendering: escaping, report shape, chunking."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from statisbot.domain.models import UserCount
from statisbot.domain.stats import summarize_day, summarize_range
from statisbot.rendering.format import bar, escape, plural, split_message
from statisbot.rendering.reports import (
    day_report,
    forget_text,
    help_text,
    privacy_text,
    top_report,
    week_report,
    window_report,
)

DAY = date(2026, 6, 1)


def test_escape_handles_telegram_specials() -> None:
    assert escape("<b>hola & adiós</b>") == "&lt;b&gt;hola &amp; adiós&lt;/b&gt;"


def test_username_cannot_inject_html(make_message) -> None:
    message = make_message(
        username="<script>alert(1)</script>", ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC)
    )
    report = day_report(summarize_day(DAY, [message]))
    assert "<script>" not in report
    assert "&lt;script&gt;" in report


def test_day_report_says_so_when_empty() -> None:
    report = day_report(summarize_day(DAY, []))
    assert "No hubo ni un mensaje ese día" in report
    assert "apuntador" not in report
    assert "Total" not in report


def test_day_report_lists_only_active_hours(make_message) -> None:
    messages = [
        make_message(message_id=1, ts_utc=datetime(2026, 6, 1, 7, 0, tzinfo=UTC)),
        make_message(message_id=2, ts_utc=datetime(2026, 6, 1, 7, 30, tzinfo=UTC)),
        make_message(message_id=3, ts_utc=datetime(2026, 6, 1, 20, 0, tzinfo=UTC)),
    ]
    report = day_report(summarize_day(DAY, messages))
    assert report.count("<code>") == 2
    assert "<code>09:00</code>" in report
    assert "<code>22:00</code>" in report


def test_week_report_shows_seven_days_including_sunday(make_message) -> None:
    start, end = date(2026, 6, 1), date(2026, 6, 7)
    messages = [
        make_message(message_id=1, ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC)),
        make_message(message_id=2, ts_utc=datetime(2026, 6, 7, 10, tzinfo=UTC)),
    ]
    report = week_report(summarize_range(start, end, messages))
    assert "domingo" in report
    assert "lunes" in report
    assert report.count("<code>") >= 7


def test_week_report_handles_a_silent_week() -> None:
    report = week_report(summarize_range(DAY, DAY + timedelta(days=6), []))
    assert "silencio absoluto" in report


def test_top_report_without_data() -> None:
    assert "nada que rankear" in top_report([], title="Top histórico")


def test_top_report_does_not_double_a_leading_at_sign() -> None:
    users = [
        UserCount(
            user_id=1,
            username="@pablo",
            count=3,
            last_seen=datetime(2026, 6, 1, 10, tzinfo=UTC),
        )
    ]
    report = top_report(users, title="Top histórico")
    assert "@pablo" in report
    assert "@@pablo" not in report


def test_bar_scales_and_never_returns_empty_for_non_zero() -> None:
    assert bar(0, 10) == ""
    assert bar(1, 1000) == "█"
    assert bar(10, 10) == "█" * 12
    assert 0 < len(bar(5, 10)) < 12


def test_plural() -> None:
    assert plural(1, "mensaje") == "mensaje"
    assert plural(2, "mensaje") == "mensajes"
    assert plural(0, "mensaje") == "mensajes"


def test_split_message_respects_limit_and_keeps_content() -> None:
    lines = [f"<b>línea {index}</b> " + "x" * 80 for index in range(120)]
    text = "\n".join(lines)
    chunks = split_message(text, limit=500)

    assert len(chunks) > 1
    assert all(len(chunk) <= 500 for chunk in chunks)
    assert "\n".join(chunks) == text
    for chunk in chunks:
        assert chunk.count("<b>") == chunk.count("</b>")


def test_split_handles_a_single_oversized_line() -> None:
    chunks = split_message("y" * 1200, limit=500)
    assert all(len(chunk) <= 500 for chunk in chunks)
    assert "".join(chunks) == "y" * 1200


def test_split_counts_utf16_units_not_code_points() -> None:
    text = "😀" * 3000  # 6000 UTF-16 units in 3000 code points
    chunks = split_message(text)
    assert len(chunks) > 1
    assert all(len(chunk.encode("utf-16-le")) // 2 <= 4096 for chunk in chunks)
    assert "".join(chunks) == text


def test_split_never_cuts_a_tag_in_an_oversized_line() -> None:
    text = "<b>" + "x" * 1200 + "</b>"
    chunks = split_message(text, limit=500)
    assert all(len(chunk.encode("utf-16-le")) // 2 <= 500 for chunk in chunks)
    assert "".join(chunks) == text
    for chunk in chunks:
        lt = chunk.rfind("<")
        if lt != -1:
            assert ">" in chunk[lt:], "chunk ends inside an HTML tag"
        amp = chunk.rfind("&")
        if amp != -1:
            assert ";" in chunk[amp:], "chunk ends inside an entity"


def test_window_report_includes_summary_when_present(make_message) -> None:
    messages = [make_message(message_id=1, ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC))]
    stats = summarize_range(DAY, DAY, messages)
    report = window_report(stats, label="hoy", summary="Hablasteis de <cosas>")
    assert "Resumen de hoy" in report
    assert "&lt;cosas&gt;" in report


def test_privacy_text_mentions_retention_and_forget() -> None:
    text = privacy_text(365, "zdr_strict")
    assert "365 días" in text
    assert "/forget" in text
    assert "/progreso off" in text
    assert "indefinidamente" in text
    assert "Zero Data Retention" in text
    assert "sin retención de seguridad" in text


def test_privacy_text_uses_a_finite_stats_window_when_configured() -> None:
    text = privacy_text(365, "zdr_strict", stats_retention_days=730)
    assert "730 días" in text
    assert "aparte de los mensajes" in text


def test_privacy_text_zero_stats_window_is_worded_like_daily_retention() -> None:
    text = privacy_text(365, "zdr_strict", stats_retention_days=0)
    assert "al terminar el día" in text


def test_privacy_text_differs_when_a_non_zdr_fallback_is_allowed() -> None:
    strict = privacy_text(365, "zdr_strict")
    fallback = privacy_text(365, "non_zdr_fallback")
    assert fallback != strict
    assert "sin esa garantía" in fallback


def test_help_lists_the_commands() -> None:
    text = help_text()
    for command in (
        "/stats",
        "/semana",
        "/resumen",
        "/top",
        "/privacidad",
        "/forget",
        "/progreso",
    ):
        assert command in text


def test_forget_text_claims_backup_deletion_only_when_it_worked() -> None:
    clean = forget_text(3, scrubbed=2, failed=0)
    assert "He borrado 3 mensajes" in clean
    assert "2 copias de seguridad" in clean
    assert "administrador" not in clean

    broken = forget_text(3, scrubbed=1, failed=1)
    assert "1 copia de seguridad" in broken
    assert "administrador" in broken
    assert "También los he borrado" not in broken
