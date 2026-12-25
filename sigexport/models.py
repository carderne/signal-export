from __future__ import annotations

import json
import os
import re
from collections import namedtuple
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

JsonDict = dict[str, Any]


@dataclass
class RawMessage:
    conversation_id: str
    id: str

    body: str
    type: str | None
    source: Any | None

    timestamp: int | None
    sent_at: int | None
    server_timestamp: int | None

    has_attachments: bool
    attachments: list[dict[str, str]]

    read_status: bool | None
    seen_status: bool | None

    call_history: dict[str, Any] | None
    reactions: list[dict[str, Any]]
    sticker: dict[str, Any] | None
    quote: dict[str, Any] | None

    deleted: bool = False
    has_visual_media: bool = False
    disappearing: bool = False

    def get_ts(self: RawMessage) -> int:
        if self.sent_at and self.server_timestamp:
            if self.server_timestamp < self.sent_at:
                return self.server_timestamp
            else:
                return self.sent_at
        elif self.sent_at:
            return self.sent_at
        elif self.timestamp:
            return self.timestamp
        return 0


@dataclass
class Sticker:
    id: str
    packId: str
    packKey: str
    emoji: str
    extension: str | None = None

    @property
    def label(self: Sticker) -> str:
        """Text stand-in for the sticker, as not every sticker has an emoji."""
        return self.emoji or "sticker"

    def get_path(self: Sticker, export_dest: Path | None = None) -> str | None:
        if not export_dest:
            if self.extension:
                return (
                    "exported_stickers/"
                    + self.packId
                    + "/"
                    + self.id
                    + "."
                    + self.extension
                )
            else:
                return None

        pack_path = Path(export_dest) / "exported_stickers" / self.packId
        if not pack_path.is_dir():
            return None

        for file_name in os.listdir(pack_path):
            if file_name.startswith(self.id + "."):
                self.extension = file_name.split(".")[-1]
                return "exported_stickers/" + self.packId + "/" + file_name
        return None


@dataclass
class Contact:
    id: str
    serviceId: str
    name: str | None
    number: str
    profile_name: str
    is_group: bool
    members: list[str] | None
    # Human-readable name for display in the conversation (sender labels,
    # reactions, HTML title). Unlike `name`, it has no folder-uniqueness
    # suffix, so two "Alice"s live in Alice/ and Alice2/ but both read "Alice".
    display: str | None = None
    # the db owner (you): shown as "Me", so reactions don't read "Note to Self"
    is_owner: bool = False


Contacts = dict[str, Contact]
Convos = dict[str, list[RawMessage]]

Reaction = namedtuple("Reaction", ["name", "emoji"])


def is_image(p: str) -> bool:
    suffix = p.split(".")
    return len(suffix) > 1 and suffix[-1].lower() in [
        "png",
        "jpg",
        "jpeg",
        "gif",
        "tif",
        "tiff",
        "webp",
        "apng",
        "svg",
    ]


def is_audio(p: str) -> bool:
    suffix = p.split(".")
    return len(suffix) > 1 and suffix[-1].lower() in [
        "m4a",
        "aac",
        "mp3",
        "ogg",
        "opus",
        "wav",
        "flac",
    ]


def is_video(p: str) -> bool:
    suffix = p.split(".")
    return len(suffix) > 1 and suffix[-1].lower() in [
        "mp4",
        "mov",
        "mkv",
        "mpeg",
        "webm",
        "qt",
    ]


@dataclass
class Attachment:
    name: str
    path: str
    # set when the attachment existed but wasn't included in the export
    # (e.g. --no-attachments, missing source file, failed decrypt)
    missing_kind: str | None = None


