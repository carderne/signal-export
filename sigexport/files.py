import base64
import hashlib
import hmac
import json
import os
import shutil
from datetime import datetime
from pathlib import Path

import filetype
from Crypto.Cipher import AES
from sqlcipher3 import dbapi2
from typer import colors, secho

from sigexport import models
from sigexport.logging import log

CIPHER_KEY_SIZE = 32
IV_SIZE = AES.block_size
MAC_KEY_SIZE = 32
MAC_SIZE = hashlib.sha256().digest_size


def _json_default(obj: object) -> str:
    """Fallback JSON serializer for values sqlite returns as bytes.

    Signal stores some sticker-pack columns (e.g. ``storageID`` and
    ``storageUnknownFields``) as BLOBs, which ``json.dumps`` cannot encode.
    Represent them as base64 so the sticker export succeeds instead of raising
    ``TypeError: Object of type bytes is not JSON serializable``.
    """
    if isinstance(obj, bytes):
        return base64.b64encode(obj).decode("ascii")
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def decrypt_attachment_data(att: dict[str, str], src_path: Path) -> bytes:
    """Decrypt a v2 (locally encrypted) attachment and return its plaintext,
    trimmed to the attachment's size.

    Code adapted from:
        https://github.com/tbvdm/sigtop
    """
    try:
        with open(src_path, "rb") as fp:
            data = fp.read()
    except Exception as e:
        raise ValueError(f"Failed to read file: {str(e)}")

    try:
        keys = base64.b64decode(att["localKey"])
    except KeyError:
        raise ValueError("No key in attachment")
    except Exception as e:
        raise ValueError(f"Cannot decode keys: {str(e)}")

    if len(keys) != CIPHER_KEY_SIZE + MAC_KEY_SIZE:
        raise ValueError("Invalid keys length")

    cipher_key = keys[:CIPHER_KEY_SIZE]
    mac_key = keys[CIPHER_KEY_SIZE:]

    if len(data) < IV_SIZE + MAC_SIZE:
        raise ValueError("Attachment data too short")

    iv = data[:IV_SIZE]
    their_mac = data[-MAC_SIZE:]
    data = data[IV_SIZE:-MAC_SIZE]

    if len(data) % AES.block_size != 0:
        raise ValueError("Invalid attachment data length")

    m = hmac.new(mac_key, iv + data, hashlib.sha256)
    our_mac = m.digest()

    if not hmac.compare_digest(our_mac, their_mac):
        raise ValueError("MAC mismatch")

    try:
        cipher = AES.new(cipher_key, AES.MODE_CBC, iv)
        decrypted_data = cipher.decrypt(data)
    except Exception as e:
        raise ValueError(f"Decryption failed: {str(e)}")

    if len(decrypted_data) < int(att["size"]):
        raise ValueError("Invalid attachment data length")

    return decrypted_data[: int(att["size"])]


def decrypt_attachment(
    att: dict[str, str], src_path: Path, dst_path: Path, detect_file_type: bool = False
) -> None:
    """Decrypt attachment and save to `dst_path`."""
    data_decrypted = decrypt_attachment_data(att, src_path)

    dst_path_str = str(dst_path)
    if detect_file_type:
        try:
            ext = filetype.guess_extension(data_decrypted)
        except TypeError:
            raise ValueError("Unsupported attachment file type")
        if ext is None:
            raise ValueError("Could not detect attachment file type")

        dst_path_str += "." + ext

    with open(dst_path_str, "wb") as fp:
        fp.write(data_decrypted)


def get_attachments_from_db(
    cursor: dbapi2.Cursor, message_id: str, edit_history_index: int = -1
) -> list[dict]:
    """Retrieve attachments from the message_attachments table
    for DB version >= 1360
    """
    query = """
    SELECT
        size,
        contentType,
        path,
        fileName,
        localKey,
        version,
        pending
    FROM message_attachments
    WHERE
        messageId = ?
        AND editHistoryIndex = ?
        AND attachmentType = 'attachment'
    ORDER BY orderInMessage
    """

    cursor.execute(query, (message_id, edit_history_index))
    attachments = []

    for row in cursor:
        att = {
            "size": row[0],
            "contentType": row[1],
            "path": row[2],
            "fileName": row[3],
            "localKey": row[4],
            "version": row[5] or 0,
            "pending": row[6],
        }
        attachments.append(att)

    return attachments


