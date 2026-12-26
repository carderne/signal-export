"""Extract data from Signal DB."""

import json
from datetime import datetime
from pathlib import Path

from sqlcipher3 import dbapi2
from typer import Exit, colors, secho

from sigexport import crypto, files, models, utils
from sigexport.logging import log


def _call_history(json_loaded: dict, call_directions: dict[str, dict]) -> dict | None:
    """Build a call_history dict by combining legacy JSON and callsHistory data."""
    legacy = json_loaded.get("call_history") or json_loaded.get("callHistoryDetails")
    call_row = None

    call_id = json_loaded.get("callId")
    if call_id is not None:
        call_row = call_directions.get(str(call_id))

    # Merge when both are available so modern direction/status from callsHistory wins
    if isinstance(legacy, dict) and isinstance(call_row, dict):
        return {**legacy, **call_row}
    if isinstance(call_row, dict):
        return call_row
    if isinstance(legacy, dict):
        return legacy

    return None


def _load_call_directions(c: dbapi2.Cursor) -> dict[str, dict]:
    """Load call info from callsHistory table (if present in this Signal schema)."""
    call_directions: dict[str, dict] = {}
    try:
        c.execute(
            "SELECT callId, direction, status, type, timestamp, endedTimestamp FROM callsHistory"
        )
        for row in c.fetchall():
            call_directions[str(row[0])] = {
                "direction": row[1],
                "status": row[2],
                "callType": row[3],
                "timestamp": row[4],
                "endedTimestamp": row[5],
            }
    except dbapi2.OperationalError as e:
        err = str(e).lower()
        if "no such table" in err and "callshistory" in err:
            log("\tcallsHistory table not found; using legacy call metadata only")
        else:
            secho(f"Failed to query callsHistory table: {e}", fg=colors.RED)
            raise Exit(1) from e
    except Exception as e:
        secho(f"Unexpected error while querying callsHistory table: {e}", fg=colors.RED)
        raise Exit(1) from e

    return call_directions


def _load_long_message_texts(source_dir: Path, c: dbapi2.Cursor) -> dict[str, str]:
    """Full text of long messages, by message id.

    Signal Desktop keeps only the first ~2 KB of a long message in `body`; the
    whole text is stored as a 'long-message' attachment, which newer databases
    keep in the message_attachments table.
    """
    c.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'message_attachments'"
    )
    if c.fetchone() is None:
        return {}
    c.execute(
        """SELECT messageId, path, localKey, size, version
        FROM message_attachments
        WHERE attachmentType = 'long-message' AND editHistoryIndex = -1"""
    )
    root = source_dir / "attachments.noindex"
    texts: dict[str, str] = {}
    for message_id, path, local_key, size, version in c.fetchall():
        if not path:
            continue
        src_path = root / str(path).replace("\\", "/")
        try:
            if int(version or 0) >= 2:
                text = files.decrypt_attachment_data(
                    {"localKey": local_key, "size": size}, src_path
                )
            else:
                text = src_path.read_bytes()
        except (OSError, ValueError) as e:
            log(f"\tLong message text unreadable for {message_id}: {e}")
            continue
        texts[message_id] = text.decode("utf-8", errors="replace")
    return texts


