"""The import graph has no runtime cycles and no reverse dependencies, deferred imports included."""

from scripts.maintenance import python_dependencies


def test_repository_passes_the_dependency_check(capsys):
    failed = python_dependencies.main(["--tests", "--check"])
    assert not failed, capsys.readouterr().out


def test_a_deferred_import_cycle_is_reported(tmp_path, capsys):
    package = tmp_path / "backend"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "first.py").write_text("from backend import second\n")
    (package / "second.py").write_text("def load():\n    from backend import first\n")
    assert python_dependencies.main(["--root", str(tmp_path), "--check"])
    assert "backend.first, backend.second" in capsys.readouterr().out
