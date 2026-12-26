"""Row counts and date coverage of every clean dataset (data/clean/...).

Managed DuckDB datasets use the legacy paths in the dataset registry. Files
still stored as CSV under data/clean are listed alongside them.
"""

import pandas as pd

from backend.common.paths import ROOT
from backend.storage.path_io import read_csv_if_exists


def registered_paths(root):
    paths = set()
    try:
        import backend.storage as storage
        from backend.storage import datasets

        for entry in datasets.listing(storage.for_root(root)):
            legacy = entry.get("legacy_path")
            if (
                entry.get("edition") is None
                and legacy
                and legacy.startswith("data/clean/")
                and legacy.endswith(".csv")
            ):
                paths.add(root / legacy)
    except Exception as exc:  # a busy or missing database never hides the file listing
        print(f"(dataset registry unavailable: {type(exc).__name__}: {exc})")
    return paths


def main(root=ROOT):
    print("OIL DATA STATUS\n")
    registered = registered_paths(root)
    paths = registered.union((root / "data" / "clean").rglob("*.csv"))
    for path in sorted(paths):
        relative = path.relative_to(root)
        try:
            if path in registered:
                df = read_csv_if_exists(path)
            else:
                try:
                    df = pd.read_csv(path, low_memory=False)
                except pd.errors.EmptyDataError:
                    df = pd.DataFrame()
            date_col = next(
                (
                    c
                    for c in ["TIME_PERIOD", "period", "observation_date", "date"]
                    if c in df.columns
                ),
                None,
            )
            cov = ""
            if date_col and len(df):
                d = df[date_col].dropna().astype(str)
                if len(d):
                    cov = f"{d.min()} -> {d.max()}"
            print(f"{str(relative):70} {len(df):>9,} rows  {cov}")
        except Exception as e:
            print(f"{relative}: ERROR {e}")


if __name__ == "__main__":
    main()
