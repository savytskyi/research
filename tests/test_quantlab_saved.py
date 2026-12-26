"""A saved study reruns without reading today's data or changing the saved snapshot."""

import gzip
import json
import os
from pathlib import Path

import pytest

from backend.analytics.quantlab import api, data, saved
from backend.markets.energy.pit import timestamp


DAYS = [f"2025-01-{i:02}" for i in range(1, 21)]


@pytest.mark.parametrize(
    "study, options",
    [
        (
            "conditional",
            {
                "validation_start": DAYS[9],
                "validation_mode": "walk_forward",
                "family_horizons": "3,5",
            },
        ),
        ("strategy", {"validation_start": DAYS[9]}),
        ("events", {"provenance": "retrospective"}),
        ("cross", {"provenance": "retrospective"}),
        ("analogs", {"target_date": DAYS[16]}),
    ],
)
def test_saved_runs_replay_after_source_is_unavailable(
    tmp_path, monkeypatch, study, options
):
    prices = data.level_series(
        DAYS, {day: 100 + i for i, day in enumerate(DAYS) if i != 5}
    )
    prices.lineage = {"held_contracts": ["CLG25"] * len(DAYS)}
    monkeypatch.setattr(data, "observations", lambda *args: prices)
    monkeypatch.setattr(data, "futures", lambda *args, **kwargs: prices)

    def releases(*args, source_inputs, **kwargs):
        source_inputs["eia_wpsr"] = [{"raw_sha256": "original-edition"}]
        return [
            {"date": date, "period": date, "value": i} for i, date in enumerate(DAYS)
        ]

    monkeypatch.setattr(data, "eia_observations", releases)
    monkeypatch.setattr(
        data, "event_dates", lambda *args, **kwargs: [(DAYS[3], "Publisher")]
    )

    def signals(*args, coverage, source_inputs):
        source_inputs["fixture"] = {"edition": "original"}
        coverage["eligible"] = len(DAYS)
        return zip(DAYS, range(len(DAYS)))

    monkeypatch.setattr(data, "indicator_values", signals)
    params = {
        "study": study,
        "market": "CL",
        "start": DAYS[0],
        "end": DAYS[-1],
        **options,
    }
    result = api.run(tmp_path, params, "save")
    listed = api.run(tmp_path, {}, "list")["runs"]
    assert [row["id"] for row in listed] == [result["id"]]
    assert listed[0]["methodology"]["quantlab"] == saved.METHODOLOGY_VERSION
    assert "inputs" not in listed[0]

    def unavailable(*args, **kwargs):
        pytest.fail("A saved replay tried to reopen current data")

    for name in (
        "observations",
        "futures",
        "indicator_values",
        "eia_observations",
        "event_dates",
    ):
        monkeypatch.setattr(data, name, unavailable)

    artifact = api.run(tmp_path, {"id": result["id"]}, "replay")
    assert artifact["replay"]["matches"]
    assert artifact["inputs"]["prices"]["price"][5] is None
    assert artifact["inputs"]["prices"]["lineage"]["held_contracts"][0] == "CLG25"
    assert artifact["parameters"]["end"] == DAYS[-1]
    if study == "analogs":
        assert artifact["result"]["target"]["date"] == options["target_date"]
        assert (
            artifact["inputs"]["sources"]["eia_wpsr"][0]["raw_sha256"]
            == "original-edition"
        )


def test_read_rejects_bad_ids_and_modified_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(saved, "code_revision", lambda: "fixture")
    with pytest.raises(ValueError, match="Invalid saved study ID"):
        saved.load(tmp_path, "../../other-report")
    result = saved.save(tmp_path, {"study": "cl_options"}, {"price": [50]}, {})
    path = saved.directory(tmp_path) / f"{result['id']}.json.gz"
    meta, payload = gzip.decompress(path.read_bytes()).splitlines()
    modified = json.loads(payload)
    modified["inputs"]["price"][0] = 51
    path.write_bytes(
        gzip.compress(meta + b"\n" + json.dumps(modified).encode() + b"\n")
    )
    assert saved.latest_id(tmp_path, "cl_options") == result["id"]
    for action in ("load", "replay", "coverage"):
        params = {} if action == "coverage" else {"id": result["id"]}
        with pytest.raises(ValueError, match="checksum mismatch"):
            api.run(tmp_path, params, action)


