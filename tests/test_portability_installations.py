"""Recovery between complete installations: each one is its own copy of the code, run as a separate process.

Nothing is shared with the test process or this checkout except the Python environment."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from backend.common.paths import CHECKOUT

PASSPHRASE = "a long recovery passphrase"
POPULATE = """
import json, sqlite3
from pathlib import Path
import backend.storage as storage
from backend.common import app_settings, sealed
st = storage.for_root()
st.migrate_all()
st.release()
con = sqlite3.connect(st.databases['system'].path)
con.execute('CREATE TABLE evidence(id INTEGER)')
con.executemany('INSERT INTO evidence VALUES (?)', [(i,) for i in range(300)])
con.commit()
app_settings.save('EIA_API_KEY', 'installation-secret')
app_settings.save('SR_BACKUP_KEEP', '3')
Path('state/eia_cursor.json').write_text('{"next": "2026-12-01"}')
Path('data/raw').mkdir(parents=True)
Path('data/raw/file.json').write_text('{"v": 1}')
Path('reports').mkdir()
Path('reports/weekly.md').write_text('# Weekly')
"""
CHECK = """
import json, os, sqlite3
from pathlib import Path
import backend.storage as storage
from backend.common import app_settings
st = storage.for_root()
db = st.databases['system'].path
con = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
print(json.dumps(dict(
    rows=con.execute('SELECT count(*) FROM evidence').fetchone()[0], storage=str(db.parent),
    secret=app_settings.get('EIA_API_KEY') == 'installation-secret', keep=app_settings.get('SR_BACKUP_KEEP'),
    cursor=Path('state/eia_cursor.json').read_text(), raw=Path('data/raw/file.json').read_text(),
    schema=sorted((n, len(d.pending_steps())) for n, d in st.databases.items()))))
