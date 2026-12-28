from pathlib import Path

import pytest

from heldfixed_loop.saved import write_text


@pytest.mark.parametrize("kind", ["file", "symlink", "hardlink"])
def test_writing_leaves_existing_temporary_names_untouched(tmp_path, kind):
    target = tmp_path / "ledger.jsonl"
    neighbor = tmp_path / "unrelated"
    neighbor.write_text("unchanged", encoding="utf-8")
    existing = tmp_path / "ledger.jsonl.tmp"
    if kind == "file":
        existing.write_text("unchanged", encoding="utf-8")
    elif kind == "symlink":
        existing.symlink_to(neighbor)
    else:
        existing.hardlink_to(neighbor)

    write_text(target, "résumé \ud83d")

    assert target.read_text("utf-8") == "résumé \\ud83d"
    assert not target.is_symlink()
    assert neighbor.read_text("utf-8") == "unchanged"
    assert existing.read_text("utf-8") == "unchanged"


def test_a_saved_file_is_as_readable_as_any_new_file(tmp_path):
    """An improver may run as another user or in a container, and it must read its task."""
    (tmp_path / "plain").write_text("text", encoding="utf-8")
    write_text(tmp_path / "TASK.md", "text")
    assert (tmp_path / "TASK.md").stat().st_mode == (tmp_path / "plain").stat().st_mode


def test_failed_replace_preserves_previous_file_and_cleans_up(tmp_path, monkeypatch):
    target = tmp_path / "ledger.jsonl"
    target.write_text("previous", encoding="utf-8")

    def fail(source, destination):
        assert source.parent == destination.parent
        assert source.read_text("utf-8") == "updated"
        raise OSError("replacement failed")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="replacement failed"):
        write_text(target, "updated")
    assert target.read_text("utf-8") == "previous"
    assert list(tmp_path.iterdir()) == [target]
