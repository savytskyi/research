"""Agriculture parser and append-only release regressions (offline fixtures)."""

from datetime import date
from types import SimpleNamespace

import pytest

from backend.markets.agriculture import usda
from backend.markets.agriculture.read import read
from backend.markets.agriculture.sync import collect, known_releases
import backend.storage as storage


HEADER = (
    "Commodity,ReportTitle,AnnualQuarterFlag,MarketYear,Region,Attribute,ReleaseDate,"
    "Unit,Value,ProjEstFlag,ForecastYear,ForecastMonth\n"
)


def wasde(value):
    rows = [
        ("Production", value, 10),
        ("Production", value + 1, 11),
        ("Ending Stocks", 110, 11),
        ("Domestic Total", 1100, 11),
        ("Exports", 175, 11),
    ]
    return (
        HEADER
        + "".join(
            f"Corn,World Corn Supply and Use,Annual,2026/27,World,{metric},2026-11-10,"
            f"Million Metric Tons,{amount},Proj.,2026,{month}\n"
            for metric, amount, month in rows
        )
    ).encode()


def test_crop_progress_keeps_week_and_publication_dates_separate_and_retains_revisions():
    report = b"""Crop Progress
Released November 30, 2026, by the National Agricultural Statistics Service

Corn Harvested - Selected States
[These 18 States harvested 93% of the 2025 corn acreage]
                 :               Week ending               :
      State      :November 29, :November 22, :November 29, :  2021-2025
                 :    2025     :    2026     :    2026     :   Average
                 :               percent                   :
18 States ......:      99            94            97            99

Winter Wheat Condition - Selected States: Week Ending November 29, 2026
18 States ......:     3           8          32          46          11
Previous week ..:     3           9          34          43          11
"""
    broken = report.replace(
        b"18 States ......:      99", b"No aggregate ......:      99"
    )
    with pytest.raises(ValueError, match="Missing aggregate row for Corn"):
        list(usda.parse_crop_progress(broken))
    data = list(usda.parse_crop_progress(report))
    latest = next(
        p for p in data if p["crop"] == "corn" and p["period"] == "2026-11-29"
    )
    assert latest["value"] == 97
    assert latest["published"] == date(2026, 11, 30)
    assert [(p["period"], p["value"]) for p in data if p["metric"] == "good"] == [
        ("2026-11-29", 46),
        ("2026-11-22", 43),
    ]


def test_legacy_crop_progress_uses_printed_week_order_and_keeps_undated_conditions_out():
    report = b"""Released January 4, 2010, by the National Agricultural Statistics Service
        Corn:  Percent Planted,
          Selected States 1/
--------------------------------------
      :      Week Ending      :
 State:Jan 3,:Dec 27,:Jan 4,: 2009
      : 2010 : 2009  : 2009 : Avg.
--------------------------------------
18 Sts:  60   39   68   46

     Winter Wheat:  Crop Condition
      by Percent, Selected States
--------------------------------------
19 Sts  :  1  7  23  54  15
Prev Wk :  1  6  23  55  15
"""
    data = list(usda.parse_crop_progress(report))
    assert [(p["period"], p["value"]) for p in data] == [
        ("2009-12-27", 39),
        ("2010-01-03", 60),
    ]
    assert all(p["published"] == date(2010, 1, 4) for p in data)
    dated = report.replace(
        b"by Percent, Selected States",
        b"by Percent, Selected States\n       Week Ending January 3, 2010",
    )
    assert [
        (p["period"], p["value"])
        for p in usda.parse_crop_progress(dated)
        if p["metric"] == "good"
    ] == [("2010-01-03", 54), ("2009-12-27", 55)]
    with pytest.raises(ValueError, match="Unverified progress weeks"):
        list(usda.parse_crop_progress(report.replace(b"Jan 3,", b"Jan 4,")))


@pytest.mark.integration
def test_same_release_can_be_corrected_and_reissued_without_losing_versions(tmp_path):
    source, url = "wasde", "https://example.test/wasde.csv"
    db = storage.for_root(tmp_path).database("fundamentals")
    for value, expected in ((1300, 5), (1350, 5), (1300, 0), (1300, 0)):
        tasks = [(url, usda.parse_wasde)]
        previous = known_releases(db, source)
        assert collect(
            tmp_path,
            db,
            source,
            tasks,
            previous,
            lambda _: SimpleNamespace(content=wasde(value)),
        ) == (expected, [])
    with db.read() as con:
        assert (
            con.execute("SELECT count(*) FROM agriculture.releases").fetchone()[0] == 3
        )
        assert (
            con.execute("SELECT count(*) FROM agriculture.observations").fetchone()[0]
            == 10
        )
    result = read(tmp_path, "corn", "wasde", "World")
    assert result["region"] == "World"
    assert {row["metric"]: row["value"] for row in result["points"]} == {
        "production": 1301,
        "domestic_use": 1100,
        "ending_stocks": 110,
        "exports": 175,
        "stocks_to_use": 10,
    }