"""


class Installation:
    def __init__(self, path):
        self.path = path
        self.home = path.parent / f"{path.name}-home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.install()

    def install(self):
        for name in ("backend", "config", "scripts"):
            shutil.copytree(
                CHECKOUT / name,
                self.path / name,
                ignore=shutil.ignore_patterns(
                    "__pycache__", "*.local.json", "*.private.json"
                ),
            )
        shutil.copy(CHECKOUT / "pyproject.toml", self.path)
        (self.path / "state").mkdir(exist_ok=True)

    def upgrade(self):
        """Replace all application code, as a new release or container does."""
        for name in ("backend", "config", "scripts"):
            shutil.rmtree(self.path / name)
        self.install()

    def python(self, *args, stdin="", ok=True):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        result = subprocess.run(
            [sys.executable, *args],
            cwd=self.path,
            env=env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert (result.returncode == 0) is ok, result.stderr[-3000:]
        return result.stdout if ok else result.stderr

    def cli(self, *args, **options):
        out = self.python("-m", "backend.portability", *map(str, args), **options)
        return json.loads(out) if options.get("ok", True) else out

    def check(self):
        return json.loads(self.python("-c", CHECK))


@pytest.fixture
def old(tmp_path):
    installation = Installation(tmp_path / "old")
    installation.python("-c", POPULATE)
    installation.cli("passphrase", stdin=PASSPHRASE + "\n")
    return installation


def test_replacement_machine_with_another_storage_root(old, tmp_path):
    before = old.check()
    dest = tmp_path / "backups"
    dest.mkdir()
    backup = old.cli("backup", "--dir", dest)["path"]
    shutil.rmtree(old.path)
    shutil.rmtree(old.home)

    new, disk = Installation(tmp_path / "new"), tmp_path / "disk"
    disk.mkdir()
    options = (
        backup,
        "--map",
        f"data={disk / 'data'}",
        "--map",
        f"reports={disk / 'reports'}",
        "--passphrase",
    )
    preview = new.cli("preview", *options, stdin=PASSPHRASE + "\n")
    assert preview["problems"] == [] and preview["conflicts"] == []
    assert not (new.path / "data").exists() and not (disk / "data").exists()
    result = new.cli("restore", *options, stdin=PASSPHRASE + "\n")
    assert result["validation"]["ok"], result["validation"]
    after = new.check()
    assert Path(after.pop("storage")) == disk / "data/db"
    before.pop("storage")
    assert after == before
    assert after["secret"] and all(pending == 0 for _, pending in after["schema"])
    new.cli("resume")

    new.upgrade()
    upgraded = new.check()
    upgraded.pop("storage")
    assert upgraded == before

    # The storage disk is disconnected: a clear error, and no empty replacement databases.
    disk.rename(tmp_path / "unplugged")
    assert "not available" in new.cli("resume", ok=False)
    assert not new.cli("health")["ok"]
    new.python("-c", CHECK, ok=False)
    new.python(
        "-c", "import backend.storage as s; s.for_root().migrate_all()", ok=False
    )
    assert not disk.exists()
    (tmp_path / "unplugged").rename(disk)
    assert new.cli("health")["ok"]


def test_new_installation_uses_the_storage_of_the_old_one(old, tmp_path):
    before = old.check()
    disk = tmp_path / "disk"
    disk.mkdir()
    for name in ("data", "reports", "state"):
        shutil.move(old.path / name, disk / name)
    shutil.rmtree(old.path)
    new = Installation(tmp_path / "new")
    preview = new.cli("adopt", disk, "--preview")
    assert preview["problems"] == [], preview
    result = new.cli("adopt", disk)
    assert result["validation"]["ok"], result["validation"]
    after = new.check()
    assert Path(after.pop("storage")) == disk / "data/db"
    before.pop("storage")
    assert after == before
    assert (new.path / "data").resolve() == (disk / "data").resolve()
    new.cli("resume")


def test_running_installation_can_be_restored_beside_its_databases(old, tmp_path):
    dest = tmp_path / "backups"
    dest.mkdir()
    backup = old.cli("backup", "--dir", dest)["path"]
    system = old.path / "data/db/system.sqlite"
    system.write_bytes(b"damaged by a disk failure")
    assert "Confirm" in old.cli("restore", backup, ok=False)
    result = old.cli("restore", backup, "--replace")
    assert result["validation"]["ok"], result["validation"]
    assert old.check()["rows"] == 300
    assert system.read_bytes() == b"damaged by a disk failure"  # evidence is kept


FLOW = """
from backend.common.paths import ROOT
from backend.markets.crypto.flow_storage import SPOT_ONLY, FlowStorage
print(FlowStorage(ROOT).directory(sorted(SPOT_ONLY)[0]))
"""
DELETE = """
import sqlite3
import backend.storage as storage
con = sqlite3.connect(storage.for_root().databases['system'].path)
con.execute('DELETE FROM evidence')
con.commit()
"""


def test_a_finished_restore_can_be_repeated(old, tmp_path):
    flow = Path(old.python("-c", FLOW).strip())
    flow.mkdir(parents=True)
    (flow / "trades.parquet").write_text("trades")
    dest = tmp_path / "backups"
    dest.mkdir()
    backup = old.cli("backup", "--dir", dest)["path"]
    new, target = Installation(tmp_path / "new"), tmp_path / "disk/databases"
    new.cli("restore", backup, "--storage-dir", target)
    assert (Path(new.python("-c", FLOW).strip()) / "trades.parquet").is_file()
    new.cli("resume")
    new.python("-c", DELETE)
    # The used databases are not mistaken for the restored ones.
    preview = new.cli("preview", backup, "--storage-dir", target)
    assert any("not empty" in p for p in preview["problems"])
    again = new.cli("restore", backup, "--replace")
    assert again["validation"]["ok"], again["validation"]
    assert new.check()["rows"] == 300


def test_archives_are_connected_without_the_databases_beside_them(old, tmp_path):
    dest, disk = tmp_path / "backups", tmp_path / "disk/research"
    dest.mkdir()
    backup = old.cli("backup", "--dir", dest)["path"]
    flow = disk / "db/crypto-flow"
    for folder in (
        flow,
        disk / "market-depth-mirror/parquet",
        disk / "crypto-backfill",
    ):
        folder.mkdir(parents=True)
        (folder / "day.parquet").write_text("archive")
    mapped, adopted = Installation(tmp_path / "mapped"), Installation(tmp_path / "used")
    mapped.cli("restore", backup, "--map", f"archive={disk}")
    adopted.cli("restore", backup)
    preview = adopted.cli("adopt", disk, "--use", "databases=none", "--preview")
    assert preview["selected"] == {"archive": str(disk)}
    adopted.cli("adopt", disk, "--use", "databases=none", "--replace")
    for new in (mapped, adopted):
        found = Path(new.python("-c", FLOW).strip())
        assert found.is_relative_to(flow)
        assert new.check()["rows"] == 300  # the restored databases stay in use
        rows = {r["id"]: r for r in new.cli("inventory", "--sizes")["components"]}
        for component in ("depth-mirror", "crypto-backfill", "crypto-flow"):
            assert rows[component]["files"] == 1, component


def test_second_checkout_cannot_change_the_storage_of_the_installation(old, tmp_path):
    dest = tmp_path / "backups"
    dest.mkdir()
    backup = old.cli("backup", "--dir", dest)["path"]

    def git(*args):
        identity = ("-c", "user.name=test", "-c", "user.email=test@example.org")
        subprocess.run(
            ["git", *identity, *args], cwd=old.path, check=True, capture_output=True
        )

    git("init", "-q")
    git("add", "backend", "config", "scripts", "pyproject.toml")
    git("commit", "-qm", "code")
    git("worktree", "add", "-q", str(tmp_path / "second"), "-b", "second")
    second = Installation.__new__(Installation)
    second.path, second.home = tmp_path / "second", tmp_path / "second-home"
    second.home.mkdir()
    options = (backup, "--storage-dir", tmp_path / "elsewhere", "--replace")
    assert "second checkout" in second.cli("restore", *options, ok=False)
    assert not (old.path / ".git/storage-layout.json").exists()


CREDENTIALS = """
import json, os
from pathlib import Path
from backend.common import admin, app_settings, sealed
from backend.portability import credentials, plugins
root = Path.cwd()
Path('.env').write_text(f'SR_PLUGIN_ROOT={root}-plugins\\nFMP_API_KEY=marker-environment\\n')
app_settings.save('BLS_API_KEY', 'marker-saved')
admin.set_password(root, 'marker-administrator')
Path('state/saxo_oauth_sim.json').write_text(json.dumps(dict(generation='g', access_token='marker-access', refresh_token='marker-refresh')))
credentials.protect(root)
release = dict(revision='a' * 40, source='git@example.org:x.git', ref='v1', manifest=dict(
    id='org.example.keys', name='Keys', description='', version='1.0.0', apiVersion=1, frontend='ui.mjs', pages=[], panels=[],
    capabilities=[], jobs=[], dataVersion=1, readsDataVersions=[1], settings=[dict(id='token', label='Token', secret=True)]))
