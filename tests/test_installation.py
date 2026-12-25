from pathlib import Path

from packaging.requirements import Requirement

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib


ROOT = Path(__file__).resolve().parents[1]


def test_web_upload_parser_is_a_runtime_dependency() -> None:
    with (ROOT / "pyproject.toml").open("rb") as stream:
        dependencies = tomllib.load(stream)["project"]["dependencies"]
    assert "python-multipart" in {Requirement(dep).name for dep in dependencies}


def test_required_checks_detect_missing_upload_parser(monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT))
    from scripts import check_environment

    def probe(name, module, *, required=True):
        return check_environment.CheckResult(name, module != "python_multipart", module, required)

    monkeypatch.setattr(check_environment, "check_python_package", probe)
    checks = check_environment.collect_checks(include_optional=False)
    assert any(c.name == "python-multipart" and c.required and not c.ok for c in checks)