def fetch_data(
    source_dir: Path,
    c: dbapi2.Cursor,
    chats: str,
    include_empty: bool,
    include_disappearing: bool,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    nicknames: bool = False,
) -> tuple[models.Convos, models.Contacts, models.Contact | None]:
    """Load SQLite data into dicts.
    :returns: a tuple of:
        all conversations,
        all contacts,
        the contact object of the db owner
    """
    db_file = source_dir / "sql" / "db.sqlite"

    log(f"Fetching data from {db_file}\n")
    contacts: models.Contacts = {}
    convos: models.Convos = {}
    chats_list = chats.split(",") if len(chats) > 0 else []

    call_directions = _load_call_directions(c)

    query = "SELECT type, id, serviceId, e164, name, profileName, members, json FROM conversations"
    c.execute(query)
    nickname_count = 0
    for result in c:
        log(f"\tLoading SQL results for: {result[4]}, aka {result[5]}")
        members = []
        if result[6]:
            members = result[6].split(" ")
        is_group = result[0] == "group"
        cid = result[1]

        # Nicknames live in the conversation JSON, not a dedicated column.
        nickname = None
        if nicknames and result[7]:
            try:
                conv_json = json.loads(result[7])
            except (TypeError, ValueError):
                conv_json = {}
            nickname = utils.format_nickname(
                conv_json.get("nicknameGivenName"),
                conv_json.get("nicknameFamilyName"),
            )
            if nickname:
                nickname_count += 1

        contact = models.Contact(
            id=cid,
            serviceId=result[2],
            name=utils.display_name(result[4], result[5], nickname),
            number=result[3],
            profile_name=result[5],
            members=members,
            is_group=is_group,
        )
        contacts[cid] = contact

        match_names = [result[4], result[5], nickname]
        if not chats or any(n and n in chats_list for n in match_names):
            convos[cid] = []

    if nicknames and nickname_count == 0:
        secho(
            "Note: --nicknames was set but no nicknames were found in this Signal DB.",
            fg=colors.YELLOW,
        )

    # Check which columns exist (older DB schemas may be missing some)
    c.execute("PRAGMA table_info(messages)")
    msg_cols = {row[1] for row in c.fetchall()}

    def col(name: str) -> str:
        return name if name in msg_cols else f"NULL AS {name}"

    # Add date range filtering to the query if provided
    where_clause = ""

    if start_date or end_date:
        where_clause += "WHERE "

        if start_date:
            start_ms = int(start_date.timestamp() * 1000)
            where_clause += f"sent_at >= {start_ms}"

        if start_date and end_date:
            where_clause += " AND "

        if end_date:
            end_ms = int(end_date.timestamp() * 1000)
            where_clause += f"sent_at <= {end_ms}"

    query = f"""SELECT
        conversationId,
        type,
        json,
        id,
        body,
        {col("sourceServiceId")},
        {col("timestamp")},
        sent_at,
        {col("serverTimestamp")},
        {col("hasAttachments")},
        {col("readStatus")},
        {col("seenStatus")},
        {col("expireTimer")}
    FROM messages
    {where_clause}
    ORDER BY sent_at
    """  # noqa: S608

    c.execute(query)
    for result in c:
        cid = result[0]
        _type = result[1]
        jsonLoaded = json.loads(result[2])
        if cid and cid in convos:
            if _type in ["keychange", "profile-change", None]:
                continue
            expireTimer = result[12]
            if expireTimer and not include_disappearing:
                continue
            con = models.RawMessage(
                conversation_id=cid,
                id=result[3],
                type=_type,
                body=result[4],
                source=result[5],
                timestamp=result[6],
                sent_at=result[7],
                server_timestamp=result[8],
                has_attachments=result[9],
                attachments=jsonLoaded.get("attachments", []),
                read_status=result[10],
                seen_status=result[11],
                call_history=_call_history(jsonLoaded, call_directions),
                reactions=jsonLoaded.get("reactions", []),
                sticker=jsonLoaded.get("sticker"),
                quote=jsonLoaded.get("quote"),
                deleted=bool(jsonLoaded.get("deletedForEveryone")),
                has_visual_media=bool(jsonLoaded.get("hasVisualMediaAttachments")),
                edits=jsonLoaded.get("editHistory") or [],
            )

            convos[cid].append(con)

    long_texts = _load_long_message_texts(source_dir, c)
    for messages in convos.values():
        for msg in messages:
            if msg.id in long_texts:
                msg.body = long_texts[msg.id]

    if not include_empty:
        convos = {key: val for key, val in convos.items() if len(val) > 0}

    owner_row = c.execute("select ourServiceId from sessions").fetchone()
    owner_id = owner_row[0] if owner_row is not None else None
    contact_by_service_id: models.Contacts = {c.serviceId: c for c in contacts.values()}
    owner_contact = contact_by_service_id.get(owner_id) if owner_id else None

    return convos, contacts, owner_contact


def get_signal_database(
    src: Path,
    password: str | None,
    key: str | None,
) -> dbapi2.Cursor:
    db_file = src / "sql" / "db.sqlite"

    if key is None:
        try:
            key = crypto.get_key(src, password)
        except Exception as e:
            secho(f"Failed to decrypt Signal password: {e}", fg=colors.RED)
            raise Exit(1)

    db = dbapi2.connect(str(db_file))
    c = db.cursor()
    # param binding doesn't work for pragmas, so use a direct string concat
    c.execute(f"PRAGMA KEY = \"x'{key}'\"")
    c.execute("PRAGMA cipher_page_size = 4096")
    c.execute("PRAGMA kdf_iter = 64000")
    c.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA512")
    c.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")

    return c
