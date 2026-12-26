"""maintenance/dev_venv.py never builds in, or writes to, the production checkout or its venv."""

from scripts.maintenance import dev_venv


def test_refuses_the_production_checkout(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(dev_venv, "ROOT", tmp_path)
    monkeypatch.setattr(dev_venv, "production", lambda: tmp_path)
    assert dev_venv.main([]) == 2
    assert "production checkout" in capsys.readouterr().err
    assert not (tmp_path / ".venv").exists()


def test_refuses_to_replace_a_venv_symlink_without_asking(
    monkeypatch, tmp_path, capsys
):
    target = tmp_path / "prod-venv"
    target.mkdir()
    (tmp_path / "wt").mkdir()
    (tmp_path / "wt" / ".venv").symlink_to(target)
    monkeypatch.setattr(dev_venv, "ROOT", tmp_path / "wt")
    monkeypatch.setattr(dev_venv, "production", lambda: tmp_path / "prod")
    assert dev_venv.main([]) == 2
    assert "--replace-link" in capsys.readouterr().err
    assert (tmp_path / "wt" / ".venv").is_symlink() and target.exists()


def test_check_reports_without_changes(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(dev_venv, "ROOT", tmp_path)
    monkeypatch.setattr(dev_venv, "production", lambda: None)
    assert dev_venv.main(["--check"]) == 0
    assert ".venv    missing" in capsys.readouterr().out


def test_refuses_to_reuse_environment_with_system_packages(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(dev_venv, "ROOT", tmp_path)
    monkeypatch.setattr(dev_venv, "production", lambda: None)
    venv = tmp_path / ".venv"
    venv.mkdir()
    cfg = venv / "pyvenv.cfg"
    cfg.write_text("include-system-site-packages = true\n")
    assert dev_venv.main([]) == 2
    assert "move the old .venv aside" in capsys.readouterr().err
    assert cfg.exists()
