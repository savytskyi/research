"""The catalog of signals, outcomes and execution models of the public library and plugins."""

import re

from backend.analytics.events.reactions.study import StudyError

from .model import KINDS, ExecutionModel, Outcome, Signal
from .timeline import TIMEFRAMES

NAME = re.compile(r"^[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)+$")


class Registry:
    def __init__(self):
        self.signals = {}
        self.outcomes = {}
        self.executions = {}
        self.owners = {}
        self.extensions = []

    def scoped(self, owner):
        """A view for one plugin. Its IDs must start with the plugin ID."""
        return Scope(self, owner)

    def signal(self, definition, owner="core"):
        if (
            not isinstance(definition, Signal)
            or definition.kind not in KINDS
            or not callable(definition.evaluate)
            or set(definition.timeframes) - TIMEFRAMES.keys()
        ):
            raise ValueError("Invalid signal definition")
        self._add(self.signals, definition, owner)

    def outcome(self, definition, owner="core"):
        if not isinstance(definition, Outcome) or not callable(definition.evaluate):
            raise ValueError("Invalid outcome definition")
        self._add(self.outcomes, definition, owner)

    def execution(self, definition, owner="core"):
        if not isinstance(definition, ExecutionModel) or not callable(definition.price):
            raise ValueError("Invalid execution model")
        self._add(self.executions, definition, owner)

    def _add(self, table, definition, owner):
        if not isinstance(definition.id, str) or not NAME.match(definition.id):
            raise ValueError("Registered IDs need a lowercase namespace")
        if owner != "core" and not definition.id.startswith(owner + "."):
            raise ValueError(f"{definition.id} is outside the {owner} namespace")
        if definition.id in self.owners:
            raise ValueError(f"{definition.id} is already registered")
        names = [p.name for p in definition.params]
        if len(set(names)) != len(names):
            raise ValueError(f"{definition.id} repeats a parameter")
        for param in definition.params:
            param.parse(param.default)
        table[definition.id] = definition
        self.owners[definition.id] = owner

    def remove(self, owner):
        for key in [key for key, value in self.owners.items() if value == owner]:
            self.signals.pop(key, None)
            self.outcomes.pop(key, None)
            self.executions.pop(key, None)
            del self.owners[key]

    def find(self, table, key):
        if key not in table:
            kind = "signal" if table is self.signals else "outcome" if table is self.outcomes else "execution model"  # fmt: skip
            raise StudyError(f"Unknown {kind}: {key}")
        return table[key]

    def describe(self):
        def rows(table):
            return [
                dict(table[key].describe(), owner=self.owners[key])
                for key in sorted(table)
            ]

        return dict(
            version=1,
            signals=rows(self.signals),
            outcomes=rows(self.outcomes),
            executions=rows(self.executions),
            extensions=self.extensions,
        )


class Scope:
    def __init__(self, registry, owner):
        self._registry, self.owner = registry, owner

    def signal(self, definition):
        self._registry.signal(definition, self.owner)

    def outcome(self, definition):
        self._registry.outcome(definition, self.owner)

    def execution(self, definition):
        self._registry.execution(definition, self.owner)


def public_registry():
    from ..strategies import execution
    from . import fundamental, outcomes, technical

    registry = Registry()
    for module in (technical, fundamental, outcomes, execution):
        module.register(registry)
    return registry
