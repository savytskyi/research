"""Fingerprint the committed data consumed by the oil and gas fundamentals scores."""

from collections import defaultdict
from hashlib import sha256

from backend.analytics.assessment import gas_fundamentals as gas
from backend.analytics.assessment.dashboard_inputs import _backing_files
from backend.analytics.assessment.response_publication import _encode
from backend.analytics.assessment.oil_components import COT
from backend.analytics.assessment.oil_fundamentals import COMPONENTS, FLOWS
from backend.analytics.asof import wngsr_archive, wpsr_archive
from backend.markets.energy import eia930, gas_monthly, gas_storage
from backend.markets.energy.catalog import CURRENT
from backend.markets.pricing.futures_history import HistorySettings
from backend.markets.pricing.ibkr_futures import ibkr_source


def _oil_codes():
    return [code for code, _, _ in COMPONENTS] + list(FLOWS)


def _catalog_stamp(con, root, market, publication):
    if publication is None:
        return None
    generation, run_cutoff = publication
    if market == "oil":
        selected = """d.public AND d.has_data AND d.frequency = 'weekly' AND
            ((d.source = 'EIA' AND d.source_series_id = ANY(?::VARCHAR[]))
             OR (d.source = 'CFTC' AND d.source_series_id = ANY(?::VARCHAR[])))"""
        params = [_oil_codes(), list(COT)]
    else:
        weekly = gas_storage.definitions(root)
        selected = """d.series_id = ANY(?::VARCHAR[]) OR
            (d.public AND d.has_data AND d.source = 'EIA' AND d.source_series_id = ANY(?::VARCHAR[]))"""
        params = [
            [
                gas_monthly.series(cfg).id
                for cfg in gas_monthly.core(gas_monthly.definitions(root)).values()
            ],
            [eia930.SERIES, *(cfg["series_id"] for cfg in weekly.values())],
        ]
    rows = con.execute(
        f"""SELECT d.series_id, d.source, d.source_series_id, d.unit, d.history_sha256
            FROM energy_series_derived d WHERE {CURRENT} AND ({selected})
            ORDER BY d.series_id""",
        [generation, generation, *params],
    ).fetchall()
    if market == "gas":
        # The score exposes incomplete coverage, even when a failed series
        # retains exactly the same history. Only published run status matters.
        successful = con.execute(
            """SELECT dataset FROM sync_runs
               WHERE source = 'EIA' AND dataset = ANY(?::VARCHAR[]) AND id <= ?
               GROUP BY dataset HAVING arg_max(status, id) = 'ok' ORDER BY dataset""",
            [list(weekly), run_cutoff],
        ).fetchall()
        return [rows, successful]
    # Positioning replays dated revisions even when the latest value is unchanged.
    revisions = con.execute(
        """SELECT count(*), bit_xor(hash(r.id, r.series_id, r.available_at, r.period, r.is_deleted, r.value))
           FROM observation_revision_availability r
           JOIN energy_publication_sources p ON p.generation = ? AND p.source = 'CFTC'
           WHERE r.series_id = ANY(?::VARCHAR[]) AND r.id BETWEEN 1 AND p.revision_cutoff
             AND r.available_at IS NOT NULL""",
        [generation, [sid for sid, source, *_ in rows if source == "CFTC"]],
    ).fetchone()
    return [rows, revisions]


def _fundamentals_stamp(con, root, market):
    publication = con.execute(
        """SELECT generation, sync_run_cutoff FROM energy_publications
           WHERE status = 'published' ORDER BY generation DESC LIMIT 1"""
    ).fetchone()
    catalog = _catalog_stamp(con, root, market, publication)
    if market == "oil":
        evidence = con.execute(
            """SELECT count(*), bit_xor(hash(v.id, s.source_series_id, s.source, s.frequency, s.unit, v.unit, v.source_dataset,
                                             v.period, v.publication_date, v.value))
               FROM historical_vintages v JOIN series s ON v.series_id = s.id
               WHERE v.source_dataset = ANY(?::VARCHAR[]) AND v.availability_quality = ?
                 AND s.source_series_id = ANY(?::VARCHAR[])""",
            [list(wpsr_archive.SOURCES), wpsr_archive.QUALITY, _oil_codes()],
        ).fetchone()
    else:
        evidence = con.execute(
            """SELECT count(*), bit_xor(hash(v.id, v.unit, v.source_dataset, v.period, v.publication_date, v.value))
               FROM historical_vintages v WHERE starts_with(v.source_dataset, ?)
               AND v.availability_quality = ? AND split_part(v.source_dataset, '/', 4) = ?""",
            [wngsr_archive.SOURCE, wngsr_archive.QUALITY, wngsr_archive.NATIONAL],
        ).fetchone()
    return [catalog, evidence], publication[0] if publication else None


def _curve_stamp(con, root):
    source, _ = ibkr_source(root)
    spec = ((source or {}).get("products") or {}).get("NG")
    if not spec:
        return None
    settings = HistorySettings()
    contracts = con.execute(
        """SELECT count(*), bit_xor(hash(con_id, local_symbol, exchange, currency,
                   contract_month, last_trade_date, real_expiration_date, last_trade_time,
                   time_zone, multiplier))
           FROM futures_contracts WHERE symbol = ? AND trading_class = ?""",
        [spec["symbol"], spec.get("trading_class") or spec["symbol"]],
    ).fetchone()
    bars = con.execute(
        """SELECT count(*), bit_xor(hash(con_id, session_date, close))
           FROM futures_daily_bars WHERE product = 'NG' AND what_to_show = ? AND use_rth = ?""",
        [settings.what_to_show, int(settings.use_rth)],
    ).fetchone()
    return [contracts, bars]


def scoped_score_inputs(storage, market, files, previous):
    """Treat backing-file activity as a probe trigger and publish on scoped changes."""
    stamps = {"energy.catalog": None}
    if market == "gas":
        stamps.update(
            {
                gas.COT_DATASET: lambda con: gas.positioning_csv(storage),
                "ibkr": lambda con: _curve_stamp(con, storage.root),
            }
        )
    cached = previous.get("probe") or {}
    pending = defaultdict(list)
    probe = {}
    # Configuration changes may change the selected columns or series.
    config = [stamp for path, stamp in files if path.startswith("config/")]
    missing = sha256(_encode(None)).hexdigest()
    for dependency in stamps:
        backing = _backing_files(storage, dependency)
        probe_key = [backing, config]
        prior = cached.get(dependency) or {}
        if probe_key == prior.get("files"):
            probe[dependency] = prior
        else:
            probe[dependency] = dict(files=probe_key, digest=missing)
            if backing[-1] is not None:
                pending[storage.route(dependency)].append(dependency)
    for name, dependencies in pending.items():
        with storage.database(name).read(heavy=True) as con:
            for dependency in dependencies:
                if dependency == "energy.catalog":
                    stamp, generation = _fundamentals_stamp(con, storage.root, market)
                    probe[dependency]["generation"] = generation
                else:
                    stamp = stamps[dependency](con)
                probe[dependency]["digest"] = sha256(_encode(stamp)).hexdigest()
    return [probe[dependency]["digest"] for dependency in stamps], probe
