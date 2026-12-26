"""Summarise a pytest JUnit XML report: total time, slowest files and tests, counts by outcome, failures and skips.

    pytest -m "not live" -n 4 --junitxml=report.xml && python tests/report.py report.xml [--top 15]

Standard library only. Times are per test (setup + call + teardown); with -n they add up to more than the wall time.
"""

import argparse
from collections import Counter, defaultdict
import xml.etree.ElementTree as ET


def load(path):
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    cases = []
    for suite in suites:
        for case in suite.iter("testcase"):
            outcome = "passed"
            message = ""
            for tag in ("failure", "error", "skipped"):
                node = case.find(tag)
                if node is not None:
                    outcome = "failed" if tag == "failure" else tag
                    message = (
                        (node.get("message") or "").splitlines()[0][:160]
                        if node.get("message")
                        else ""
                    )
                    break
            classname = case.get("classname", "")
            module = (
                classname.split(".")[1]
                if classname.startswith("tests.")
                else classname.split(".")[0]
            )
            cases.append(
                {
                    "id": f"{classname}::{case.get('name')}",
                    "file": module,
                    "time": float(case.get("time") or 0),
                    "outcome": outcome,
                    "message": message,
                }
            )
    wall = sum(float(s.get("time") or 0) for s in suites)
    return cases, wall


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report")
    parser.add_argument("--top", type=int, default=15)
    args = parser.parse_args(argv)
    cases, wall = load(args.report)
    per_file = defaultdict(float)
    for case in cases:
        per_file[case["file"]] += case["time"]
    outcomes = Counter(case["outcome"] for case in cases)
    print(
        f"{len(cases)} tests, wall {wall:.1f}s, summed test time {sum(per_file.values()):.1f}s"
    )
    print("outcomes: " + ", ".join(f"{n} {o}" for o, n in outcomes.most_common()))
    print(f"\nslowest files (top {args.top}):")
    for name, seconds in sorted(per_file.items(), key=lambda kv: -kv[1])[: args.top]:
        print(f"  {seconds:8.2f}s  {name}")
    print(f"\nslowest tests (top {args.top}):")
    for case in sorted(cases, key=lambda c: -c["time"])[: args.top]:
        print(f"  {case['time']:8.2f}s  {case['id']}")
    for outcome in ("failed", "error", "skipped"):
        selected = [c for c in cases if c["outcome"] == outcome]
        if selected:
            print(f"\n{outcome} ({len(selected)}):")
            reasons = (
                Counter(c["message"] for c in selected)
                if outcome == "skipped"
                else None
            )
            if reasons:
                for message, count in reasons.most_common(args.top):
                    print(f"  {count:4d}x {message}")
            else:
                for case in selected:
                    print(f"  {case['id']}: {case['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
