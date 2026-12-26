import json
import os

import pytest

from backend.common import app_settings, data_providers, sealed


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()
    for name in [
        n
        for n in os.environ
        if n in app_settings.registry() or n.startswith(app_settings.INHERITED)
    ]:
        monkeypatch.delenv(name)
    # load_environment writes os.environ directly: restore a copy afterwards.
    monkeypatch.setattr(os, "environ", os.environ.copy())
    return tmp_path


def row(root, name):
    return next(r for r in app_settings.describe(root) if r["name"] == name)


def test_saved_value_wins_over_environment_and_default(root, monkeypatch):
    assert app_settings.get("SR_BACKUP_KEEP", root) == "14"
    monkeypatch.setenv("SR_BACKUP_KEEP", "5")
    assert app_settings.get("SR_BACKUP_KEEP", root) == "5"
    assert row(root, "SR_BACKUP_KEEP")["source"] == "environment"
    app_settings.save("SR_BACKUP_KEEP", "9", root)
    assert app_settings.get("SR_BACKUP_KEEP", root) == "9"
    assert row(root, "SR_BACKUP_KEEP")["source"] == "saved"
    app_settings.reset("SR_BACKUP_KEEP", root)
    assert app_settings.get("SR_BACKUP_KEEP", root) == "5"


def test_empty_and_cleared_never_fall_back_to_the_environment(root):
    (root / ".env").write_text("EIA_API_KEY=from-env\nTELEGRAM_HOME_ALL_CHAT_ID=1\n")
    app_settings.clear("EIA_API_KEY", root)
    app_settings.save("TELEGRAM_HOME_ALL_CHAT_ID", "", root)
    app_settings.load_environment(root)
    assert os.environ["EIA_API_KEY"] == ""
    assert app_settings.get("TELEGRAM_HOME_ALL_CHAT_ID", root) == ""
    shown = row(root, "EIA_API_KEY")
    assert (shown["cleared"], shown["configured"], shown["source"]) == (
        True,
        False,
        "saved",
    )
    assert not data_providers.environment(root)["EIA_API_KEY"]


def test_reset_restores_inherited_value_in_processes_started_with_the_saved_one(
    root, monkeypatch
):
    monkeypatch.setenv("EIA_API_KEY", "from-env")
    app_settings.save("EIA_API_KEY", "from-dashboard", root)
    app_settings.save("BLS_API_KEY", "only-saved", root)
    app_settings.load_environment(root)
    assert os.environ["EIA_API_KEY"] == "from-dashboard"
    app_settings.reset("EIA_API_KEY", root)
    app_settings.reset("BLS_API_KEY", root)
    app_settings.load_environment(root)
    assert os.environ["EIA_API_KEY"] == "from-env"
    assert "BLS_API_KEY" not in os.environ


def test_secrets_are_encrypted_and_never_described(root):
    app_settings.save("EIA_API_KEY", "very-secret-value", root)
    stored = (root / app_settings.SETTINGS).read_text()
    assert "very-secret-value" not in stored
    assert "very-secret-value" not in json.dumps(app_settings.describe(root))
    assert (root / sealed.KEY_FILE).stat().st_mode & 0o777 == 0o600
    assert app_settings.get("EIA_API_KEY", root) == "very-secret-value"


def test_lost_key_is_an_error_and_is_not_replaced(root):
    app_settings.save("EIA_API_KEY", "one", root)
    (root / sealed.KEY_FILE).unlink()
    with pytest.raises(sealed.SealError, match="missing"):
        app_settings.environment(root)
    with pytest.raises(sealed.SealError, match="missing"):
        app_settings.save("BLS_API_KEY", "two", root)
    assert not (root / sealed.KEY_FILE).exists()


def test_damaged_settings_fail_closed(root):
    (root / app_settings.SETTINGS).write_text("{")
    with pytest.raises(app_settings.SettingsError, match="unreadable"):
        app_settings.environment(root)


def test_passphrase_recovers_the_key_and_changes_only_with_the_current_one(root):
    app_settings.save("EIA_API_KEY", "value", root)
    key = sealed.load_key(root)
    with pytest.raises(ValueError, match="at least 12"):
        sealed.set_passphrase(root, "🛢" * 11)
    sealed.set_passphrase(root, "🛢" * 12)
    assert sealed.unwrap_key(sealed.envelope(root), "🛢" * 12) == key
    with pytest.raises(sealed.SealError, match="incorrect"):
        sealed.unwrap_key(sealed.envelope(root), "another passphrase")
    with pytest.raises(sealed.SealError, match="current"):
        sealed.set_passphrase(root, "second long passphrase")
    with pytest.raises(sealed.SealError, match="incorrect"):
        sealed.set_passphrase(root, "second long passphrase", "wrong passphrase")
    sealed.set_passphrase(root, "second long passphrase", "🛢" * 12)
    assert sealed.unwrap_key(sealed.envelope(root), "second long passphrase") == key


def test_a_shorter_passphrase_set_earlier_still_works(root, monkeypatch):
    key = sealed.load_key(root, create=True)
    with monkeypatch.context() as earlier:
        earlier.setattr(sealed, "MIN_PASSPHRASE", 4)
        sealed.set_passphrase(root, "four")
    assert sealed.unwrap_key(sealed.envelope(root), "four") == key
    sealed.set_passphrase(root, "second long passphrase", "four")
    assert sealed.unwrap_key(sealed.envelope(root), "second long passphrase") == key


def test_sealed_json_accepts_files_from_before_encryption(root):
    path = root / "state/saxo_oauth_sim.json"
    path.write_text('{"refresh_token": "old"}')
    assert sealed.read_json(root, path.name) == {"refresh_token": "old"}
    sealed.write_json(root, path.name, {"refresh_token": "new"})
    assert "new" not in path.read_text()
    assert sealed.read_json(root, path.name) == {"refresh_token": "new"}


def test_invalid_values_are_refused_without_repeating_them(root):
    for name, value in (
        ("SR_BACKUP_SCHEDULE", "hourly"),
        ("SR_BACKUP_KEEP", "many"),
        ("EIA_API_KEY", "a\nb"),
    ):
        with pytest.raises(app_settings.SettingsError) as error:
            app_settings.save(name, value, root)
        assert value not in str(error.value)
    with pytest.raises(app_settings.SettingsError, match="not a dashboard setting"):
        app_settings.save("PATH", "/tmp", root)


def test_restore_hold_disables_every_provider(root):
    (root / data_providers.HOLD).write_text("{}")
    assert not data_providers.enabled("eia", root)
    with pytest.raises(data_providers.ProviderDisabled, match="validated"):
        data_providers.require("eia", root)
