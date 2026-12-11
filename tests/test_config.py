from pathlib import Path

import pytest
from pydantic import ValidationError

from social_links.config import Settings


@pytest.fixture(autouse=True)
def clear_video_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOMESTIC_VIDEO_COUNT", raising=False)
    monkeypatch.delenv("US_STOCK_VIDEO_COUNT", raising=False)


def test_one_domestic_and_one_us_stock_video_by_default() -> None:
    settings = Settings(_env_file=None)
    assert (settings.domestic_video_count, settings.us_stock_video_count) == (1, 1)


def test_video_counts_read_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOMESTIC_VIDEO_COUNT", "2")
    monkeypatch.setenv("US_STOCK_VIDEO_COUNT", "0")
    settings = Settings(_env_file=None)
    assert (settings.domestic_video_count, settings.us_stock_video_count) == (2, 0)


def test_video_count_cannot_be_negative(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("US_STOCK_VIDEO_COUNT", "-1")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_at_least_one_video_per_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOMESTIC_VIDEO_COUNT", "0")
    monkeypatch.setenv("US_STOCK_VIDEO_COUNT", "0")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_news_lookback_hours_defaults_to_24(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEWS_LOOKBACK_HOURS", raising=False)
    assert Settings(_env_file=None).news_lookback_hours == 24


def test_blank_naver_keys_in_env_file_count_as_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("NAVER_CLIENT_ID", raising=False)
    monkeypatch.delenv("NAVER_CLIENT_SECRET", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("NAVER_CLIENT_ID=\nNAVER_CLIENT_SECRET=\n", encoding="utf-8")

    settings = Settings(_env_file=env_file)

    assert settings.naver_client_id is None
    assert settings.naver_client_secret is None


def test_naver_secret_is_hidden_when_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NAVER_CLIENT_ID", "my-id")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "real-secret")

    settings = Settings(_env_file=None)

    assert settings.naver_client_secret is not None
    assert settings.naver_client_secret.get_secret_value() == "real-secret"
    assert "real-secret" not in repr(settings)
