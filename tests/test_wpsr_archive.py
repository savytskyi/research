import pytest

from backend.analytics.asof.wpsr_archive import (
    edition_url,
    parse_edition,
    stock_level,
)


def test_wpsr_original_release_uses_current_issue_column():
    content = (
        b'"STUB_1","5/1/26","4/24/26","Difference"\n'
        b'"Commercial (Excluding SPR)","457.182","459.495","-2.314"\n'
        b"Notes \x96 preliminary\n"
    )
    assert stock_level(content, "2026-05-06") == ("2026-05-01", "457.182", 457182)
    with pytest.raises(ValueError, match="dates do not align"):
        stock_level(content, "2026-04-29")
    with pytest.raises(ValueError, match="missing or ambiguous"):
        stock_level(content + content.splitlines()[1], "2026-05-06")


def test_edition_files_keep_their_official_address():
    assert edition_url("2026-05-06", "table1").endswith(
        "/archive/2026/2026_05_06/csv/table1.csv"
    )
    assert edition_url("2026-12-09", "psw02.2").endswith(
        "/archive/2026/2026_12_09/download/psw02.2.csv"
    )
    assert edition_url("2026-12-09", "issue").endswith("/wpsr_2026_12_09.php")


def test_refinery_inputs_use_the_current_balance_sheet_week():
    content = (
        b"STUB_1,5/1/26,4/24/26\nCommercial (Excluding SPR),457.182,459.495\n"
        b"STUB_1,STUB_2,5/1/26,4/24/26\n"
        b'Crude Oil Supply ,(17) Crude Oil Input to Refineries,"15,940","15,250"\n'
    )
    period, values = parse_edition(content, "2026-05-06", "table1")
    assert period == "2026-05-01"
    assert values["WCRRIUS2"] == ("15940", 15940)
    with pytest.raises(ValueError, match="disagree"):
        parse_edition(
            content.replace(b"STUB_2,5/1/26", b"STUB_2,4/24/26"), "2026-05-06", "table1"
        )


@pytest.mark.integration
def test_transition_week_recovers_refinery_inputs_from_retained_table1(tmp_path):
    from backend.analytics.asof import wpsr_archive as archive
    from backend.markets.energy.store import Store

    store = Store(tmp_path)
    with store.db.write() as con:
        con.execute(
            """INSERT INTO series (
                id, source, source_series_id, country, commodity, product, metric, frequency, unit, scope, definition
            ) VALUES
                ('crude', 'EIA', 'WCESTUS1', 'US', 'oil', 'crude', 'stocks', 'weekly', 'kb', 'fixture', '{}'),
                ('refinery', 'EIA', 'WCRRIUS2', 'US', 'oil', 'crude', 'throughput', 'weekly', 'kb/d', 'fixture', '{}')"""
        )
    day = "2026-11-25"
    table = (
        b"STUB_1,11/20/26,11/13/26\nCommercial (Excluding SPR),411.182,459.495\n"
        b"STUB_1,STUB_2,11/20/26,11/13/26\n"
        b'Crude Oil Supply ,(17) Crude Oil Input to Refineries,"17,940","15,250"\n'
    )
    archive.capture(
        tmp_path,
        "eia",
        f"wpsr_table1_{day}",
        table,
        archive.edition_url(day, "table1"),
    )
    assert archive.sync(tmp_path, day, day, True)["added"] == 2
    assert archive.sync(tmp_path, day, day, True)["added"] == 0
    assert [tuple(row) for row in archive.levels(store.db, "WCRRIUS2")] == [
        ("2026-11-20", day, 17940)
    ]


@pytest.mark.integration
def test_archive_import_preserves_publication_and_retrieval_separately(tmp_path):
    from backend.analytics.asof import wpsr_archive as archive
    from backend.markets.energy.store import Store

    store = Store(tmp_path)
    with store.db.write() as con:
        con.execute(
            """INSERT INTO series (
                id, source, source_series_id, country, commodity, product, metric, frequency, unit, scope, definition
            ) VALUES ('eia', 'EIA', 'WCESTUS1', 'US', 'oil', 'crude', 'stocks', 'weekly', 'kb', 'fixture', '{}')"""
        )
    table = (
        b"STUB_1,5/1/26,4/24/26\nCommercial (Excluding SPR),457.182,459.495\n"
        b"Distillate Fuel Oil,102.344,103.638\n"
    )
    day = "2026-05-06"
    download = tmp_path / "table1.csv"
    download.write_bytes(table)
    with pytest.raises(ValueError, match="dates do not align"):
        archive.import_files(tmp_path, "2026-06-10", [download])
    archive.import_files(tmp_path, day, [download])
    assert archive.sync(tmp_path, "2026-05-01", "2026-05-31", True)["added"] == 1
    assert archive.sync(tmp_path, "2026-05-01", "2026-05-31", True)["added"] == 0
    download.write_bytes(table.replace(b"102.344", b"102.345"))
    with pytest.raises(ValueError, match="already retained"):
        archive.import_files(tmp_path, day, [download])
    assert [tuple(row) for row in archive.levels(store.db)] == [
        ("2026-05-01", "2026-05-06", 457.182)
    ]
    with store.db.write() as con:
        con.execute(
            """INSERT INTO series (
                id, source, source_series_id, country, commodity, product, metric, frequency, unit, scope, definition
            ) VALUES ('distillate', 'EIA', 'WDISTUS1', 'US', 'oil', 'distillate', 'stocks', 'weekly', 'kb', 'fixture', '{}')"""
        )

    assert archive.sync(tmp_path, "2026-05-01", "2026-05-31", True)["added"] == 1
    assert [tuple(row) for row in archive.levels(store.db, "WDISTUS1")] == [
        ("2026-05-01", "2026-05-06", 102.344)
    ]
    row = store.db.execute(
        "SELECT * FROM historical_vintages WHERE series_id='eia'"
    ).fetchone()
    assert row["retrieved_at"][:10] != row["publication_date"]
    assert row["original_value"] == "457.182"
    assert (tmp_path / row["raw_path"]).read_bytes() == table
    edition = archive.levels(store.db, lineage=True)[0]
    assert edition["id"] == row["id"]
    assert edition["raw_sha256"] == row["raw_sha256"]
    assert edition["retrieved_at"] == row["retrieved_at"]


def test_issue_page_distinguishes_delayed_releases_from_stale_tables():
    from backend.analytics.asof.wpsr_archive import _issue_matches

    issue = b"<p>Data for week ending June 28, 2019&nbsp;|&nbsp;<strong>Release Date:</strong> July 3, 2019</p>"
    assert _issue_matches(issue, "2019-06-28", "2019-07-03")
    assert not _issue_matches(issue, "2019-06-21", "2019-07-03")


def test_stock_level_retains_the_issuers_rounded_precision():
    csv = b"STUB_1,10/7/16\nCommercial (Excluding SPR),474.0\n"
    assert stock_level(csv, "2016-10-13") == ("2016-10-07", "474.0", 474000)


def test_stock_level_accepts_four_digit_year_in_a_holiday_edition():
    csv = b"STUB_1,12/19/2025,12/12/2025\nCommercial (Excluding SPR),424.8,424.4\n"
    assert stock_level(csv, "2025-12-29") == ("2025-12-19", "424.8", 424800)
    whole = csv.replace(b"424.8", b"424")
    assert stock_level(whole, "2025-12-29") == ("2025-12-19", "424", 424000)
