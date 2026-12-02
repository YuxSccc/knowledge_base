from unittest.mock import Mock

import pytest

from personal_kb import cli
from personal_kb.app import KnowledgeBaseApp


COMMANDS = [("delete-item", "delete_item"), ("delete-note", "delete_note"), ("index-delete", "index_delete")]


@pytest.mark.parametrize(("command", "method"), COMMANDS)
def test_cli_requires_exactly_one_delete_scope(command, method, monkeypatch):
    app = Mock()
    factory = Mock(return_value=app)
    monkeypatch.setattr(cli, "KnowledgeBaseApp", factory)
    for arguments in ([], ["item_one", "--all"]):
        with pytest.raises(SystemExit) as error:
            cli.main([command, *arguments])
        assert error.value.code == 2
    factory.assert_not_called()

    operation = getattr(app, method)
    operation.return_value = {}
    assert cli.main([command, "item_one"]) == 0
    operation.assert_called_with("item_one", delete_all=False)
    assert cli.main([command, "--all"]) == 0
    operation.assert_called_with(None, delete_all=True)


@pytest.mark.parametrize(("command", "method"), COMMANDS)
def test_application_rejects_ambiguous_delete_before_resolving_items(command, method, tmp_path):
    app = KnowledgeBaseApp(tmp_path)
    app._resolve_items = Mock(side_effect=AssertionError("unscoped deletion"))
    app._es_index_service = Mock()
    operation = getattr(app, method)
    with pytest.raises(ValueError, match="target"):
        operation()
    with pytest.raises(ValueError, match="target"):
        operation(" ")
    with pytest.raises(ValueError, match="target"):
        operation("item_one", delete_all=True)
    app._es_index_service.delete_items.assert_not_called()
