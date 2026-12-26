"""Parse historical AOGR snapshots already held locally."""

from html.parser import HTMLParser
import re

import pandas as pd

TARGET_CLASSES = {"rc-date", "tc-tot-curr", "rc-oik", "rc-gas", "rc-misc"}


class _SpanCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.span_depth = 0
        self.active = []
        self.values = {name: [] for name in TARGET_CLASSES}

    def handle_starttag(self, tag, attrs):
        if tag.casefold() != "span":
            return
        self.span_depth += 1
        classes = dict(attrs).get("class", "").split()
        for class_name in TARGET_CLASSES.intersection(classes):
            self.active.append(
                {
                    "class": class_name,
                    "depth": self.span_depth,
                    "text": [],
                }
            )

    def handle_data(self, data):
        for item in self.active:
            item["text"].append(data)

    def handle_endtag(self, tag):
        if tag.casefold() != "span":
            return
        closing = [item for item in self.active if item["depth"] == self.span_depth]
        for item in closing:
            text = " ".join("".join(item["text"]).split())
            self.values[item["class"]].append(text)
            self.active.remove(item)
        self.span_depth -= 1


def _last_integer(value):
    # AOGR normally uses commas, but at least one archived value uses a dot as
    # the thousands separator (``1.053``). Rig counts are always integers.
    numbers = re.findall(r"-?\d[\d,.]*", str(value))
    if not numbers:
        return pd.NA
    return int(numbers[-1].replace(",", "").replace(".", ""))


def parse_aogr_html(content):
    parser = _SpanCollector()
    parser.feed(content.decode("utf-8", errors="replace"))
    values = parser.values
    lengths = {name: len(items) for name, items in values.items()}
    if not lengths["rc-date"] or len(set(lengths.values())) != 1:
        raise RuntimeError(f"Rig-count HTML schema changed: extracted counts={lengths}")

    frame = pd.DataFrame(
        {
            "observation_date": pd.to_datetime(values["rc-date"], errors="coerce"),
            "total_rigs": [_last_integer(value) for value in values["tc-tot-curr"]],
            "oil_rigs": [_last_integer(value) for value in values["rc-oik"]],
            "gas_rigs": [_last_integer(value) for value in values["rc-gas"]],
            "misc_rigs": [_last_integer(value) for value in values["rc-misc"]],
        }
    )
    if frame["observation_date"].isna().any():
        raise RuntimeError("Rig-count page contains unparseable dates")
    numeric = ["total_rigs", "oil_rigs", "gas_rigs", "misc_rigs"]
    if frame[numeric].isna().any().any():
        raise RuntimeError("Rig-count page contains unparseable values")
    # AOGR has a small number of historical transcription inconsistencies in
    # the category breakdown. Preserve the published values and expose the
    # residual instead of silently changing a source value or aborting the
    # entire history sync.
    frame["component_residual_rigs"] = frame["total_rigs"] - frame[
        ["oil_rigs", "gas_rigs", "misc_rigs"]
    ].sum(axis=1)

    frame["observation_date"] = frame["observation_date"].dt.strftime("%Y-%m-%d")
    return frame.sort_values("observation_date").reset_index(drop=True)
