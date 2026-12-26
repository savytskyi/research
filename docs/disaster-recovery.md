# Storage, backup and recovery

The application folder is replaceable. Everything that matters is in the places below, and Settings → **Storage & Recovery** shows
where they are on this installation. The same functions are available as `python -m backend.portability` (add `--help`).

## Runbook

### The system disk failed

You need a full backup, or the external disk that was in use, and the recovery passphrase.

1. Install Research on the new computer ([installation](installation.md)). Do not start the scheduler or copy an old `.env` yet.
2. Connect the backup disk and check the backup. Nothing is changed:

   ```sh
   python -m backend.portability verify /path/to/backup
   python -m backend.portability preview /path/to/backup --passphrase
   ```

3. Restore it. If collected data is still on an external disk, add `--map` so it is used in place. `archive` is the folder that contains
   `market-depth-mirror` (or another `*-mirror` folder), `crypto-backfill` and `db/crypto-flow`:

   ```sh
   python -m backend.portability restore /path/to/backup --passphrase \
     --map data=/mnt/research/data --map reports=/mnt/research/reports \
     --map archive=/mnt/research \
     --storage-dir /mnt/research/db-restored
   ```

4. Set the startup values listed under “Environment only” below in the environment of the service and of your shell.
   Docker Compose also reads them from `.env`. `storage.json` inside the backup's
   `research/configuration.zip` lists the old ones.
5. Set the administrator password (`python -m backend.portability admin-password`). It is not in a backup.
   The restore also creates the plugin Python environment with the exact package versions of the old one. If that failed, for example without
   a network connection or the same Python version, the check in step 6 says so. Repeat it with `python -m backend.portability plugin-python`.
6. Start the web service. Open Storage & Recovery, check the result and choose **Check storage and resume collection**
   (`python -m backend.portability resume`). Collection is blocked until then.
7. Turn on each plugin in Administration → Plugins. Restored plugins start disabled. Resume collection before enabling any plugin.

A restore that was interrupted can be run again with the same command. Finished parts are kept.

### The external storage disk failed

Databases and settings on other disks are not affected, but every start reports the missing location. Research never creates empty
databases in its place. Replace the disk, then restore the newest full backup from a *different* disk with `--storage-dir` and `--map`.
Archives listed under `excluded` in the backup's `research/MANIFEST.json` were on the failed disk only and are lost.

### Move to another computer

With the old disk: install Research, connect the disk, then use **Use existing storage**, or:

```sh
python -m backend.portability adopt /Volumes/STORAGE --preview
python -m backend.portability adopt /Volumes/STORAGE
```

Databases, archives and plugins stay where they are. Settings and checkpoints are copied from a `state` folder on the disk. If
`state` was on the old computer, restore a full or settings backup too; without checkpoints collectors repeat their backfills.
If several candidates are found, choose with `--use databases=DIR`. `--use databases=none` leaves a part out, for
example to connect only the archives after databases were restored from a backup. Stop the old installation first: two installations must
never use the same databases.

If only some databases were on that disk, it may also hold old copies of the others. The preview names files that are much older than the rest. Restore the
newest full backup in that case; it contains every database.

Without the old disk: follow the first runbook.

### Only settings are needed

Restore a `research-config-*.zip` in Storage & Recovery, or with `python -m backend.portability restore FILE --passphrase`.

## What is stored where

| Place | Contents | In a full backup |
| --- | --- | --- |
| Databases (`python -m backend.storage locations`) | Collected history, evidence, operational state | Yes, as consistent snapshots |
| `state/` | Checkpoints, assessments, settings, encrypted credentials | Yes, without locks, caches and the browser profile |
| `data/`, `reports/` | Publisher files, normalized data, research datasets | Yes, unless already on the backup disk with `--skip-same-disk` |
| `crypto-flow`, `crypto-backfill`, `market-depth-mirror` (or another `*-mirror` folder) in the archive folder | Trades, order books and depth archives | Same as `data/` |
| Plugin root | Installed plugin packages, registry, plugin data | Yes: the installed package and current data |
| `.git/storage-layout.json` or `state/storage_layout.json` | Storage locations of this computer | For information; a restore writes a new one |

