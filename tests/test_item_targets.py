"""Background stages pass IDs. Only an explicit path should expand into a directory."""

from unittest.mock import Mock

import pytest

from personal_kb.app import KnowledgeBaseApp


@pytest.fixture
def colliding_directory(tmp_path):
    kb = KnowledgeBaseApp(tmp_path)
    try:
        doc = tmp_path / "item_report.txt"
        doc.write_text("first report", encoding="utf-8")
        selected = kb.add(str(doc))[0]["item_id"]
        folder = tmp_path / selected
        folder.mkdir()
        second = folder / "other.txt"
        second.write_text("unrelated report", encoding="utf-8")
        unrelated = kb.add(str(second))[0]["item_id"]
        yield kb, selected, unrelated
    finally:
        kb.db.close()


def test_resolved_item_never_probes_or_expands_a_same_named_directory(colliding_directory):
    kb, selected, unrelated = colliding_directory
    assert [row["item_id"] for row in kb._resolve_items("./" + selected)] == [unrelated]
    assert [row["item_id"] for row in kb._resolve_items("item_report.txt")] == [selected]
    kb._resolve_existing_local_path = Mock(side_effect=AssertionError("unexpected path resolution"))
    assert [row["item_id"] for row in kb.extract(selected)] == [selected]


def test_missing_id_cannot_start_an_import_or_normalize_an_unrelated_item(colliding_directory):
    kb, selected, _ = colliding_directory
    kb.db.delete_items([selected])
    kb.normalizer.normalize_items = Mock(return_value=[])
    kb.add = Mock()
    with pytest.raises(ValueError, match="no ingested items"):
        kb.normalize(selected)
    kb.normalizer.normalize_items.assert_not_called()
    kb.add.assert_not_called()
    with pytest.raises(ValueError, match="no ingested items"):
        kb.normalize("item_0000000000000000")
    kb.add.assert_not_called()
