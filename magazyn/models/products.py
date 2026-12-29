"""Modele produktow, stanow magazynowych i sprzedazy."""

from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    case,
    event,
    func,
    inspect,
    select,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import relationship

from .base import Base


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True)
    _name = Column("name", String, nullable=True)
    category = Column(String, nullable=True)
    brand = Column(String, nullable=True, default="Truelove")
    series = Column(String, nullable=True)
    color = Column(String)
    # Explicitly distinguishes single-SKU products from products with
    # XS–3XL variants.  ProductSize rows must conform to this mode.
    sizing_mode = Column(String(16), nullable=True)
    woo_product_id = Column(Integer, nullable=True)
    sizes = relationship(
        "ProductSize",
        back_populates="product",
        cascade="all, delete-orphan",
    )
    offer = relationship(
        "ProductOffer",
        back_populates="product",
        uselist=False,
        cascade="all, delete-orphan",
    )

    def __init__(self, **kwargs):
        """Initialize Product with support for legacy 'name' parameter."""
        if "name" in kwargs and "category" not in kwargs:
            kwargs["_name"] = kwargs.pop("name")
        if "_name" not in kwargs or kwargs.get("_name") is None:
            category = kwargs.get("category", "")
            brand = kwargs.get("brand", "")
            series = kwargs.get("series", "")
            parts = [part for part in [category, "dla psa", brand, series] if part]
            kwargs["_name"] = " ".join(parts) if parts else "Produkt bez nazwy"
        super().__init__(**kwargs)

    @hybrid_property
    def name(self) -> str:
        """Return full product name for backward compatibility."""
        if self.category:
            parts = [self.category, "dla psa"]
            if self.brand:
                parts.append(self.brand)
            if self.series:
                parts.append(self.series)
            return " ".join(parts)
        return self._name or ""

    @name.inplace.setter
    def _name_setter(self, value: str):
        """Set name for backward compatibility."""
        self._name = value

    @name.inplace.expression
    @classmethod
    def _name_expression(cls):
        """SQL expression for name."""
        return case(
            (
                cls.category.isnot(None) & (cls.category != ""),
                func.coalesce(cls.category, "")
                + " dla psa"
                + case((cls.brand.isnot(None) & (cls.brand != ""), " " + cls.brand), else_="")
                + case((cls.series.isnot(None) & (cls.series != ""), " " + cls.series), else_=""),
            ),
            else_=func.coalesce(cls._name, ""),
        )

    @property
    def display_name(self) -> str:
        """Return display name for UI."""
        if self.series:
            return f"{self.series} {self.category or ''}"
        if self.brand and self.category:
            return f"{self.brand} {self.category}"
        if self.category:
            return self.category
        return self._name or ""