@dataclass
class Message:
    date: datetime
    sender: str
    body: str
    quote: str
    sticker: Sticker | None
    reactions: list[Reaction]
    attachments: list[Attachment]
    deleted: bool = False
    call: bool = False
    missed: bool = False
    # Signal's stable message id, used to de-duplicate on `--update`
    id: str = ""
    # message had a disappearing timer (only captured with --include-disappearing)
    disappearing: bool = False

    def to_md(self: Message) -> str:
        date_str = self.date.strftime("%Y-%m-%d %H:%M:%S")
        if self.deleted:
            return f"[{date_str}] {self.sender}: (This message was deleted)\n"
        body = self.body

        if len(self.reactions) > 0:
            reactions = [f"{r.name}: {r.emoji}" for r in self.reactions]
            body = body.strip() + "\n(- " + ", ".join(reactions) + " -)"

        if self.sticker:
            sticker_path = self.sticker.get_path()
            if sticker_path:
                body += f"[{self.sticker.label}](../{sticker_path})  "
            else:
                body = body.strip() + "\n(( " + self.sticker.label + " ))"

        for att in self.attachments:
            if att.missing_kind is not None:
                body += f"({att.missing_kind} not exported)  "
                continue
            if is_image(att.path):
                body += "!"
            body += f"[{att.name}](./{att.path})  "

        return f"[{date_str}] {self.sender}: {self.quote}{body.strip()}\n"

    def comp(self: Message) -> tuple[datetime, str, str]:
        date = self.date.replace(second=0, microsecond=0)
        return (date, self.sender, self.body.replace("\n", "").replace(">", "").strip())

    def dict(self: Message) -> JsonDict:
        msg_dict = asdict(self)
        msg_dict["date"] = msg_dict["date"].isoformat()
        return msg_dict

    def dict_str(self: Message) -> str:
        return json.dumps(self.dict(), ensure_ascii=False)

    @staticmethod
    def from_dict(d: JsonDict) -> Message:
        """Reconstruct a Message from a `data.json` line (see `dict`)."""
        sticker = Sticker(**d["sticker"]) if d.get("sticker") else None
        # reactions serialise as [name, emoji] pairs (namedtuple -> JSON array)
        reactions = [Reaction(r[0], r[1]) for r in d.get("reactions", [])]
        attachments = [Attachment(**a) for a in d.get("attachments", [])]
        return Message(
            date=datetime.fromisoformat(d["date"]),
            sender=d["sender"],
            body=d["body"],
            quote=d.get("quote", ""),
            sticker=sticker,
            reactions=reactions,
            attachments=attachments,
            deleted=d.get("deleted", False),
            call=d.get("call", False),
            missed=d.get("missed", False),
            id=d.get("id", ""),
            disappearing=d.get("disappearing", False),
        )


Chats = dict[str, list[Message]]


@dataclass
class MergeMessage:
    date: datetime
    sender: str
    body: str

    def to_message(self: MergeMessage) -> Message:
        body = self.body

        p_reactions = re.compile(r"\n\(- (.*) -\)")
        m_reactions = re.findall(p_reactions, body)
        reactions = []
        if m_reactions:
            for r in m_reactions[0].split(", "):
                reac = r.split(":")
                if len(reac) < 2:
                    continue
                name, emoji = reac
                reactions.append(Reaction(name, emoji))
        body = re.sub(p_reactions, "", body)

        p_stickers = r"\n\(\( (.*) \)\)"
        stickers = re.findall(p_stickers, self.body)
        sticker = (
            Sticker(id="", packId="", packKey="", emoji=stickers[0])
            if stickers
            else None
        )
        body = re.sub(p_stickers, "", body)

        p_quote = re.compile(r"\n> (.*)$")
        m_quote = re.findall(p_quote, self.body)
        quote = ""
        if m_quote:
            quote = "".join(m_quote)
        body = re.sub(p_quote, "", body)

        # the path has no whitespace, but it may contain parentheses
        p_attachments = r"!{0,1}\[(.*?)\]\((\S*)\)"
        m_attachments = re.findall(p_attachments, self.body)
        attachments = []
        if m_attachments:
            attachments = [Attachment(name=g[0], path=g[1]) for g in m_attachments]
        body = re.sub(p_attachments, "", body)

        body = body.rstrip("\n")

        return Message(
            date=self.date,
            sender=self.sender,
            body=body,
            quote=quote,
            reactions=reactions,
            sticker=sticker,
            attachments=attachments,
        )
