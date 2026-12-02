class DomainError(Exception):
    """An expected failure, safe to show to the client."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def not_found(resource: str) -> DomainError:
    return DomainError("not_found", f"Не удалось найти ресурс «{resource}».", 404)
