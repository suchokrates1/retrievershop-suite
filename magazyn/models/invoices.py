"""Korekty faktur: kazda osobno, z wlasnym powodem."""

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text, func

from .base import Base

CORRECTION_FULL = "full"  # anulowanie albo nieodebranie: zeruje wszystko
CORRECTION_RETURN = "return"
CORRECTION_VARIANT = "variant"


class InvoiceCorrection(Base):
    """Korekta do wystawienia albo juz wystawiona (wtedy ma ``wfirma_id``).

    Wiersz powstaje razem ze zdarzeniem, ktore wymaga korekty, wiec nieudana
    proba zostaje w kolejce do ponowienia.
    """

    __tablename__ = "invoice_corrections"
    __table_args__ = (
        Index("idx_invoice_corrections_order_id", "order_id"),
        Index("idx_invoice_corrections_return_id", "return_id"),
    )

    id = Column(Integer, primary_key=True)
    order_id = Column(String, ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False)
    return_id = Column(Integer, ForeignKey("returns.id", ondelete="SET NULL"), nullable=True)
    kind = Column(String, nullable=False)
    reason = Column(Text, nullable=False, default="")
    options_json = Column(Text, nullable=True)
    wfirma_id = Column(Integer, nullable=True)
    wfirma_number = Column(String, nullable=True)
    total = Column(String, nullable=True)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    last_error = Column(Text, nullable=True)
    emailed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())


__all__ = ["CORRECTION_FULL", "CORRECTION_RETURN", "CORRECTION_VARIANT", "InvoiceCorrection"]
