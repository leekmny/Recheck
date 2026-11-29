class AdapterError(RuntimeError):
    """Stable failure category independent of local paths and provider error bodies."""

    def __init__(self, code: str, message: str | None = None):
        super().__init__(message or code)
        self.code = code
