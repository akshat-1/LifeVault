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


class VaultStateError(LifeVaultError):
    """Operation not valid in the current vault state (e.g. create when one exists)."""

    status_code = 409


class VaultLocked(LifeVaultError):
    status_code = 423


class MasterKeyFormatError(LifeVaultError):
    """The Master Key text is malformed or fails its checksum (caught before any decryption)."""

    status_code = 400


class WrongKeyError(LifeVaultError):
    """A well-formed key or passphrase that does not unlock this vault."""

    status_code = 401


class ContainerFormatError(LifeVaultError):
    """Not a valid PVLT v2 file (bad magic, version, flags or header)."""

    status_code = 400


class AuthenticationFailed(LifeVaultError):
    """AEAD verification failed: the file was modified or corrupted."""

    status_code = 422