[`config/storage_inventory.json`](../config/storage_inventory.json) is the complete, machine-readable list with owners and the consequence of loss.
A file that matches no row counts as irreplaceable and is backed up. `python -m backend.portability inventory --sizes` prints the current state.

## Settings

For every setting the first of these applies:

1. the value saved in the dashboard, also when it is `false`, empty or a cleared credential;
2. the environment (process, then `.env`);
3. the application default.

**Use inherited value** (or **Use default** for a data source) removes the saved value. Clearing a credential does not: it stays cleared.
Collectors read settings when they start, so the next run uses a change. Settings that need a restart say so.

[`config/app_settings.json`](../config/app_settings.json) lists the settings. Add new ones there and read them with
`backend.common.app_settings` (`load_environment`, `get`) or `setting()` in the web server, not from `os.environ`.
If `state/app_settings.json` is damaged or `state/settings.key` is lost, collectors stop with an error instead of using other values. Restoring a
settings backup with the passphrase repairs both; the damaged file is kept.

**Environment only**, because they are needed before settings can be read: the names under `infrastructure` in that file, such as the bind address, port,
and storage directories. Set them again on a new computer. A native installation takes the `SR_STORAGE_*` names from the process environment
only: commands that do not load `.env` would otherwise use another directory.

Dashboard preferences (theme, saved charts, filters) are kept in `state/ui_preferences.json` as well as in the browser. If a browser had
different values when it first connected, they stay in its `preferences.before-sync` entry.

## Credentials

Saved credentials, Saxo sessions and secret plugin settings are encrypted (AES-256-GCM) with `state/settings.key`. The key file protects them in
copies of the other files. It does not protect them from someone who can read all of `state/`; use disk encryption for that.

Set a **recovery passphrase** of at least 12 characters once. A shorter one set earlier keeps working, also for older backups. Backups then contain the credentials, including those from the environment, and the key encrypted with
the passphrase (scrypt). Backup and passphrase together are enough on a new computer. The key itself is never in a backup.
Keep the passphrase in a password manager. Without it the credentials must be entered again; everything else is still restored.
`python -m backend.portability credentials` lists, without values, where each credential is stored and whether it is encrypted. Saxo sessions written
before encryption existed are encrypted by `credentials --protect`, plugin settings at the next start of the web service. Credentials in `.env`
are readable text by design. `credentials --env` moves those that Settings knows into the encrypted settings and removes them from `.env`;
it needs a recovery passphrase. Copies of old files, such as deployment rollback folders, are not changed.
Settings backups leave credentials out unless you include them, and list the names that are missing. `.env` is never copied.

## Administrator password

Changing settings, credentials or the passphrase, every backup, restore and download, installing or configuring plugins, and connecting Saxo need the
administrator password. It can only be set on the computer that runs Research, so no visitor can claim it first:

```sh
python -m backend.portability admin-password
```

Use at least 12 characters; a few unrelated words are easy to type. A shorter password set earlier keeps working until you change it.

Until it is set, these operations are refused in the dashboard; the command line and scheduled backups are not affected. A sign-in lasts 30 minutes and ends when the
web service restarts or the password changes. Setting the passphrase, including credentials in a backup, downloading, restoring, adopting storage and
installing plugin code need a password entered in the last five minutes. After five wrong passwords, sign-in pauses for a minute.

Reading storage locations, backup results and non-secret settings needs no password. Neither do data source switches, dashboard preferences,
and disabling, upgrading or rolling back an installed plugin. Without HTTPS the password can be read on the network, so use HTTPS or a trusted network.

## Backups

| | Settings | Everything |
| --- | --- | --- |
| Result | `research-config-<stamp>.zip` | `oil-storage-<stamp>/` and shared `objects/` |
| Command | `export [--credentials]` | `backup [--skip-same-disk]` |
| Repeated backups | Full, small | Changed files only; databases in full |