@pytest.mark.integration
def test_verified_unreadable_release_is_recorded_once_and_changed_content_is_parsed(
    tmp_path, monkeypatch
):
    from hashlib import sha256
    import json

    from backend.markets.agriculture import sync

    source, url = "crop_progress", "https://example.test/CropProg-04-16-2012.txt"
    notice = b"Release of today's Crop Progress report is delayed."
    record = tmp_path / "unreadable.json"
    record.write_text(
        json.dumps({"releases": [{"url": url, "sha256": sha256(notice).hexdigest()}]})
    )
    monkeypatch.setattr(sync, "UNREADABLE", record)
    db = storage.for_root(tmp_path).database("fundamentals")
    tasks = [(url, usda.parse_crop_progress)]
    fetch = lambda _: SimpleNamespace(content=notice)  # noqa: E731
    assert collect(tmp_path, db, source, tasks, {}, fetch) == (0, [])
    assert known_releases(db, source) == {url: sha256(notice).hexdigest()}
    with db.read() as con:
        assert (
            con.execute("SELECT count(*) FROM agriculture.observations").fetchone()[0]
            == 0
        )
    reissued = lambda _: SimpleNamespace(content=notice + b" Revised.")  # noqa: E731
    records, failures = collect(tmp_path, db, source, tasks, {}, reissued)
    assert records == 0 and len(failures) == 1


def test_export_sales_preserves_both_parts_of_a_marketing_year_overlap():
    import json

    rows = [
        dict(
            commodityId=10,
            weekEndingDate="2026-09-03T00:00:00",
            myDefinition=year,
            weeklyExport=volume,
            netSales=-12,
            outstandingSales=2000,
            accumulatedExport=1000,
        )
        for year, volume in [("Sep 2025/Aug 2026", 500), ("Sep 2026/Aug 2027", 600)]
    ]
    result = list(usda.parse_export_sales(json.dumps(rows).encode(), 10))
    assert [
        (p["status"], p["value"]) for p in result if p["metric"] == "weekly_exports"
    ] == [("2025/26", 500), ("2026/27", 600)]
    assert {p["value"] for p in result if p["metric"] == "total_commitments"} == {3000}
    rows[0]["outstandingSales"] = "--"
    rows[1]["accumulatedExport"] = 0
    result = list(usda.parse_export_sales(json.dumps(rows).encode(), 10))
    assert [
        (p["status"], p["value"]) for p in result if p["metric"] == "total_commitments"
    ] == [("2026/27", 2000)]
    assert sum(p["metric"] == "weekly_exports" for p in result) == 2


def test_wasde_reads_release_dates_from_the_legacy_monthly_files():
    report = wasde(1300).replace(b"2026-11-10", b"11/10/2026")
    rows = list(usda.parse_wasde(report))
    assert len(rows) == 5
    assert {row["published"] for row in rows} == {date(2026, 11, 10)}


def test_export_sales_includes_the_public_intermediate():
    import ssl

    from backend.markets.agriculture.sync import ExportSalesAdapter

    adapter = ExportSalesAdapter()
    try:
        assert adapter.context.cert_store_stats()["x509_ca"] == 1
        assert adapter.context.verify_mode == ssl.CERT_REQUIRED
        assert adapter.context.check_hostname
        assert not adapter.context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN
    finally:
        adapter.close()


