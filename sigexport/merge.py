import datetime
import io
import re
import shutil
from pathlib import Path

from sigexport import files, models, utils
from sigexport.logging import log


def lines_to_msgs(lines: list[str]) -> list[models.MergeMessage]:
    """Extract messages from lines of Markdown."""
    p = re.compile(r"^\[(\d{4}-\d{2}-\d{2},? \d{2}:\d{2}(?::\d{2})?)] (.*?): ?(.*\n)")
    msgs: list[models.MergeMessage] = []
    for li in lines:
        m = p.match(li)
        if m:
            date_str, sender, body = m.groups()
            date = utils.parse_datetime(date_str)
            msg = models.MergeMessage(date=date, sender=sender, body=body)
            msgs.append(msg)
        else:
            msgs[-1].body += li
    return msgs


def exported_comp(msg: models.Message) -> tuple[datetime.datetime, str, str]:
    """Comparison key of a new message as it reads back from an exported Markdown."""
    lines = io.StringIO(msg.to_md(), newline=None).readlines()
    try:
        return lines_to_msgs(lines)[0].to_message().comp()
    except (IndexError, ValueError):  # doesn't parse back
        return msg.comp()


def old_key(msg: models.Message) -> tuple[object, ...]:
    """Key for dropping repeats within the old export.

    Photos and stickers sent in the same minute have the same (empty) body, so
    `comp()` alone can't tell them apart. Each merge adds a "./" to the paths.
    """
    return (msg.comp(), tuple(Path(att.path) for att in msg.attachments))


def merge_chat(new: list[models.Message], path_old: Path) -> list[models.Message]:
    """Merge new and old chat markdowns."""
    with path_old.open(encoding="utf-8") as f:
        old_raw = f.readlines()

    old = lines_to_msgs(old_raw)
    old_msgs = [o.to_message() for o in old]

    try:
        a = old_raw[0][:30]
        b = old_raw[-1][:30]
        c = new[0].to_md()[:30]
        d = new[-1].to_md()[:30]
        log(f"\t\tFirst line old:\t{a}")
        log(f"\t\tLast line old:\t{b}")
        log(f"\t\tFirst line new:\t{c}")
        log(f"\t\tLast line new:\t{d}")
    except IndexError:
        log("\t\tNo new messages for this conversation")

    # get rid of old messages that are also in the new ones
    # Markdown doesn't round-trip (e.g. quotes end up in the body), so also compare
    # with how the new messages would read back.
    seen = {m.comp() for m in new} | {exported_comp(m) for m in new}
    old_only = {old_key(m): m for m in old_msgs if m.comp() not in seen}
    merged = [*old_only.values(), *new]

    def get_date(val: models.Message) -> datetime.datetime:
        return val.date

    merged.sort(key=get_date)

    return merged


def merge_with_old(
    chat_dict: models.Chats, contacts: models.Contacts, dest: Path, old: Path
) -> models.Chats:
    """Main function for merging new and old."""
    new_chat_dict = chat_dict.copy()
    for key, msgs in chat_dict.items():
        name = contacts[key].name
        # some contact names are None
        if not name:
            name = "None"
        dir_old = old / name
        if dir_old.is_dir():
            log(f"\tMerging {name}")
            dir_new = dest / name
            if dir_new.is_dir():
                files.merge_attachments(dir_new / "media", dir_old / "media")
                try:
                    path_old = dir_old / "chat.md"
                    msgs_new = merge_chat(msgs, path_old)
                    new_chat_dict[key] = msgs_new
                except FileNotFoundError:
                    try:
                        path_old = dir_old / "index.md"  # old name
                        msgs_new = merge_chat(msgs, path_old)
                        new_chat_dict[key] = msgs_new
                    except FileNotFoundError:
                        log(f"\tNo old for {name}")
            else:
                shutil.copytree(dir_old, dir_new)
    return new_chat_dict