Both are verified after they are written. Choose the folder, schedule and number to keep in Storage & Recovery. Schedules are off by default and need the
Python scheduler. Hosts with an external scheduler can call `python -m backend.portability backup`.
**Automatic backups** pauses both without changing the schedule. Existing backups are kept, manual backups still work, and other jobs of the host are not affected.

A file that cannot be read or copied does not stop the backup. It is named, the backup counts as incomplete and the job fails. A link to another
place is named too, because its contents are not copied; a link within the same folder becomes a copy. Retention counts complete backups only and never removes the newest
one. A backup counts as good only after it was read back in full: one whose check was interrupted or that is later found damaged never replaces the newest verified one. An interrupted run leaves an `unfinished-*` folder, which the next run removes.

Use a different disk from the data. The page names everything that shares a disk with the backup folder.

**Consistency.** Managed databases are copied under their lock, one transaction state each. SQLite files use SQLite's online backup. A plugin's DuckDB file
that is in use is copied with its log and accepted only when the file did not change during the copy and the copy opens. Checkpoints are
copied before the data they describe, so a restored collector repeats a little work and never skips a period. There is no single instant across all databases.

**Format.** Every backup can be read without Research. The ZIP holds JSON files and a README. `research/files.jsonl` has one row per file; its contents are
`objects/<first two characters>/<object>`, named by SHA-256. Databases are ordinary DuckDB and SQLite files.

Under Docker Compose, a backup needs a mounted folder outside the four data directories. Stop the web service, then run

```sh
docker compose stop web
docker compose run --rm -v /path/on/another/disk:/backup --entrypoint "" web \
  .venv/bin/python -m backend.portability backup --dir /backup
docker compose up --wait
```

## Three kinds of protection

| Protection | Against | Needs |
| --- | --- | --- |
| Database recovery | A damaged or deleted database, a failed upgrade, loss of the disk with the live databases | A verified full backup on another disk than the databases |
| Archive recovery | A new computer, a new path or a replaced system disk while the archive disk still works | Nothing is copied: `--map` or **Use existing storage** connects `data/`, `reports/` and the archives |
| Physical failure of the archive disk | The disk that holds the archives and usually also the backups | A second copy of the archives on another physical disk, and one away from the building against theft, fire and power damage |

`--skip-same-disk` makes the first kind quick and leaves out the third. The backup lists what it left out under `excluded`. Another folder, partition or disk image
on the same disk is not a second copy.

**A second disk** needs a file system with room for all authoritative files plus the retained databases: archives × 1.1, plus the size of all databases × (backups to
keep + 1), plus the expected growth. APFS or ext4 is better than exFAT, which uses up to 256 KB for each small file and has no journal. Then run
`python -m backend.portability backup --dir /Volumes/SECOND/research` without `--skip-same-disk`; later runs copy only changed files. Do not leave the disk connected to the same
power strip without surge protection. Run `verify` monthly.

**An offsite copy** can be the same backup folder sent to storage at another place with a tool that encrypts, such as restic. Archives and databases are not encrypted by Research, only credentials
are. Keep the tool's password and the recovery passphrase away from this computer.

`python -m backend.portability inventory --sizes` measures an installation.

## Plugins

A backup contains the exact installed package, its version, settings and data, so no access to the plugin's repository is needed. A plugin can describe
its data in the [manifest](plugins.md#manifest). A restore reports plugins that need another API or data version. Older data generations that
upgrades left behind are not backed up.

## Limits

- A full backup needs space for all databases again each time.
- The dashboard has one administrator password and no user accounts. Everyone who can open it can read the research. Keep it on a private network.
- After the first save or token renewal, sessions and credentials are encrypted. A release from before this feature cannot read them, so sign in again after a rollback.
- Run a restore in the installation that will use it, not in a second Git checkout or worktree of it.
- `verify` reads the whole backup and sets damaged contents aside, so that the next backup stores them again. `--quick` checks only that everything is present.
- Files that a collector replaces while a backup runs are copied before or after the change, never half.
- Restoring does not merge. Existing databases stay beside the restored ones, and replaced files are kept in `state/portability/pre-restore-*` until you delete them.
- The browser profile used by some collectors is not backed up because it holds sign-in cookies.
