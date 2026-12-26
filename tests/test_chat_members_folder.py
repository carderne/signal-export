import csv
import json
from dataclasses import replace
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from sigexport import data, main, models


def group(cid: str, name: str) -> models.Contact:
    return models.Contact(
        id=cid,
        serviceId=f"sid-{cid}",
        name=name,
        number="",
        profile_name="",
        is_group=True,
        members=[],
    )


BRIDGERTON = group("g1", "Bridgerton Hoes")
BOOK_CLUB = group("g2", "Book Club")


def run_main(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    groups: list[models.Contact],
    dest_name: str,
    extra: list[str],
    people: list[models.Contact] | None = None,
    owner: models.Contact | None = None,
) -> Path:
    """Run main() with the Signal DB layer stubbed out, returning the dest path."""
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "config.json").write_text(json.dumps({}))
    convos: models.Convos = {g.id: [] for g in groups}
    monkeypatch.setattr(data, "get_signal_database", lambda *a, **k: None)
    contacts = {c.id: replace(c) for c in [*groups, *(people or [])]}
    # like fetch_data, the owner is the same object as its entry in contacts
    me = contacts[owner.id] if owner else None
    monkeypatch.setattr(data, "fetch_data", lambda *a, **k: (convos, contacts, me))

    dest = tmp_path / dest_name
    app = typer.Typer()
    app.command()(main.main)
    result = CliRunner().invoke(
        app,
        [
            str(dest),
            "--source",
            str(source),
            "--no-stickers",
            "--no-attachments",
            *extra,
        ],
    )
    assert result.exit_code == 0, result.output
    return dest


def test_chat_members_uses_same_folder_as_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """--chat-members must write into the same folders as a normal export, so
    running both against one destination doesn't give two folders per chat."""
    dest = run_main(monkeypatch, tmp_path, [BRIDGERTON], "export", [])
    normal = sorted(p.name for p in dest.iterdir() if p.is_dir() and p.name != "media")

    dest = run_main(monkeypatch, tmp_path, [BRIDGERTON], "members", ["--chat-members"])
    members = sorted(p.name for p in dest.iterdir() if (p / "meta.json").exists())

    assert members == normal


def test_chat_members_chats_filter_matches_original_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """--chats takes the name as shown in Signal, not the folder name."""
    dest = run_main(
        monkeypatch,
        tmp_path,
        [BRIDGERTON, BOOK_CLUB],
        "members",
        ["--chat-members", "--chats", "Bridgerton Hoes"],
    )
    members = sorted(p.name for p in dest.iterdir() if (p / "meta.json").exists())

    assert members == ["BridgertonHoes"]


def person(cid: str, name: str | None) -> models.Contact:
    return models.Contact(
        id=cid,
        serviceId=f"sid-{cid}",
        name=name,
        number=f"+{cid}",
        profile_name=name or "",
        is_group=False,
        members=None,
    )


ME = person("1", None)
ALICE = person("2", "Alice Smith")
NO_NAME = person("3", None)


def read_meta(folder: Path) -> tuple[dict, list[dict[str, str]]]:
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    with (folder / "members.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return meta, rows


def test_chat_members_files_use_signal_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Folders keep the sanitized names, but meta.json and members.csv hold the
    names as shown in Signal: the group name, member names and other_groups."""
    groups = [
        replace(BRIDGERTON, members=["sid-1", "sid-2"]),
        replace(BOOK_CLUB, members=["sid-2"]),
    ]
    dest = run_main(
        monkeypatch,
        tmp_path,
        groups,
        "members",
        ["--chat-members"],
        people=[ME, ALICE],
        owner=ME,
    )

    assert sorted(p.name for p in dest.iterdir()) == ["BookClub", "BridgertonHoes"]
    meta, rows = read_meta(dest / "BridgertonHoes")

    assert meta["name"] == "Bridgerton Hoes"
    assert [m["name"] for m in meta["members"]] == ["Note to Self", "Alice Smith"]
    assert [m["other_groups"] for m in meta["members"]] == [[], ["Book Club"]]
    assert {r["group_name"] for r in rows} == {"Bridgerton Hoes"}
    assert [r["name"] for r in rows] == ["Note to Self", "Alice Smith"]
    assert [r["other_groups"] for r in rows] == ["[]", "['Book Club']"]


def test_chat_members_nameless_contact_falls_back_to_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A contact without a Signal name is written under its export name."""
    groups = [replace(BRIDGERTON, members=["sid-2", "sid-3"])]
    dest = run_main(
        monkeypatch,
        tmp_path,
        groups,
        "members",
        ["--chat-members"],
        people=[ALICE, NO_NAME],
    )

    meta, rows = read_meta(dest / "BridgertonHoes")

    assert [m["name"] for m in meta["members"]] == ["Alice Smith", "None"]
    assert [r["name"] for r in rows] == ["Alice Smith", "None"]
