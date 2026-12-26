-- Individually committed import work. Readers continue to use the published tables.
ALTER TABLE archive_import_recordings ADD COLUMN verified_file_identity VARCHAR;

CREATE TABLE archive_import_staged_recordings AS SELECT * FROM archive_import_recordings WITH NO DATA;
CREATE TABLE archive_import_staged_events AS SELECT * FROM archive_import_events WITH NO DATA;

ALTER TABLE archive_import_staged_events ALTER source SET NOT NULL;
ALTER TABLE archive_import_staged_events ALTER sequence SET NOT NULL;
ALTER TABLE archive_import_staged_events ALTER "offset" SET NOT NULL;
ALTER TABLE archive_import_staged_events ALTER record_bytes SET NOT NULL;
ALTER TABLE archive_import_staged_events ALTER tag SET NOT NULL;
ALTER TABLE archive_import_staged_events ALTER type SET NOT NULL;
ALTER TABLE archive_import_staged_events ALTER timestamp_ns SET NOT NULL;
ALTER TABLE archive_import_staged_events ALTER raw_record SET NOT NULL;
