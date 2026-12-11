class AuditError(RuntimeError):
    """The change cannot be audited, so it is refused: raised during the flush, the whole
    transaction is rolled back and nothing is saved. Mapped to a 500 by the app."""


class AuditSerializationError(AuditError):
    """A changed value has a type the audit log cannot store as JSON."""