class ProductOffer(Base):
    """Tresc oferty produktu, niezalezna od kanalu sprzedazy.

    Jedna oferta na produkt: tytul, opis i zdjecia, z ktorych pozniej
    powstaja oferty na Allegro, Ceneo i kolejnych marketplace'ach.
    Cena i stan zostaja przy rozmiarze oraz przy ofercie kanalu.
    """

    __tablename__ = "product_offers"

    id = Column(Integer, primary_key=True)
    product_id = Column(
        Integer,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    title = Column(String, nullable=False, default="")
    description_html = Column(Text, nullable=True)
    image_urls = Column(Text, nullable=True)
    source = Column(String(16), nullable=False, default="manual")
    allegro_offer_id = Column(String, nullable=True)
    updated_at = Column(String, nullable=True)

    product = relationship("Product", back_populates="offer")


class ProductSize(Base):
    __tablename__ = "product_sizes"
    __table_args__ = (Index("idx_product_sizes_product_id_size", "product_id", "size"),)

    id = Column(Integer, primary_key=True)
    product_id = Column(
        Integer,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )
    size = Column(String, nullable=False)
    quantity = Column(Integer, nullable=False, default=0)
    # Laczna wartosc zakupu sztuk aktualnie na stanie (metoda sredniej wazonej
    # kroczacej / AVCO). Srednia cena zakupu = stock_value / quantity liczona w
    # locie - NIE przechowujemy zaokraglonej sredniej, zeby uniknac dryfu.
    # Inwariant: stock_value >= 0 oraz quantity == 0 => stock_value == 0.
    stock_value = Column(Numeric(12, 2), nullable=False, default=0)
    barcode = Column(String, unique=True)
    woo_variation_id = Column(Integer, nullable=True)
    product = relationship("Product", back_populates="sizes")
    allegro_offers = relationship("AllegroOffer", back_populates="product_size")
    codes = relationship(
        "ProductSizeCode",
        back_populates="product_size",
        cascade="all, delete-orphan",
    )
    price_history = relationship(
        "AllegroPriceHistory",
        back_populates="product_size",
        cascade="all, delete-orphan",
    )

    @property
    def avg_purchase_price(self):
        """Srednia wazona cena zakupu sztuki na stanie (None gdy brak stanu)."""
        if not self.quantity:
            return None
        from decimal import Decimal

        return Decimal(str(self.stock_value or 0)) / Decimal(self.quantity)


class CodeConflictError(ValueError):
    """Kod kreskowy nalezy juz do innego rozmiaru."""

    def __init__(self, code: str, owner_id: int):
        self.code = code
        self.owner_id = owner_id
        super().__init__(f"Kod {code} jest już przypisany do innego rozmiaru (ID {owner_id}).")


class ProductSizeCode(Base):
    """Dodatkowy kod kreskowy rozmiaru (glowny jest w ``ProductSize.barcode``).

    Producent i katalog Allegro uzywaja roznych kodow dla tej samej sztuki.
    """

    __tablename__ = "product_size_codes"
    __table_args__ = (Index("idx_product_size_codes_size", "product_size_id"),)

    id = Column(Integer, primary_key=True)
    product_size_id = Column(
        Integer,
        ForeignKey("product_sizes.id", ondelete="CASCADE"),
        nullable=False,
    )
    code = Column(String, nullable=False, unique=True)
    source = Column(String(16), nullable=False, default="manual")
    created_at = Column(String, nullable=True)

    product_size = relationship("ProductSize", back_populates="codes")


@event.listens_for(ProductSize, "before_insert")
@event.listens_for(ProductSize, "before_update")
def _guard_primary_code(_mapper, connection, target) -> None:
    """Kod glowny nie moze byc kodem dodatkowym innego rozmiaru."""
    if not target.barcode or not inspect(target).attrs.barcode.history.has_changes():
        return
    owner = connection.execute(
        select(ProductSizeCode.product_size_id).where(ProductSizeCode.code == target.barcode)
    ).scalar()
    if owner is not None and owner != target.id:
        raise CodeConflictError(target.barcode, owner)


@event.listens_for(ProductSizeCode, "before_insert")
@event.listens_for(ProductSizeCode, "before_update")
def _guard_extra_code(_mapper, connection, target) -> None:
    """Kod dodatkowy nie moze byc kodem glownym innego rozmiaru."""
    owner = connection.execute(
        select(ProductSize.id).where(ProductSize.barcode == target.code)
    ).scalar()
    if owner is not None and owner != target.product_size_id:
        raise CodeConflictError(target.code, owner)


class PurchaseBatch(Base):
    """Wpis historii dostawy (jedna pozycja z faktury/dostawy).

    Sluzy WYLACZNIE jako dziennik dostaw (cena, ilosc, data, faktura,
    dostawca) na potrzeby historii i raportow. NIE jest juz uzywany do
    wyceny magazynu - wycena idzie metoda sredniej wazonej po
    ``ProductSize.stock_value`` (patrz services/stock_records.py).
    """

    __tablename__ = "purchase_batches"
    __table_args__ = (
        Index("idx_purchase_batches_product_size", "product_id", "size"),
        Index("idx_purchase_batches_barcode", "barcode"),
        Index("idx_purchase_batches_date", "purchase_date"),
    )

    id = Column(Integer, primary_key=True)
    product_id = Column(
        Integer,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )
    size = Column(String, nullable=False)
    quantity = Column(Integer, nullable=False)
    price = Column(Numeric(10, 2), nullable=False)
    purchase_date = Column(String, nullable=False)
    barcode = Column(String, nullable=True, index=True)
    invoice_number = Column(String, nullable=True)
    supplier = Column(String, nullable=True)
    notes = Column(Text, nullable=True)

    product = relationship("Product")


class Sale(Base):
    __tablename__ = "sales"
    __table_args__ = (
        Index("idx_sales_sale_date", "sale_date"),
        Index("idx_sales_order_id", "order_id"),
    )

    id = Column(Integer, primary_key=True)
    product_id = Column(
        Integer,
        ForeignKey("products.id", ondelete="SET NULL"),
        nullable=True,
    )
    size = Column(String, nullable=False)
    quantity = Column(Integer, nullable=False)
    sale_date = Column(String, nullable=False)
    purchase_cost = Column(Numeric(10, 2), nullable=False, default=0.0)
    sale_price = Column(Numeric(10, 2), nullable=False, default=0.0)
    shipping_cost = Column(Numeric(10, 2), nullable=False, default=0.0)
    commission_fee = Column(Numeric(10, 2), nullable=False, default=0.0)
    # Powiazanie z zamowieniem - pozwala policzyc REALNY koszt zakupu (FIFO,
    # cena partii z ktorej faktycznie zeszla sztuka) zamiast szacunku z
    # ostatniej dostawy. Nullable, bo starsze rekordy sprzed tej kolumny oraz
    # reczne korekty magazynu (bez zamowienia) go nie maja.
    order_id = Column(
        String,
        ForeignKey("orders.order_id", ondelete="SET NULL"),
        nullable=True,
    )
    # Ile sztuk z tej sprzedazy zostalo juz zwroconych do magazynu. Chroni
    # przed zwrotem wiecej niz sprzedano przy czesciowych/powtorzonych zwrotach
    # tego samego zamowienia (patrz services/return_stock.py).
    quantity_returned = Column(Integer, nullable=False, default=0)
    # Sztuki sprzedane przy zerowym stanie (dostawa jeszcze niewpisana).
    # Wpisanie dostawy odejmuje je od stanu (patrz services/stock_shortage.py).
    quantity_short = Column(Integer, nullable=False, default=0, server_default="0")


class ShippingThreshold(Base):
    __tablename__ = "shipping_thresholds"

    id = Column(Integer, primary_key=True)
    min_order_value = Column(Float, nullable=False)
    shipping_cost = Column(Numeric(10, 2), nullable=False)


__all__ = [
    "Product",
    "ProductSize",
    "ProductSizeCode",
    "CodeConflictError",
    "PurchaseBatch",
    "Sale",
    "ShippingThreshold",
]
