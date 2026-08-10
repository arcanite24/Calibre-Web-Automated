"""Typed failures exposed by external source adapters."""


class ExternalSourceError(Exception):
    """Base class for a safe, user-displayable source failure."""

    code = "source_error"


class SourceUnavailableError(ExternalSourceError):
    code = "source_unavailable"


class SourceParseError(ExternalSourceError):
    code = "source_parse_error"


class SourceItemNotFoundError(ExternalSourceError):
    code = "source_item_not_found"


class SourceAcquisitionUnavailableError(ExternalSourceError):
    code = "source_acquisition_unavailable"


class UnsafeSourceResponseError(ExternalSourceError):
    code = "unsafe_source_response"
