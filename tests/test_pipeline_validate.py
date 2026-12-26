from backend.analytics.pipeline import validate


def test_missing_model_inputs_still_block_rebuild_with_ordered_report(monkeypatch):
    reports = []
    monkeypatch.setattr(validate, "load_json", lambda path: {})
    monkeypatch.setattr(validate, "data_exists", lambda path: False)
    monkeypatch.setattr(
        validate, "atomic_write_csv", lambda frame, path: reports.append((frame, path))
    )

    checks = []
    assert validate._validate(checks) == validate.MODEL_INPUTS_PENDING_EXIT
    assert reports[0][1] == validate.REPORT_PATH
    assert reports[0][0].to_dict("records") == checks
    assert [(row["dataset"], row["check"], row["status"]) for row in checks] == [
        ("jodi/primary", "exists", "PENDING"),
        ("jodi/secondary", "exists", "PENDING"),
        *(
            (f"jodi/{name}", "exists", "PENDING")
            for name in (
                "crude_production_kbd",
                "crude_exports_kbd",
                "crude_imports_kbd",
                "crude_closing_stocks_kbbl",
                "crude_stock_change_kbbl",
                "crude_stock_change_kbd",
                "crude_refinery_intake_kbd",
                "total_products_demand_kbd",
                "total_products_closing_stocks_kbbl",
            )
        ),
        ("mysteel/china_products_weekly", "exists", "PENDING"),
        ("gacc/china_petroleum_trade_monthly", "exists", "PENDING"),
        ("rigs/us_rig_count_weekly", "exists", "PENDING"),
    ]
    assert all(
        row["model_input"] for row in checks if row["dataset"].startswith("jodi/")
    )
    assert [row["dataset"] for row in checks if row["model_input"]][-1] == (
        "rigs/us_rig_count_weekly"
    )
    assert not any(
        row["model_input"]
        for row in checks
        if row["dataset"].startswith(("mysteel/", "gacc/"))
    )