@pytest.mark.parametrize(
    "damage, error_type, error",
    [
        (lambda content: content[:-8], "EOFError", EOFError),
        (
            lambda content: gzip.compress(b"invalid JSON\n"),
            "JSONDecodeError",
            ValueError,
        ),
        (lambda content: gzip.compress(b"[]\n"), "ValueError", ValueError),
    ],
    ids=["truncated-gzip", "invalid-json", "invalid-metadata"],
)
def test_listing_skips_damaged_summaries_and_logs_ids(
    tmp_path, monkeypatch, damage, error_type, error
):
    monkeypatch.setattr(saved, "code_revision", lambda: "fixture")
    monkeypatch.setenv("SR_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("SR_LOG_DISABLE", raising=False)
    valid = saved.save(tmp_path, {"study": "events"}, {}, {"n": 1})
    broken = saved.save(tmp_path, {"study": "cl_options"}, {}, {})
    path = saved.directory(tmp_path) / f"{broken['id']}.json.gz"
    content = damage(path.read_bytes())
    path.write_bytes(content)

    runs = api.run(tmp_path, {}, "list")["runs"]
    assert [row["id"] for row in runs] == [valid["id"]]
    for action in ("load", "replay"):
        with pytest.raises(error):
            api.run(tmp_path, {"id": broken["id"]}, action)
    assert api.run(tmp_path, {"id": valid["id"]}, "load")["result"] == {"n": 1}
    assert path.read_bytes() == content

    (log_path,) = (tmp_path / "logs").glob("events-*.jsonl")
    (diagnostic,) = map(json.loads, log_path.read_text().splitlines())
    assert diagnostic["kind"] == "quantlab.saved.summary_unreadable"
    assert diagnostic["level"] == "warning"
    assert diagnostic["study_id"] == broken["id"]
    assert diagnostic["error_type"] == error_type


@pytest.mark.parametrize("operation", ["stat", "open"])
def test_listing_survives_file_disappearing(tmp_path, monkeypatch, operation):
    monkeypatch.setattr(saved, "code_revision", lambda: "fixture")
    valid = saved.save(tmp_path, {"study": "events"}, {}, {})
    gone = saved.save(tmp_path, {"study": "events"}, {}, {})
    path = saved.directory(tmp_path) / f"{gone['id']}.json.gz"
    os.utime(path, (200, 200))
    os.utime(saved.directory(tmp_path) / f"{valid['id']}.json.gz", (100, 100))

    target, name = (Path, "stat") if operation == "stat" else (gzip, "open")
    original = getattr(target, name)
    diagnostics = []
    monkeypatch.setattr(
        saved.obs, "event", lambda kind, **fields: diagnostics.append(fields)
    )

    def disappear(candidate, *args, **kwargs):
        if candidate == path:
            path.unlink()
        return original(candidate, *args, **kwargs)

    monkeypatch.setattr(target, name, disappear)
    assert [row["id"] for row in saved.list_runs(tmp_path)["runs"]] == [valid["id"]]
    assert [event["study_id"] for event in diagnostics] == [gone["id"]]
    assert diagnostics[0]["error_type"] == "FileNotFoundError"


def test_latest_study_is_deterministic_and_rejects_ambiguous_identity(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(saved, "code_revision", lambda: "fixture")
    ids = [
        saved.save(tmp_path, {"study": "cl_options"}, {}, {})["id"] for _ in range(2)
    ]
    broken = saved.save(tmp_path, {"study": "cl_options"}, {}, {})["id"]
    directory = saved.directory(tmp_path)
    for run_id in ids:
        os.utime(directory / f"{run_id}.json.gz", (200, 200))
    path = directory / f"{broken}.json.gz"
    path.write_bytes(b"bad gzip")
    os.utime(path, (100, 100))
    assert saved.latest_id(tmp_path, "cl_options") == max(ids)
    assert [row["id"] for row in saved.summaries(tmp_path)] == sorted(ids, reverse=True)

    os.utime(path, (300, 300))
    with pytest.raises(
        ValueError, match=f"Cannot determine the latest cl_options study.*{broken}"
    ):
        api.run(tmp_path, {}, "coverage")
    assert [row["id"] for row in saved.summaries(tmp_path)] == sorted(ids, reverse=True)


@pytest.mark.parametrize("study", ["events", "cross"])
def test_strict_replay_preserves_only_eligible_price_editions(
    tmp_path, monkeypatch, study
):
    monkeypatch.setattr(saved, "code_revision", lambda: "fixture")

    def edition(day, close):
        return timestamp(f"{day}T18:00:00Z"), close, close, close, close

    schedule = data.series(DAYS[:7], [999] * 7, [None] * 7)
    prices = data.DatedPrices(
        schedule,
        [1] * 7,
        {(1, DAYS[i]): [edition(DAYS[i], 100 + i)] for i in range(7)},
    )
    prices.versions[1, DAYS[3]].extend([edition(DAYS[4], 150), edition(DAYS[6], 200)])
    prices.versions[1, DAYS[4]] = [edition(DAYS[6], 104)]
    monkeypatch.setattr(data, "futures", lambda *args, **kwargs: prices)
    monkeypatch.setattr(
        data, "event_dates", lambda *args, **kwargs: [(DAYS[2], "Publisher")]
    )
    params = {"study": study, "market": "CL", "start": DAYS[0], "end": DAYS[5]}
    result = api.run(tmp_path, params, "save")
    assert result["parameters"]["provenance"] == "strict"
    if study == "events":
        assert result["result"]["rows"][0]["values"]["1"] == pytest.approx(
            100 * (150 / 101 - 1)
        )
    else:
        assert result["result"]["pairs"][-1]["x"] == pytest.approx(
            100 * (150 / 102 - 1)
        )

    def unavailable(*args, **kwargs):
        pytest.fail("A saved replay tried to reopen current data")

    monkeypatch.setattr(data, "futures", unavailable)
    monkeypatch.setattr(data, "observations", unavailable)
    monkeypatch.setattr(data, "event_dates", unavailable)
    artifact = api.run(tmp_path, {"id": result["id"]}, "replay")
    assert artifact["replay"]["matches"]
    for key in ("prices", "other_prices") if study == "cross" else ("prices",):
        snapshot = artifact["inputs"][key]
        assert all(value is None for value in snapshot["price"])
        by_day = {day: rows for _, day, rows in snapshot["editions"]}
        assert [row[-1] for row in by_day[DAYS[3]]] == [103, 150]
        assert DAYS[4] not in by_day and DAYS[6] not in by_day


@pytest.mark.parametrize("study", ["events", "cross"])
@pytest.mark.parametrize("methodology", [1, 2])
def test_legacy_price_studies_are_flagged_without_rewriting(
    tmp_path, monkeypatch, study, methodology
):
    monkeypatch.setattr(saved, "code_revision", lambda: "fixture")
    with monkeypatch.context() as legacy:
        legacy.setattr(saved, "METHODOLOGY_VERSION", methodology)
        artifact = saved.save(tmp_path, {"study": study}, {}, {"n": 1})
    run_id = artifact["id"]
    path = saved.directory(tmp_path) / f"{run_id}.json.gz"
    original = path.read_bytes()
    assert saved.list_runs(tmp_path)["runs"][0]["obsolete"]
    assert saved.load(tmp_path, run_id)["result"] == artifact["result"]
    with pytest.raises(api.StudyError, match="obsolete availability"):
        api.run(tmp_path, {"id": run_id}, "replay")
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "study, provenance, indicator, obsolete",
    [
        ("events", "strict", None, True),
        ("cross", "strict", None, True),
        ("cross", "retrospective", None, False),
        ("cl_options", None, None, True),
        ("strategy", "strict", "crude", True),
        ("strategy", "reconstructed", "momentum", True),
        ("strategy", "reconstructed", "crude", True),
        ("conditional", "strict", "crude", True),
        ("analogs", None, None, True),
    ],
)
def test_flags_affected_methodology_three_studies(
    study, provenance, indicator, obsolete
):
    parameters = dict(study=study)
    if provenance:
        parameters["provenance"] = provenance
    if indicator:
        parameters["indicator"] = indicator
    metadata = dict(methodology={"quantlab": 3}, parameters=parameters)
    assert bool(saved.methodology_status(metadata)) is obsolete


def test_legacy_reconstructed_forecast_is_flagged_but_descriptive_study_replays():
    params = {"study": "conditional", "indicator": "cot", "provenance": "reconstructed"}
    metadata = dict(methodology={"quantlab": 5}, parameters=params)
    assert not saved.methodology_status(metadata)
    params["validation_mode"] = "walk_forward"
    assert saved.methodology_status(metadata)["obsolete"]


def test_legacy_market_analogs_with_positioning_are_flagged():
    metadata = dict(
        methodology={"quantlab": 8},
        parameters={"study": "analogs", "features": "inventory,positioning"},
    )
    reason = (
        "CFTC positioning used the first capture even after a correction was available."
    )
    assert reason in saved.methodology_status(metadata)["obsolete_reasons"]
    metadata["parameters"]["features"] = "inventory,curve"
    assert reason not in saved.methodology_status(metadata)["obsolete_reasons"]


@pytest.mark.parametrize(
    "parameters, affected",
    [
        ({"study": "events", "market": "NG"}, True),
        ({"study": "events", "provenance": "retrospective"}, False),
        ({"study": "cross", "market": "CL", "other": "NG"}, True),
        ({"study": "cross", "provenance": "retrospective"}, False),
        ({"study": "conditional", "market": "MCL"}, True),
        ({"study": "conditional", "indicator": "cot", "exploratory": "1"}, False),
        (
            {
                "study": "conditional",
                "provenance": "reconstructed",
                "indicator": "momentum",
            },
            True,
        ),
        (
            {
                "study": "conditional",
                "provenance": "reconstructed",
                "indicator": "ratio",
            },
            True,
        ),
        ({"study": "strategy", "market": "GC"}, True),
        ({"study": "analogs", "market": "SI"}, True),
    ],
)
def test_methodology_ten_flags_affected_futures_studies(parameters, affected):
    assert (
        bool(
            saved.methodology_status(
                dict(methodology={"quantlab": 9}, parameters=parameters)
            )
        )
        == affected
    )


def test_affected_legacy_study_is_labelled_in_place(tmp_path, monkeypatch):
    monkeypatch.setattr(saved, "METHODOLOGY_VERSION", 1)
    artifact = saved.save(
        tmp_path,
        {"study": "analogs", "market": "NG", "features": "seasonal,curve"},
        {"old_price": [42]},
        {"candidates": 6},
    )
    path = saved.directory(tmp_path) / f"{artifact['id']}.json.gz"
    original = path.read_bytes()
    monkeypatch.setattr(saved, "METHODOLOGY_VERSION", 2)
    result = api.run(tmp_path, {"id": artifact["id"]}, "open")
    assert result["obsolete"]
    assert len(result["obsolete_reasons"]) == 5
    assert result["result"] == artifact["result"]
    assert saved.list_runs(tmp_path)["runs"][0]["obsolete"]
    with pytest.raises(api.StudyError, match="obsolete availability"):
        api.run(tmp_path, {"id": artifact["id"]}, "replay")
    assert path.read_bytes() == original


@pytest.mark.parametrize("version, affected", [(9, True), (10, True), (11, False)])
def test_methodology_eleven_flags_previous_cl_options_studies(version, affected):
    status = saved.methodology_status(
        dict(methodology={"quantlab": version}, parameters={"study": "cl_options"})
    )
    assert bool(status) == affected
    assert (
        saved.methodology_status(
            dict(methodology={"quantlab": 10}, parameters={"study": "analogs"})
        )
        == {}
    )


@pytest.mark.parametrize(
    ("version", "parameters", "obsolete"),
    [
        (11, {"market": "NG", "features": "inventory,seasonal"}, True),
        (11, {"indicator": "gas", "features": "inventory,seasonal"}, True),
        (11, {"market": "NG", "features": "inventory,curve"}, False),
        (11, {"market": "CL", "features": "inventory,seasonal"}, False),
        (11, {"indicator": "gas"}, False),
        (12, {"market": "NG", "features": "inventory,seasonal"}, False),
    ],
)
def test_methodology_twelve_flags_previous_ng_seasonal_analogs(
    version, parameters, obsolete
):
    status = saved.methodology_status(
        dict(
            methodology={"quantlab": version},
            parameters=dict(study="analogs", **parameters),
        )
    )
    assert status.get("obsolete", False) is obsolete
