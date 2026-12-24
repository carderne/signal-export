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
) -> Path:
    """Run main() with the Signal DB layer stubbed out, returning the dest path."""
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "config.json").write_text(json.dumps({}))
    convos: models.Convos = {g.id: [] for g in groups}
    monkeypatch.setattr(data, "get_signal_database", lambda *a, **k: None)
    monkeypatch.setattr(
        data,
        "fetch_data",
        lambda *a, **k: (convos, {g.id: replace(g) for g in groups}, None),
    )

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
