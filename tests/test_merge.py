from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from sigexport import merge, models


def test_merge_keeps_new_chat_when_old_markdown_is_missing(tmp_path: Path) -> None:
    message = models.Message(
        date=datetime(2026, 1, 1),
        sender="Alice",
        body="new message",
        quote="",
        sticker=None,
        reactions=[],
        attachments=[],
    )
    chats = {"contact": [message]}
    contacts = {
        "contact": models.Contact(
            id="contact",
            serviceId="service",
            name="Alice",
            number="",
            profile_name="",
            is_group=False,
            members=None,
        )
    }
    destination = tmp_path / "new"
    old = tmp_path / "old"
    (destination / "Alice" / "media").mkdir(parents=True)
    (old / "Alice" / "media").mkdir(parents=True)

    merged = merge.merge_with_old(chats, contacts, destination, old)

    assert merged == chats


@pytest.mark.parametrize(
    "fields",
    [
        {"quote": "\n\n> earlier message\n\n"},
        {"body": "  ", "deleted": True},
        {
            "body": "  ",
            "attachments": [models.Attachment("", "", missing_kind="media")],
        },
        {"body": "  ", "sticker": models.Sticker("1", "pack", "key", "x")},
        {"body": "see [docs](https://example.com)  "},
        {"body": "one\r\ntwo  "},
    ],
    ids=["reply", "deleted", "missing-media", "sticker", "link", "crlf"],
)
def test_merge_does_not_duplicate_already_exported_message(
    tmp_path: Path, fields: dict[str, Any]
) -> None:
    defaults: dict[str, Any] = {
        "date": datetime(2026, 1, 1, 12, 0, 5),
        "sender": "Alice",
        "body": "hello  ",
        "quote": "",
        "sticker": None,
        "reactions": [],
        "attachments": [],
    }
    message = models.Message(**(defaults | fields))
    old_md = tmp_path / "chat.md"
    with old_md.open("w", encoding="utf-8") as f:
        print(message.to_md(), file=f)

    merged = merge.merge_chat([message], old_md)

    assert merged == [message]


def test_merge_keeps_all_new_messages_from_the_same_minute(tmp_path: Path) -> None:
    def message(second: int, **fields: Any) -> models.Message:
        defaults: dict[str, Any] = {
            "date": datetime(2026, 1, 1, 12, 0, second),
            "sender": "Alice",
            "body": "  ",
            "quote": "",
            "sticker": None,
            "reactions": [],
            "attachments": [],
        }
        return models.Message(**(defaults | fields))

    messages = [
        message(1, sticker=models.Sticker("1", "pack", "key", "x")),
        message(2, attachments=[models.Attachment("a.jpg", "media/a.jpg")]),
        message(3, body="hi  ", reactions=[models.Reaction("Dr: Bob", "+")]),
    ]
    old_md = tmp_path / "chat.md"
    with old_md.open("w", encoding="utf-8") as f:
        for msg in messages[:2]:
            print(msg.to_md(), file=f)

    assert merge.merge_chat(messages, old_md) == messages


def test_merge_keeps_old_attachment_with_unicode_space() -> None:
    """Exports from before 2025 kept the U+202F of macOS screenshots in the path."""
    name = "Screenshot_at_3.45\u202fPM_(2).png"
    lines = [
        "[2024-06-01 15:46:00] Alice: look  "
        f"![{name}](./media/{name})  [notes.pdf](./media/notes.pdf)\n"
    ]

    [message] = merge.lines_to_msgs(lines)
    merged = message.to_message()

    assert merged.body.strip() == "look"
    assert [(a.name, a.path) for a in merged.attachments] == [
        (name, f"./media/{name}"),
        ("notes.pdf", "./media/notes.pdf"),
    ]


def test_merge_keeps_old_attachment_with_parentheses(tmp_path: Path) -> None:
    attachments = [
        models.Attachment(name, f"media/{name}")
        for name in ("photo_(1).jpg", "notes.pdf")
    ]
    message = models.Message(
        date=datetime(2026, 1, 1, 12, 0),
        sender="Alice",
        body="look  ",
        quote="",
        sticker=None,
        reactions=[],
        attachments=attachments,
    )
    old_md = tmp_path / "chat.md"
    with old_md.open("w", encoding="utf-8") as f:
        print(message.to_md(), file=f)

    [merged] = merge.merge_chat([], old_md)

    assert merged.body.strip() == "look"
    assert [(a.name, a.path) for a in merged.attachments] == [
        ("photo_(1).jpg", "./media/photo_(1).jpg"),
        ("notes.pdf", "./media/notes.pdf"),
    ]
