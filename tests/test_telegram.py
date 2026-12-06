from __future__ import annotations

from app.telegram import TelegramClient, escape, split_message


def test_escape_keeps_quotes_and_encodes_angle_brackets():
    assert escape("<b>a & b</b>") == "&lt;b&gt;a &amp; b&lt;/b&gt;"
    assert escape("it's \"fine\"") == "it's \"fine\""


def test_short_message_is_one_chunk():
    assert split_message("hello") == ["hello"]


def test_long_message_splits_under_limit():
    text = "\n".join(f"line {index} " + "x" * 200 for index in range(60))
    chunks = split_message(text, limit=500)
    assert all(len(chunk) <= 500 for chunk in chunks)
    assert "line 0" in chunks[0]
    assert "line 59" in chunks[-1]


def test_unconfigured_client_reports_skipped():
    from app.config import Settings

    client = TelegramClient(Settings(telegram_bot_token="", telegram_chat_id=""))
    assert client.configured is False
    result = client.send_message("hello")
    assert result["status"] == "skipped"
