"""storage.select / datasets.select_text: a selection is exactly the full canonical text, filtered.

The reference implementation parses ``read_text`` like the web server's CSV parser does (every cell a string,
'' for empty) and applies the same rules; select_text must produce identical CSV text, whether the filter and
grouping run in SQL (text-exact column types) or in pandas (DOUBLE, pandas-format timestamps).
"""

import io
import json
import random
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import backend.storage as storage
from backend.storage import datasets, select

HERE = Path(__file__).resolve().parent


def reference(text, columns=None, where=None, latest=None):
    frame = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    for c, values in (where or {}).items():
        col = (
            frame[c]
            if c in frame.columns
            else pd.Series([""] * len(frame), index=frame.index)
        )
        frame = frame[col.isin(values)]
    if latest:
        chosen = {}
        for pos, row in enumerate(frame.to_dict("records")):
            key = tuple(row.get(c, "") for c in latest["by"])
            prev = chosen.get(key)
            if prev is None or row.get(latest["max"], "") >= prev[1]:
                chosen[key] = (pos, row.get(latest["max"], ""))
        frame = frame.iloc[sorted(p for p, _ in chosen.values())]
    keep = [c for c in frame.columns if columns is None or c in columns]
    return frame[keep].to_csv(index=False)


@pytest.fixture
def st(tmp_path):
    return storage.for_root(tmp_path / "app")


def frame(n=600, seed=0):
    rng = random.Random(seed)
    return pd.DataFrame(
        {
            "code": [
                rng.choice(["067651", "67651", "067651.0", "023651", ""])
                for _ in range(n)
            ],  # text ids
            "name": [rng.choice(["WTI", "Brent", "Gasoil", ""]) for _ in range(n)],
            "date": [
                f"2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
                for _ in range(n)
            ],  # DATE
            "qty": [rng.choice([1, 2, 3, None]) for _ in range(n)],  # BIGINT
            "price": [
                rng.choice([1.5, 2.25, 0.1, np.nan, 1e-7]) for _ in range(n)
            ],  # DOUBLE
            "flag": [rng.choice([True, False]) for _ in range(n)],
            "at": pd.to_datetime(
                [f"2026-01-{rng.randint(1, 9):02d} 10:00:00" for _ in range(n)]
            ),  # pandas ts
        }
    )


CASES = [
    {},
    {"columns": ["name", "date"]},
    {"where": {"name": ["WTI", ""]}},
    {"where": {"code": ["067651", "67651"], "qty": ["2", ""]}},
    {
        "where": {"price": ["1.5", "0.1"]}
    },  # DOUBLE: filtered on the rendered text in pandas
    {"where": {"at": ["2026-01-03 10:00:00"]}},  # pandas-format timestamp
    {"where": {"missing_column": [""]}},
    {"where": {"missing_column": ["x"]}},
    {"where": {"name": []}},
    {"where": {"flag": ["True"]}, "columns": ["code", "flag", "unknown"]},
    {
        "latest": {"by": ["name", "code"], "max": "date"},
        "columns": ["name", "code", "date"],
    },
    {"latest": {"by": ["name"], "max": "price"}},  # grouping on a DOUBLE: pandas path
    {"latest": {"by": ["name", "code"], "max": "date"}, "where": {"qty": ["1", "3"]}},
    {"latest": {"by": ["name"], "max": "date"}, "where": {"price": ["2.25"]}},
]


@pytest.mark.parametrize(
    "case", CASES, ids=[json.dumps(c, sort_keys=True)[:60] for c in CASES]
)
def test_selection_equals_filtered_full_text(st, case):
    data = frame()
    datasets.write(st, "clean.cftc.synthetic", data)
    full = datasets.read_text(st, "clean.cftc.synthetic")
    assert datasets.select_text(st, "clean.cftc.synthetic", **case) == reference(
        full, **case
    )


def test_selection_of_editions_and_digest_check(st):
    data = frame(200, seed=3)
    datasets.write(st, "clean.nga.warnings", data, edition="g1")
    datasets.write(st, "clean.nga.warnings", data.head(50), edition="g2")
    digest = datasets.digest(st, "clean.nga.warnings", "g1")
    reqs = [
        {
            "id": "ok",
            "path": "data/clean/nga/versions/g1/warnings.csv",
            "expect_sha256": digest,
            "where": {"name": ["WTI"]},
        },
        {
            "id": "bad",
            "path": "data/clean/nga/versions/g2/warnings.csv",
            "expect_sha256": digest,
        },
        {"id": "none", "path": "data/clean/nga/versions/g9/warnings.csv"},
        {"id": "notdata", "path": "config/storage.json"},
    ]
    out = select.run(st, reqs)
    full = datasets.read_text(st, "clean.nga.warnings", "g1")
    assert out["ok"] == {"text": reference(full, where={"name": ["WTI"]})}
    assert out["bad"] == {
        "text": None,
        "error": "Processed snapshot integrity check failed",
    }
    assert out["none"] == {"text": None}
    assert (
        out["notdata"]["text"] is None
        and "not a dataset path" in out["notdata"]["error"]
    )


def test_digest_without_persist_never_writes(st):
    datasets.write(st, "clean.eia.x", frame(20))
    st.release()
    db = st.database("fundamentals")
    opens = db.stats["lease_opens"]
    value = datasets.digest(st, "clean.eia.x", persist=False)
    assert db.stats["lease_opens"] == opens and value == datasets.digest(
        st, "clean.eia.x"
    )