def set_media_timestamp(path: Path, ts_ms: int) -> None:
    """Set a file's modified/accessed time to the message timestamp (ms).

    Signal strips date metadata from media, so photo libraries fall back to the
    file's mtime; without this they'd all show the export date. Works for any
    file type, unlike writing EXIF.
    """
    if ts_ms <= 0:
        return
    ts = ts_ms / 1000
    try:
        os.utime(path, (ts, ts))
    except OSError as e:
        log(f"\t\tCouldn't set timestamp on {path}: {e}")


def copy_attachments(
    src: Path,
    dest: Path,
    convos: models.Convos,
    contacts: models.Contacts,
    cursor: dbapi2.Cursor,
    set_timestamps: bool = True,
) -> None:
    """Copy attachments and reorganise in destination directory.

    When `set_timestamps` is set (the default), each written file's mtime is
    set to the message's timestamp (see `set_media_timestamp`).
    """
    src_root = Path(src) / "attachments.noindex"
    dest = Path(dest)

    cursor.execute("PRAGMA user_version")
    for row in cursor:
        db_version = row[0]

    for key, messages in convos.items():
        name = contacts[key].name
        log(f"\tCopying attachments for: {name}")
        # some contact names are None
        if not name:
            name = "None"
        dst_root = dest / name / "media"
        dst_root.mkdir(exist_ok=True, parents=True)
        for msg in messages:
            if cursor.connection and db_version and db_version >= 1360:
                # Get attachments from database table
                attachments = get_attachments_from_db(cursor, msg.id)
                msg.attachments = attachments
            elif not hasattr(msg, "attachments") or msg.attachments is None:
                msg.attachments = []

            if msg.attachments:
                attachments = msg.attachments
                date = (
                    datetime.fromtimestamp(msg.get_ts() / 1000)
                    .isoformat(timespec="milliseconds")
                    .replace(":", "-")
                )
                for i, att in enumerate(attachments):
                    # Account for no fileName key
                    file_name = str(att["fileName"]) if "fileName" in att else "None"
                    # Limit file_name to 200 characters to account for 255-character file name limit on most platforms
                    overlength = len(file_name) > 200
                    if overlength:
                        file_name = file_name[:200]

                    # Sometimes the key is there but it is None, needs extension
                    if "." not in file_name or overlength:
                        content_type = att.get("contentType", "").split("/")
                        if len(content_type) > 1:
                            ext = content_type[1]
                        else:
                            ext = content_type[0]
                        file_name += "." + ext
                    att["fileName"] = (
                        f"{date}_{i:02}_{file_name}".replace(" ", "_")
                        .replace("/", "-")
                        .replace(",", "")
                        .replace(":", "-")
                        .replace("|", "-")
                        .replace("*", "_")
                        .replace("\\", "-")
                        .replace("<", "_")
                        .replace(">", "_")
                        .replace('"', "_")
                        .replace("?", "_")
                    )
                    # account for erroneous backslash in path
                    try:
                        att_path = str(att["path"]).replace("\\", "/")
                    except KeyError:
                        log(f"\t\tBroken attachment:\t{name}")
                        continue
                    src_path = src_root / att_path
                    dst_path = dst_root / att["fileName"]
                    wrote = False
                    if int(att.get("version", 0)) >= 2:
                        try:
                            decrypt_attachment(att, src_path, dst_path)
                            wrote = True
                        except ValueError as e:
                            secho(
                                f"Failed to decrypt {src_path} error {e}, skipping",
                                fg=colors.MAGENTA,
                            )
                    else:
                        try:
                            shutil.copy2(src_path, dst_path)
                            wrote = True
                        except FileNotFoundError:
                            secho(
                                f"No file to copy at {src_path}, skipping!",
                                fg=colors.MAGENTA,
                            )
                        except OSError as exc:
                            secho(
                                f"Error copying file {src_path}, skipping!\n{exc}",
                                fg=colors.MAGENTA,
                            )
                    if wrote and set_timestamps:
                        set_media_timestamp(dst_path, msg.get_ts())
            else:
                msg.attachments = []


