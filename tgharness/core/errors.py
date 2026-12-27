"""Errors with public, actionable messages only."""


class HarnessError(Exception):
    def __init__(self, code, message, next_action, *, retryable=False):
        super().__init__(message)
        self.code = code
        self.next_action = next_action
        self.retryable = retryable

    def payload(self):
        return {"type": type(self).__name__, "message": str(self), "code": self.code,
                "retryable": self.retryable, "next_action": self.next_action}


def unknown_outcome():
    return HarnessError("OUTCOME_UNKNOWN", "The operation may have completed.",
                        "Verify the destination and request ID before retrying. Do not resend automatically.")
