class Denied(Exception):
    """A request we turn down, in words the caller can act on."""

    def __init__(self, status: int, code: str, message: str, retry: int | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.retry = status, code, message, retry


class NeedsApproval(Exception):
    """An agent asked for something the user hasn't agreed to yet. Nothing was started or charged."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message  # our own words for the agent, never an exception's details
