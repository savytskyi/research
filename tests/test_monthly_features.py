import pandas as pd
import pytest

from backend.analytics.pipeline import build_features
from backend.common.common import atomic_write_json
from backend.storage.path_io import atomic_write_csv, data_digest, read_dataset_csv

WTI_COT = "cftc_wti_managed_money_net_month_end"
WTI_COT_FLAG = "cftc_wti_month_complete"
JODI = "jodi_crude_production_kbd_saudi"


@pytest.fixture
def model(tmp_path, monkeypatch):
    # Plain CSV fixture. The collector integration test covers the same paths in DuckDB.
    monkeypatch.setattr(build_features, "DATA", tmp_path / "exports")
    monkeypatch.setattr(build_features, "print_summary", lambda *args, **kwargs: None)
    model_path = build_features.DATA / "model" / "oil_monthly_model_table.csv"
    feature_path = model_path.with_name("oil_monthly_features.csv")
    frame = pd.DataFrame(
        {
            "date": pd.date_range("2023-01-01", periods=28, freq="MS"),
            WTI_COT: range(28),
            WTI_COT_FLAG: [True] * 25 + [False, True, True],
            JODI: range(100, 128),
            "wti_usd_bbl": 80,
            "wti_usd_bbl_month_complete": True,
        }
    )
    frame.loc[25, WTI_COT] = 100_000
    atomic_write_csv(frame, model_path)
    metadata = {
        "generated_at": "2025-05-01T00:00:00+00:00",
        "model_table_sha256": data_digest(model_path),
        "completeness": {
            WTI_COT: WTI_COT_FLAG,
            "wti_usd_bbl": "wti_usd_bbl_month_complete",
        },
    }
    atomic_write_json(metadata, model_path.with_suffix(".meta.json"))
    assert build_features.main() is None
    return model_path, feature_path, frame, metadata


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("missing", "metadata is missing"),
        ("invalid JSON", "metadata is missing or unreadable"),
        ("legacy", "dataset fingerprint"),
        ("swapped", "dataset fingerprint"),
        ("outdated", "dataset fingerprint"),
        ("truncated", "completeness mappings"),
        ("wrong flag", "completeness mappings"),
        ("missing flag", "flag columns are missing"),
    ],
)
def test_invalid_model_preserves_previous_features(model, defect, message):
    model_path, feature_path, frame, metadata = model
    meta_path = model_path.with_suffix(".meta.json")
    feature_meta_path = feature_path.with_suffix(".meta.json")
    previous_features = feature_path.read_bytes()
    previous_metadata = feature_meta_path.read_bytes()

    if defect == "missing":
        meta_path.unlink()
    elif defect == "invalid JSON":
        meta_path.write_text('{"completeness": {')
    else:
        if defect == "legacy":
            del metadata["model_table_sha256"]
        elif defect == "swapped":
            other_path = model_path.with_name("other_model.csv")
            atomic_write_csv(frame.assign(wti_usd_bbl=95), other_path)
            metadata["model_table_sha256"] = data_digest(other_path)
        elif defect == "outdated":
            atomic_write_csv(frame.assign(wti_usd_bbl=85), model_path)
        elif defect == "truncated":
            # Deleting a mapping outside the calculation list must still fail.
            del metadata["completeness"]["wti_usd_bbl"]
        elif defect == "wrong flag":
            metadata["completeness"][WTI_COT] = "wti_usd_bbl_month_complete"
        elif defect == "missing flag":
            atomic_write_csv(frame.drop(columns=WTI_COT_FLAG), model_path)
            metadata["model_table_sha256"] = data_digest(model_path)
        atomic_write_json(metadata, meta_path)

    error = build_features.main()
    assert message in error
    assert "python -m backend.analytics.pipeline.build_monthly_model_table" in error
    assert feature_path.read_bytes() == previous_features
    assert feature_meta_path.read_bytes() == previous_metadata


def test_wti_cot_skips_incomplete_month_in_changes_and_zscores(model):
    _, feature_path, frame, _ = model
    features = read_dataset_csv(feature_path)
    change = features[f"{WTI_COT}_mom_change"]
    zscore = features[f"{WTI_COT}_z60"]
    assert change.iloc[24] == 1
    assert change.iloc[25:27].isna().all()
    assert change.iloc[27] == 1
    assert pd.isna(zscore.iloc[25])
    complete = frame.loc[:26, WTI_COT].drop(index=25)
    assert zscore.iloc[26] == pytest.approx((26 - complete.mean()) / complete.std())
    assert features[f"{JODI}_mom_change"].iloc[1:].eq(1).all()
