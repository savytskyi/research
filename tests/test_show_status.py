import pandas as pd

from scripts import show_status


def test_status_lists_managed_datasets_and_unregistered_csvs(
    tmp_path, monkeypatch, capsys
):
    managed = tmp_path / "data/clean/managed.csv"
    loose = managed.with_name("loose.csv")
    loose.parent.mkdir(parents=True)
    loose.write_text("date,value\n2026-03-01,10\n2026-04-01,20\n")
    monkeypatch.setattr(show_status, "registered_paths", lambda _: {managed})

    def read(path):
        assert path == managed
        return pd.DataFrame({"period": ["2026-05-01"]})

    monkeypatch.setattr(show_status, "read_csv_if_exists", read)
    show_status.main(tmp_path)
    lines = [
        line.split() for line in capsys.readouterr().out.splitlines() if ".csv" in line
    ]
    assert lines == [
        ["data/clean/loose.csv", "2", "rows", "2026-03-01", "->", "2026-04-01"],
        ["data/clean/managed.csv", "1", "rows", "2026-05-01", "->", "2026-05-01"],
    ]
