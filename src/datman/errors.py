"""Exceptions raised by datman."""


class DatmanError(Exception):
    """Base class for every datman error."""


class ConfigError(DatmanError):
    """The configuration is missing or unusable (no local root, unknown project, ...)."""


class NotARootError(DatmanError):
    """The directory has not been initialised as a datman root."""


class RemoteUnavailable(DatmanError):
    """The remote root is not configured or cannot be reached."""


class EntryNotFound(DatmanError, LookupError):
    """No entry matches the given id."""


class AmbiguousId(DatmanError, LookupError):
    """Several entries match the given id prefix."""


class SealedError(DatmanError):
    """An operation tried to change something that is already sealed."""


class IntegrityError(DatmanError):
    """Content does not match its recorded checksum."""


class ConflictError(DatmanError):
    """Two roots hold different content under the same entry id."""


class DatmanWarning(UserWarning):
    """Something the user should know about that did not stop the operation."""