folder = plugins.root_dir(root)
code = folder / 'releases/org.example.keys' / release['revision']
code.mkdir(parents=True)
(code / 'research-plugin.json').write_text(json.dumps(release['manifest']))
(code / 'ui.mjs').write_text('export {}')
secret = sealed.seal(sealed.load_key(root), 'plugin:org.example.keys:token', 'marker-plugin')
(folder / 'registry.json').write_text(json.dumps({'org.example.keys': dict(enabled=True, release=release, settings=dict(token=secret), jobs={})}))
"""
READ_CREDENTIALS = """
import json
from pathlib import Path
from backend.common import app_settings, sealed
from backend.portability import plugins
root = Path.cwd()
folder = plugins.root_dir(root)
file = folder / plugins.PENDING
entry = json.loads((file if file.exists() else folder / 'registry.json').read_text())['org.example.keys']
env = app_settings.environment(root)
print(json.dumps(dict(
    saved=env['BLS_API_KEY'], environment=env['FMP_API_KEY'],
    session=sealed.read_json(root, 'saxo_oauth_sim.json')['refresh_token'],
    plugin=sealed.unseal(sealed.load_key(root), 'plugin:org.example.keys:token', entry['settings']['token']), enabled=entry['enabled'])))
"""


def test_every_kind_of_credential_moves_encrypted_to_another_computer(old, tmp_path):
    old.python("-c", CREDENTIALS)
    dest = tmp_path / "backups"
    dest.mkdir()
    backup = old.cli("backup", "--dir", dest)["path"]
    expected = json.loads(old.python("-c", READ_CREDENTIALS))
    assert expected.pop("enabled") is True
    assert set(expected.values()) == {
        "marker-saved",
        "marker-environment",
        "marker-refresh",
        "marker-plugin",
    }
    # Neither the backup, also inside its ZIP, nor the application's own files hold a readable credential.
    unpacked = tmp_path / "unpacked"
    for archive in dest.rglob("*.zip"):
        shutil.unpack_archive(archive, unpacked)
    kept = [f"{old.path}/state", f"{old.path}-plugins", dest, unpacked]
    for file in (p for folder in kept for p in Path(folder).rglob("*")):
        assert not file.is_file() or b"marker-" not in file.read_bytes(), file
    assert not list(dest.rglob("settings.key"))
    shutil.rmtree(old.path)
    shutil.rmtree(old.home)

    new = Installation(tmp_path / "new")
    (new.path / ".env").write_text(f"SR_PLUGIN_ROOT={new.path}-plugins\n")
    refused = new.cli("restore", backup, "--passphrase", stdin="wrong one\n", ok=False)
    assert "passphrase" in refused.lower() and "marker-" not in refused
    assert not (new.path / "state/app_settings.json").exists()
    new.cli("restore", backup, "--passphrase", stdin=PASSPHRASE + "\n")
    restored = json.loads(new.python("-c", READ_CREDENTIALS))
    assert restored.pop("enabled") is False
    assert restored == expected
    # The administrator password belongs to a computer and is set again there.
    assert not (new.path / "state/admin.json").exists()
