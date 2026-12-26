"""Latency summaries of a book stream for the log and the health report."""

import logging
from collections import Counter, defaultdict

from .catalog import now_ms

log = logging.getLogger(__name__)


def timing_summary(values):
    if not values:
        return None
    values.sort()
    return tuple(
        round(values[int((len(values) - 1) * fraction)], 2)
        for fraction in (0.50, 0.95, 1)
    )


def route_summary(instrument_timings, stages, counters, gaps):
    """One minute of a route's sampled latency and backlog for the health report."""
    summary = dict(at=now_ms(), gaps=gaps, invalidated=counters["books_invalidated"])
    for name in (
        "event_to_receipt_ms",
        "receipt_to_validation_ms",
        "receipt_to_publication_ms",
    ):
        values = sorted(
            value
            for metrics in instrument_timings.values()
            for value in metrics.get(name, ())
        )
        if values:
            summary[name] = [
                round(values[int((len(values) - 1) * fraction)], 2)
                for fraction in (0.5, 0.95, 0.99, 1)
            ]
            summary["samples"] = len(values)
    backlog = stages.get("kernel_recv_bytes")
    if backlog:
        summary["receive_backlog_bytes"] = max(backlog)
    return summary


def log_instrument_timings(route, instrument_timings):
    for instrument, metrics in instrument_timings.items():
        summary = {}
        for name, values in metrics.items():
            values.sort()
            summary[name] = (
                len(values),
                *(
                    round(values[int((len(values) - 1) * fraction)], 2)
                    for fraction in (0.50, 0.95, 0.99, 1)
                ),
            )
        log.info("%s depth stages route=%s stats=%s", instrument, route, summary)


class StreamTimings:
    """Latency samples and counts of one connection, reported once a minute."""

    def __init__(self, route):
        self.route = route
        self.packets = self.gaps = 0
        self.events, self.processing, self.pings = [], [], []
        self.stages = defaultdict(list)
        self.instruments = defaultdict(lambda: defaultdict(list))
        self.counters = Counter()

    def log(self, label):
        samples = (self.events, self.processing, self.pings)
        log.info(
            "%s depth %s packets=%s gaps=%s event_ms=%s processing_ms=%s "
            "ping_rtt_ms=%s stages=%s counters=%s",
            self.route,
            label,
            self.packets,
            self.gaps,
            *map(timing_summary, samples),
            {key: timing_summary(values) for key, values in self.stages.items()},
            dict(self.counters),
        )

    def summary(self):
        return route_summary(self.instruments, self.stages, self.counters, self.gaps)

    def restart(self):
        """Log the listings and start a new minute. The decoder shares these containers."""
        log_instrument_timings(self.route, self.instruments)
        self.packets = self.gaps = 0
        for samples in (
            self.events,
            self.processing,
            self.pings,
            self.stages,
            self.instruments,
            self.counters,
        ):
            samples.clear()
