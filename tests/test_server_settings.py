from __future__ import annotations

from personal_kb.config import Settings
from personal_kb.server_settings import SETTINGS_CATALOG, settings_catalog_keys


def test_settings_catalog_keys_are_unique() -> None:
    keys = [str(row["key"]) for row in SETTINGS_CATALOG]

    assert len(keys) == len(set(keys))
    assert settings_catalog_keys() == set(keys)


def test_settings_catalog_attrs_exist_on_settings() -> None:
    settings_fields = set(Settings.__dataclass_fields__)

    for row in SETTINGS_CATALOG:
        attr = row.get("settings_attr")
        if attr:
            assert attr in settings_fields, row["key"]


def test_legacy_es_config_is_not_an_editable_runtime_setting():
    assert not any(key.startswith("KB_ES_") for key in settings_catalog_keys())
