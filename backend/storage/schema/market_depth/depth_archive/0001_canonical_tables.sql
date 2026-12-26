-- Preserve imported data and interrupted staging. The renames update table metadata.
ALTER TABLE archive_import_recordings RENAME TO depth_recordings;
ALTER TABLE archive_import_instruments RENAME TO depth_instruments;
ALTER TABLE archive_import_publications RENAME TO depth_publications;
ALTER TABLE archive_import_generations RENAME TO depth_generations;
ALTER TABLE archive_import_events RENAME TO depth_events;
ALTER TABLE archive_import_staged_recordings RENAME TO depth_staged_recordings;
ALTER TABLE archive_import_staged_events RENAME TO depth_staged_events;

-- Producer record bytes and wire positions are optional provenance.
ALTER TABLE depth_events ALTER COLUMN "offset" DROP NOT NULL;
ALTER TABLE depth_events ALTER COLUMN "record_bytes" DROP NOT NULL;
ALTER TABLE depth_events ALTER COLUMN "raw_record" DROP NOT NULL;
ALTER TABLE depth_staged_events ALTER COLUMN "offset" DROP NOT NULL;
ALTER TABLE depth_staged_events ALTER COLUMN "record_bytes" DROP NOT NULL;
ALTER TABLE depth_staged_events ALTER COLUMN "raw_record" DROP NOT NULL;
