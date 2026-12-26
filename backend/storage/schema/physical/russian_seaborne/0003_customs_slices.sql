-- Russian-origin rows selected from each published customs slice (russian_seaborne/customs.py). One slice averages
-- 6.5 MB and 2,859 of them hold about 1,000 such rows, so reading all of them on every run took longer than the step
-- may run. A slice revision is immutable (its SHA-256 is in the customs index), so its selection is kept here.
-- `selected` is the JSON list of the selected rows ('[]' when there are none). A superseded revision keeps its entry
-- without the rows: `superseded_at` records when the index stopped listing it.
CREATE TABLE russian_seaborne.customs_slices (
    slice_id VARCHAR,
    sha256 VARCHAR,
    method VARCHAR NOT NULL,
    row_count INTEGER NOT NULL,
    selected VARCHAR,
    processed_at VARCHAR NOT NULL,
    superseded_at VARCHAR,
    PRIMARY KEY (slice_id, sha256)
);
