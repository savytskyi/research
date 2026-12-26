"""Parse the CSV snapshots consumed by energy dataset adapters."""

import csv
import io


def rows(content):
    return list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
