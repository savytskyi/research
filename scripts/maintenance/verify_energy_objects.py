"""Verify energy publication objects: every data/energy/objects/<sha256>.json must hash to its name.

REPORT-ONLY by default (read-only; exit status 1 when an object is damaged). Publications already re-hash a rotating
1/16 of the reused objects each day and repair a mismatch from the payload (energy/prepared.py write_object), and
every reader refuses an object whose checksum does not match; this checks the whole store at once (110k objects:
~13 min of reads on the external HDD, so run it off-hours).

--remove-damaged deletes objects whose content does not match their name. A damaged object is already unreadable
(the web server and the assessment refuse it); once removed, the next energy publication writes it again.

    /usr/bin/python3 maintenance/verify_energy_objects.py [--root DIR] [--sample N] [--remove-damaged]
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import re
import sys
import time
from backend.common.paths import ROOT

NAME = re.compile(r"^[a-f0-9]{64}\.json$")


def verify(root, sample=None, remove=False, out=sys.stdout):
    directory = Path(root) / "data/energy/objects"
    names = (
        sorted(n for n in os.listdir(directory) if NAME.match(n))
        if directory.is_dir()
        else []
    )
    if sample and sample < len(names):
        names = random.sample(names, sample)
    damaged, started = [], time.monotonic()
    for name in names:
        path = directory / name
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except FileNotFoundError:  # collected by storage_gc meanwhile
            continue
        if digest != name[:-5]:
            damaged.append(name)
            if remove:
                path.unlink(missing_ok=True)
    result = dict(
        checked=len(names),
        damaged=damaged,
        removed=damaged if remove else [],
        seconds=round(time.monotonic() - started, 1),
    )
    print(json.dumps(result), file=out)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--sample", type=int)
    parser.add_argument("--remove-damaged", action="store_true")
    args = parser.parse_args(argv)
    return 1 if verify(args.root, args.sample, args.remove_damaged)["damaged"] else 0


if __name__ == "__main__":
    sys.exit(main())