@pytest.mark.integration
def test_export_sales_recovers_with_full_verified_chain(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import json
    import ssl
    from threading import Thread
    from urllib.parse import parse_qs, urlsplit

    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.x509.oid import NameOID

    from backend.markets.agriculture import sync

    def issue(name, issuer=None, *, ca):
        key = Ed25519PrivateKey.generate()
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        issuer_cert, issuer_key = issuer or (None, key)
        now = datetime.now(UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer_cert.subject if issuer_cert else subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(
                x509.BasicConstraints(ca=ca, path_length=None), critical=True
            )
        )
        if not ca:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False
            )
        return builder.sign(issuer_key, algorithm=None), key

    def save(name, cert):
        path = tmp_path / (name + ".pem")
        path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return path

    root = issue("Root", ca=True)
    intermediate = issue("Intermediate", root, ca=True)
    leaf, leaf_key = issue("localhost", intermediate, ca=False)
    root_path = save("root", root[0])
    intermediate_path = save("intermediate", intermediate[0])
    key_path = tmp_path / "key.pem"
    key_path.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(save("leaf", leaf), key_path)
    row = dict(
        commodityId=10,
        weekEndingDate="2026-12-03T00:00:00",
        myDefinition="Sep 2026/Aug 2027",
        weeklyExport=1258824,
    )
    paths = []

    class Report(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps([row]).encode())

    monkeypatch.setattr(usda, "ESR_CROPS", {10: ("corn", "")})
    monkeypatch.setattr(sync, "EXPORT_INTERMEDIATE", intermediate_path.read_text())
    with HTTPServer(("127.0.0.1", 0), Report) as server:
        server.socket = server_context.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever)
        thread.start()
        report = f"https://localhost:{server.server_port}/report"
        try:
            monkeypatch.setattr(sync, "EXPORT_REPORT", report)
            monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(intermediate_path))
            untrusted = sync.sync(tmp_path, only="export_sales")["export_sales"]
            assert untrusted["inserted"] == 0
            assert "CERTIFICATE_VERIFY_FAILED" in untrusted["errors"][0]

            monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(root_path))
            monkeypatch.setattr(
                sync, "EXPORT_REPORT", report.replace("localhost", "127.0.0.1")
            )
            wrong_host = sync.sync(tmp_path, only="export_sales")["export_sales"]
            assert wrong_host["inserted"] == 0
            assert "IP address mismatch" in wrong_host["errors"][0]
            assert paths == []

            monkeypatch.setattr(sync, "EXPORT_REPORT", report)
            assert sync.sync(tmp_path, only="export_sales") == {
                "export_sales": {"inserted": 1, "errors": []}
            }
            assert sync.sync(tmp_path, only="export_sales") == {
                "export_sales": {"inserted": 0, "errors": []}
            }
        finally:
            server.shutdown()
            thread.join()

    assert len(paths) == 2
    for path in paths:
        params = parse_qs(urlsplit(path).query)
        assert params == {
            "CommodityId": ["10"],
            "WeekEndingDate": [datetime.now(UTC).strftime("%m/%d/%Y")],
        }
    points = read(tmp_path, "corn", "export_sales", "United States")["points"]
    assert [
        (point["period"], point["value"], point["published"]) for point in points
    ] == [("2026-12-03", 1258824, None)]


def test_crop_tasks_separate_latest_checks_from_archive_budget():
    from backend.markets.agriculture.sync import crop_tasks

    base = "https://esmis.nal.usda.gov/sites/default/release-files/"
    urls = [f"{base}{name}.txt" for name in ("latest", "prior", "archive")]
    pages = {"results": [{"files": [url]} for url in urls], "pager": {"total_pages": 1}}
    response = SimpleNamespace(json=lambda: pages)
    current, history = crop_tasks(
        {urls[0]: "previous digest"}, lambda *_a, **_kw: response, 3
    )
    assert [url for url, _ in current] == urls[:2]
    assert [url for url, _ in history] == urls[2:]


def test_side_by_side_tables_of_early_releases_are_read_as_two_columns():
    rule = "-" * 38
    left = [
        "      Soybeans:  Percent Planted,",
        "            Selected States",
        rule,
        "      :      Week Ending      :",
        "      :-----------------------: 1992-",
        " State:Jun 15,:Jun 8, :Jun 15,: 1996",
        "      : 1997  : 1997  : 1996  : Avg.",
        rule,
        "      :            Percent",
        "      :",
        "AL    :   66     61      76      76",
        "      :",
        "19 Sts:   89     84      70      80",
        rule,
    ]
    right = [line.replace("Soybeans", "Corn") for line in left]
    right[0] = "        Corn:  Percent Emerged,"
    right[-2] = "17 Sts:   97     92      96      95"
    page = "\n".join(f"{a:<42}{b}" for a, b in zip(left, right))
    report = f"Released June 16, 1997, by the National\n\n{page}\n\n".encode()
    rows = {
        (p["crop"], p["metric"], p["period"]): p["value"]
        for p in usda.parse_crop_progress(report)
    }
    assert rows == {
        ("soybeans", "planted", "1997-06-15"): 89,
        ("soybeans", "planted", "1997-06-08"): 84,
        ("corn", "emerged", "1997-06-15"): 97,
        ("corn", "emerged", "1997-06-08"): 92,
    }
