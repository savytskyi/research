"""Manual data recovery: failed-download tracking and manual file ingestion (docs/data-recovery.md)."""


class RecoveryError(Exception):
    """A rejected file or failed step, with the stage and reason shown to the operator."""

    def __init__(self, stage, reason, message, detail=None):
        super().__init__(message)
        self.stage, self.reason, self.message, self.detail = (
            stage,
            reason,
            message,
            detail,
        )