def test_select_cli_one_process_for_many_datasets(tmp_path):
    root = tmp_path / "app"
    st = storage.for_root(root)
    datasets.write(st, "clean.eia.a", frame(30, 1))
    datasets.write(st, "clean.cftc.b", frame(30, 2))
    st.release()
    import os

    env = {k: v for k, v in os.environ.items() if not k.startswith("SR_STORAGE_")}
    env["PYTHONPATH"] = str(HERE.parent)
    reqs = [
        {"id": "a", "path": "data/clean/eia/a.csv", "columns": ["name"]},
        {"id": "b", "path": "data/clean/cftc/b.csv", "where": {"name": ["Brent"]}},
    ]
    out = subprocess.run(
        [sys.executable, "-m", "backend.storage", "select", "--root", str(root)],
        input=json.dumps(reqs),
        capture_output=True,
        text=True,
        env=env,
        cwd=HERE.parent,
    )
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["a"]["text"] == reference(
        datasets.read_text(st, "clean.eia.a"), columns=["name"]
    )
    assert got["b"]["text"] == reference(
        datasets.read_text(st, "clean.cftc.b"), where={"name": ["Brent"]}
    )


def _timestamps(n, kind, rng):
    if kind == "midnight":
        values = [f"2026-01-{rng.randint(1, 28):02d}" for _ in range(n)]
    elif (
        kind == "fraction_once"
    ):  # one fractional value decides the whole column's format
        values = [f"2026-01-{rng.randint(1, 28):02d} 00:00:00" for _ in range(n)]
        values[n - 3] = "2026-02-01 10:00:00.250000"
    elif kind == "time_once":  # one non-midnight value: every value gets a time
        values = [f"2026-01-{rng.randint(1, 28):02d}" for _ in range(n)]
        values[n - 2] = "2026-03-01 10:30:00"
    else:
        values = [
            f"2026-01-{rng.randint(1, 28):02d} {rng.randint(0, 23):02d}:15:00"
            for _ in range(n)
        ]
    out = pd.to_datetime(values, format="mixed")
    out = out.where([rng.random() > 0.1 for _ in range(n)])  # NaT
    return out


@pytest.mark.parametrize("kind", ["midnight", "fraction_once", "time_once", "times"])
@pytest.mark.parametrize("tz", [None, "UTC"])
def test_streamed_rendering_equals_the_whole_frame_rendering(st, monkeypatch, kind, tz):
    """Chunks (here 7 rows) render exactly like the former one-frame rendering, including pandas' column-wide
    datetime formats, so canonical digests recorded in manifests stay valid."""
    rng = random.Random(hash((kind, tz)) % 1000)
    n = 50
    ts = _timestamps(n, kind, rng)
    data = frame(n, seed=5).assign(at=ts.tz_localize(tz) if tz else ts)
    datasets.write(st, "clean.eia.ts", data)
    whole = datasets.read(st, "clean.eia.ts", dtype=str, keep_default_na=False).to_csv(
        index=False
    )
    monkeypatch.setattr(datasets, "STREAM_CHUNK_ROWS", 7)
    assert datasets.read_text(st, "clean.eia.ts") == whole
    assert (
        datasets.digest(st, "clean.eia.ts", persist=False)
        == __import__("hashlib").sha256(whole.encode()).hexdigest()
    )
    assert datasets.select_text(
        st, "clean.eia.ts", where={"name": ["WTI"]}
    ) == reference(whole, where={"name": ["WTI"]})


def test_large_dataset_renders_within_the_connection_memory_limit(tmp_path):
    """Rendering/digesting a dataset larger than the per-connection memory limit streams instead of failing with
    'failed to pin block' (a 255 MB PortWatch edition did at the default 2 GB budget)."""
    st = storage.for_root(
        tmp_path / "app", overrides={"memory_budget": 2 * 64 * 2**20 * 6}
    )  # 64 MiB per connection
    n = 600_000
    data = pd.DataFrame(
        {
            "port_id": [f"port{i % 1500}" for i in range(n)],
            "date": ["2026-01-01"] * n,
            "value": [i * 0.5 for i in range(n)],
            "note": ["x" * 60] * n,
        }
    )
    datasets.write(st, "clean.portwatch.big", data, edition="g1")
    st.release()
    digest = datasets.digest(st, "clean.portwatch.big", "g1", persist=False)
    text = datasets.select_text(
        st, "clean.portwatch.big", "g1", where={"port_id": ["port570"]}
    )
    assert len(digest) == 64 and text.count("\n") == 1 + n // 1500


@pytest.mark.integration
def test_storage_worker_preserves_reads_and_observes_commits(st, monkeypatch, capsys):
    from backend.storage.__main__ import main

    path = "data/clean/eia/worker.csv"
    missing = "data/clean/eia/missing.csv"
    datasets.write(
        st, "clean.eia.worker", pd.DataFrame({"value": [1]}), legacy_path=path
    )
    st.release()

    def requests():
        yield json.dumps(dict(id=1, op="read", args=dict(paths=[path, missing])))
        datasets.write(
            st, "clean.eia.worker", pd.DataFrame({"value": [2]}), legacy_path=path
        )
        yield json.dumps(dict(id=2, op="select", args=dict(requests=[dict(path=path)])))
        yield json.dumps(dict(id=3, op="invalid", args={}))
        yield json.dumps(
            dict(
                id=4,
                op="list",
                args=dict(prefix="data/clean/eia/", databases=["fundamentals"]),
            )
        )

    monkeypatch.setattr(sys, "stdin", requests())
    main(["serve", "--root", str(st.root)])
    output = capsys.readouterr()
    first, second, third, fourth = map(json.loads, output.out.splitlines())
    assert first == dict(id=1, ok=True, result={path: "value\n1\n", missing: None})
    assert second == dict(id=2, ok=True, result={"0": {"text": "value\n2\n"}})
    assert third == dict(
        id=3, ok=False, error="ValueError: Unknown storage read operation"
    )
    assert fourth == dict(id=4, ok=True, result=[path])