def merge_attachments(media_new: Path, media_old: Path) -> None:
    """Merge new and old attachments directories."""
    for f in media_old.iterdir():
        if f.is_file():
            try:
                shutil.copy2(f, media_new)
            except shutil.SameFileError:
                log(
                    f"Skipped file {f} as duplicate found in new export directory!",
                    fg=colors.RED,
                )


def copy_stickers(
    cursor: dbapi2.Cursor,
    src: Path,
    dest: Path,
) -> None:
    src_root = Path(src) / "stickers.noindex"
    dst_root = Path(dest) / "exported_stickers"
    dst_root.mkdir(exist_ok=True, parents=True)

    query = """
    SELECT * FROM sticker_packs;
    """

    cursor.execute(query)
    sticker_packs = {}

    for row in cursor:
        sticker_packs[row[0]] = {
            "id": row[0],
            "key": row[1],
            "author": row[2],
            "coverStickerId": row[3],
            "createdAt": row[4],
            "downloadAttempts": row[5],
            "installedAt": row[6],
            "lastUsed": row[7],
            "status": row[8],
            "stickerCount": row[9],
            "title": row[10],
            "attemptedStatus": row[11],
            "position": row[12],
            "storageID": row[13],
            "storageVersion": row[14],
            "storageUnknownFields": row[15],
            "storageNeedsSync": row[16],
            "stickers": [],
        }

    for pack_id in sticker_packs:
        query = """
        SELECT
            *
        FROM stickers
        WHERE
            packId=?
        ORDER BY id
        """

        cursor.execute(query, (pack_id,))

        pck_path = dst_root / pack_id
        pck_path.mkdir(exist_ok=True, parents=True)

        for row in cursor:
            sticker = {
                "id": row[0],
                "packId": row[1],
                "emoji": row[2],
                "height": row[3],
                "isCoverOnly": row[4],
                "lastUsed": row[5],
                "path": row[6],
                "width": row[7],
                "version": row[8],
                "localKey": row[9],
                "size": row[10],
            }

            try:
                sticker_path = str(sticker["path"]).replace("\\", "/")
            except KeyError:
                log(f"\t\tBroken sticker:\t{sticker}")
                continue

            src_path = src_root / sticker_path
            dst_path = pck_path / str(sticker["id"])
            try:
                decrypt_attachment(sticker, src_path, dst_path, True)
            except ValueError as e:
                # a sticker whose file isn't on disk (e.g. not downloaded)
                # shouldn't abort the whole export; skip it, as copy_attachments
                # already does for attachments
                secho(
                    f"Failed to export sticker {src_path}: {e}, skipping",
                    fg=colors.MAGENTA,
                )
                continue

            sticker_packs[pack_id]["stickers"].append(sticker)
        js_path = pck_path / "data.json"
        js_f = js_path.open("a", encoding="utf-8")
        js_str = json.dumps(sticker_packs[pack_id], default=_json_default)
        if js_f:
            print(js_str, file=js_f)


def check_stickers_existence(
    convos: models.Convos,
    contacts: models.Contacts,
    dest: Path,
) -> None:
    for key, messages in convos.items():
        name = contacts[key].name
        # some contact names are None
        if not name:
            name = "None"

        for msg in messages:
            if msg.sticker:
                m_sticker = models.Sticker(
                    str(msg.sticker["stickerId"]),
                    msg.sticker["packId"],
                    msg.sticker["packKey"],
                    msg.sticker.get("emoji", ""),
                )
                if m_sticker.get_path(dest):
                    msg.sticker["extension"] = m_sticker.extension
                else:
                    date = datetime.fromtimestamp(msg.get_ts() / 1000).isoformat(
                        timespec="milliseconds"
                    )
                    secho(
                        f"Not found: sticker {m_sticker.id} from pack '{m_sticker.packId}' used in conversation '{name}' at {date}, skipping",
                        fg=colors.MAGENTA,
                    )
                    msg.sticker["extension"] = None
