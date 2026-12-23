import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker


def test_known_error_is_translated():
    text = "\x1b[0;31mERROR:\x1b[0m [youtube] x: Sign in to confirm you’re not a bot"
    assert worker.friendly_error(text).startswith("YouTube pidió verificar")


def test_unknown_error_is_kept():
    assert worker.friendly_error("algo raro") == "algo raro"


def test_disposition_is_safe():
    value = worker.content_disposition('a"\r\nX: b/ñ', ".mp4")
    assert "\r" not in value and "\n" not in value
    assert value.count('"') == 2
    assert "%C3%B1.mp4" in value


@pytest.mark.parametrize("fmt", ["mp4_1080", "mp4_720", "mp4_480", "m4a", "mp3"])
def test_options_are_accepted_by_ytdlp(fmt, tmp_path):
    options = worker.ydl_options(fmt, tmp_path, lambda _: None, lambda _: None)
    with worker.yt_dlp.YoutubeDL(options):
        pass
