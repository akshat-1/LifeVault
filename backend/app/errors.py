"""Domain errors; the API layer maps these to HTTP status codes."""


class LifeVaultError(Exception):
    status_code = 400


class NotFound(LifeVaultError):
    status_code = 404


class InvalidOperation(LifeVaultError):
    status_code = 409


class AttachmentTooLarge(LifeVaultError):
    status_code = 413


class IntegrityFailure(LifeVaultError):
    """Stored bytes no longer match their SHA-256: never serve them."""

    status_code = 500
