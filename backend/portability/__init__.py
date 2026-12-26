"""Storage inventory, backup, restore and adoption of existing storage (docs/disaster-recovery.md)."""


class PortabilityError(ValueError):
    """An operation was refused or failed. The message is safe to show and never contains a credential."""
