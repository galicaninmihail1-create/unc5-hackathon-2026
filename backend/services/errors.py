class DomainError(Exception):
    """An expected failure, safe to show to the client."""

    def __init__(
        self, code: str, message: str, status: int = 409, *, retry_after: int = 60
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retry_after = retry_after


def not_found(resource: str) -> DomainError:
    return DomainError("not_found", f"Не удалось найти ресурс «{resource}».", 404)
