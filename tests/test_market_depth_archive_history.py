from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend.markets.crypto import market_history
from backend.markets.market_depth import archive_history


@pytest.mark.integration
def test_event_page_excludes_overlap_cuts_and_can_resume_at_tied_timestamp(
    tmp_path, monkeypatch
):
    source, alias = "capture", "BTCUSDT@BNF"
    path = tmp_path / "events.parquet"
    table = {name: [None] * 5 for name in archive_history.EVENT_COLUMNS}
    table.update(sequence=list(range(5)), timestamp_ns=[100] * 5, alias=[alias] * 5)
    pq.write_table(pa.table(table), path)
    listing = {"alias": alias, "min_timestamp_ns": 100, "max_timestamp_ns": 100}
    archive = SimpleNamespace(
        revision="publication",
        raw_path=lambda _recording: path,
        publication={
            "published_at": "1970-01-01T00:00:00Z",
            "sources": {
                source: {
                    "spans": [[0, 4]],
                    "withheld": [
                        {
                            "alias": alias,
                            "start_sequence": 1,
                            "stop_sequence": 2,
                            "start_ns": 100,
                            "end_ns": 101,
                        }
                    ],
                },
            },
        },
        recordings={
            source: {
                "status": "complete",
                "coverage": {"instruments": [listing]},
                "output_sha256": "fingerprint",
            }
        },
    )
    monkeypatch.setattr(archive_history, "archive_at", lambda *_args: archive)
    request = {
        "source": source,
        "alias": alias,
        "start_ns": 100,
        "stop_ns": 101,
        "cutoff_ns": 110,
        "limit": 2,
    }
    # Absent manual CL recordings leave a healthy publication with no CL listings.
    assert archive_history.catalog(
        tmp_path, {"alias": "CLF7.NYMEX@BMD", "cutoff_ns": 110}
    ) == {
        "publication": "publication",
        "published_at": "1970-01-01T00:00:00Z",
        "listings": [],
    }
    first = archive_history.event_page(tmp_path, request)
    assert [row["sequence"] for row in first["rows"]] == [0, 2]
    assert first["next_sequence"] == 2
    assert first["artifact_fingerprint"] == "fingerprint"
    second = archive_history.event_page(tmp_path, {**request, "after_sequence": 2})
    assert [row["sequence"] for row in second["rows"]] == [3]
    assert second["next_sequence"] is None


@pytest.mark.parametrize(
    ("suffix", "reader"),
    [("catalog", "catalog"), ("events", "event_page"), ("book", "snapshot")],
)
def test_history_command_routes_archive_operations(monkeypatch, suffix, reader):
    def read(root, request):
        return root, request

    monkeypatch.setattr(archive_history, reader, read)
    assert market_history.query(
        "root", f"market-depth-{suffix}", {"cutoff_ns": 10}
    ) == ("root", {"cutoff_ns": 10})
