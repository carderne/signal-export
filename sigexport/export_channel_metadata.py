"""Export logic for channel metadata"""

import csv
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from sigexport.models import Contact, Contacts


def export_channel_metadata(
    dest: Path,
    contacts: Contacts,
    owner: Contact | None,
    include_chats: list[str] | None = None,
    real_names: dict[str, str | None] | None = None,
) -> None:
    """for each channel, write two files containing information about that group's membership:
    "meta.json": a JSON object with member information
    "members.csv": a flattened table of the info in meta.json, with one row per group member

    Folders use each contact's ``name`` (the export's folder name), while the
    names written inside the files come from ``real_names`` (contact id to the
    name as shown in Signal), falling back to ``name`` where there is none.
    """

    owner_name = owner.profile_name if owner else None
    owner_service_id = owner.serviceId if owner else None

    def label(contact: Contact) -> str | None:
        return (real_names or {}).get(contact.id) or contact.name

    contacts_by_serviceId = {c.serviceId: c for c in contacts.values()}
    all_groups = [g for g in contacts.values() if g.is_group]
    for key, c in contacts.items():
        name = c.name or c.id
        if not c.is_group:
            continue
        if include_chats is not None and c.name not in include_chats:
            continue
        # ensure that the output folder for this channel exists
        os.makedirs(dest / name, exist_ok=True)
        members = [contacts_by_serviceId[m] for m in c.members] if c.members else []
        member_entries: list[dict[str, Any]] = [
            {
                "name": label(member),
                "display_name": member.profile_name,
                "number": member.number,
                "other_groups": [
                    label(g)
                    for g in all_groups
                    # if the other group has this member too
                    if member.serviceId in (g.members or [])
                    # but not if we're looking at the current group
                    if key != g.id
                    # redact the owner's group memberships
                    and member.serviceId != owner_service_id
                ],
            }
            for member in members
        ]
        group_meta: dict[str, Any] = {
            "name": label(c) or name,
            "exported_by": owner_name,
            "exported_on": datetime.now().isoformat(),
            "members": member_entries,
        }
        flat_meta = [
            {
                "group_name": group_meta["name"],
                "exported_by": group_meta["exported_by"],
                "exported_on": group_meta["exported_on"],
                "num_shared_groups": len(m["other_groups"]),
                **m,
            }
            for m in member_entries
        ]

        members_json_path = dest / name / "meta.json"
        with open(members_json_path, "w", encoding="utf-8") as members_json:
            json.dump(group_meta, members_json, ensure_ascii=False, indent=2)

        members_csv_path = dest / name / "members.csv"
        if len(flat_meta) > 0:
            with open(members_csv_path, "w", encoding="utf-8") as members_csv:
                writer = csv.DictWriter(members_csv, fieldnames=flat_meta[0].keys())
                writer.writeheader()
                writer.writerows(flat_meta)
