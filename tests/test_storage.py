from pathlib import Path

import pytest

from personal_kb.storage import rel_path


def test_rel_path_uses_logical_data_path_when_data_is_symlinked(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    data_target = tmp_path / "large-disk" / "data"
    asset = data_target / "items" / "item_123" / "raw" / "video.mp4"
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"video")
    (root / "data").symlink_to(data_target, target_is_directory=True)

    assert rel_path(root, asset) == "data/items/item_123/raw/video.mp4"


def test_rel_path_rejects_file_outside_root_and_managed_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"video")

    with pytest.raises(ValueError, match="not inside"):
        rel_path(root, outside)
