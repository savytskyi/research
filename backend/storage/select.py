"""Batched dataset selections for the web server: ``python -m backend.storage select`` (JSON on stdin and stdout).

One process answers every dataset an API response needs, instead of one ``storage read`` process per dataset, and
returns only the selected rows and columns, with the filtering done in DuckDB (storage.datasets.select_text):

    [{"id": "a", "path": "data/clean/nga/versions/<g>/warnings.csv", "expect_sha256": "<manifest digest>"},
     {"id": "b", "path": "data/clean/cftc/cftc_disaggregated_all.csv",
      "columns": ["Market_and_Exchange_Names", "CFTC_Contract_Market_Code", "observation_date"],
      "latest": {"by": ["Market_and_Exchange_Names", "CFTC_Contract_Market_Code"], "max": "observation_date"}},
     {"id": "c", "path": "...", "where": {"port_id": ["port570", "port1091"]}}]
    -> {"a": {"text": "<csv>"}, "b": {"text": "<csv>"}, "c": {"text": null}}        (null: not stored)

``expect_sha256`` checks the dataset's canonical digest (cached per revision/edition, computed without writing when
absent) instead of hashing the full rendering in the web server; a mismatch is reported as ``error``. Reads use one
snapshot per database for the whole batch.
"""

from . import datasets


class IntegrityError(Exception):
    pass


def _one(st, request):
    ref = datasets.ref_for_path(st, request["path"])
    if ref is None:
        raise ValueError(f"not a dataset path: {request['path']}")
    expected = request.get("expect_sha256")
    if expected:
        actual = datasets.digest(st, ref.dataset, ref.edition, persist=False)
        if actual is None:
            return None
        if actual != expected:
            raise IntegrityError("Processed snapshot integrity check failed")
    return datasets.select_text(
        st,
        ref.dataset,
        ref.edition,
        columns=request.get("columns"),
        where=request.get("where"),
        latest=request.get("latest"),
    )


def run(st, requests):
    out = {}
    for i, request in enumerate(requests):
        key = str(request.get("id", i))
        try:
            out[key] = {"text": _one(st, request)}
        except (IntegrityError, ValueError) as exc:
            out[key] = {"text": None, "error": str(exc)}
    return out
