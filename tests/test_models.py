from datetime import datetime
from pathlib import Path

import pytest

from sigexport import html, models


def _message(attachments: list[models.Attachment]) -> models.Message:
    return models.Message(
        date=datetime(2024, 6, 1, 14, 0, 0),
        sender="Alice",
        body="",
        quote="",
        sticker=None,
        reactions=[],
        attachments=attachments,
    )


@pytest.mark.parametrize(
    "path",
    ["media/IMG_1234.JPG", "media/photo.PNG", "media/anim.WebP"],
)
def test_is_image_matches_uppercase_extensions(path: str) -> None:
    assert models.is_image(path)


@pytest.mark.parametrize(
    "path",
    ["media/VOICE.M4A", "media/clip.MP3", "media/note.Opus"],
)
def test_is_audio_matches_uppercase_extensions(path: str) -> None:
    assert models.is_audio(path)


@pytest.mark.parametrize(
    "path",
    ["media/CLIP.MOV", "media/video.MP4", "media/rec.WebM"],
)
def test_is_video_matches_uppercase_extensions(path: str) -> None:
    assert models.is_video(path)


def test_uppercase_image_renders_inline_in_markdown_and_html() -> None:
    att = models.Attachment(name="IMG_1234.JPG", path="media/IMG_1234.JPG")
    msg = _message([att])

    assert "![IMG_1234.JPG](./media/IMG_1234.JPG)" in msg.to_md()

    out = html.create_html("Chat", [msg])
    assert "modal-state" in out
    assert 'class="file"' not in out


def test_uppercase_video_and_audio_render_media_tags_in_html() -> None:
    video = models.Attachment(name="CLIP.MOV", path="media/CLIP.MOV")
    audio = models.Attachment(name="VOICE.M4A", path="media/VOICE.M4A")
    out = html.create_html("Chat", [_message([video, audio])])

    assert "<video" in out
    assert "<audio" in out
    assert 'class="file"' not in out


def test_missing_uppercase_image_uses_image_placeholder(tmp_path: Path) -> None:
    att = models.Attachment(name="IMG_1234.JPG", path="media/IMG_1234.JPG")
    out = html.create_html("Chat", [_message([att])], media_dir=tmp_path)

    assert "Image not exported" in out
