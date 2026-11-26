from decimal import Decimal
from html import escape

from sqlalchemy.orm import Session

from app.models import Product, QuoteDraft, QuoteItem


def create_quote_draft(
    session: Session,
    conversation_id: int,
    product_quantities: list[tuple[int, int]],
    buyer_fields: dict,
    confirmed: bool,
) -> QuoteDraft:
    if not confirmed or not product_quantities:
        raise ValueError("Product and quantity require explicit customer confirmation")

    products: list[tuple[Product, int]] = []
    for product_id, quantity in product_quantities:
        if quantity < 1:
            raise ValueError("Quantity must be positive")
        product = session.get(Product, product_id)
        if product is None:
            raise LookupError("Unknown product")
        attributes = product.attributes if isinstance(product.attributes, dict) else {}
        if (
            attributes.get("catalog_source") == "softline_yml"
            and attributes.get("available") is False
        ):
            raise ValueError("Product is unavailable")
        products.append((product, quantity))

    subtotal = Decimal("0")
    draft = QuoteDraft(
        conversation_id=conversation_id,
        status="draft",
        buyer_fields=buyer_fields,
    )
    session.add(draft)
    session.flush()

    rows: list[tuple[str, str, int, Decimal | None, Decimal | None]] = []
    for product, quantity in products:
        unit = product.price
        line = unit * quantity if unit is not None else None
        if line is not None:
            subtotal += line
        item = QuoteItem(
            quote_id=draft.id,
            product_id=product.id,
            sku=product.sku,
            title=product.title,
            quantity=quantity,
            unit_price=unit,
            line_total=line,
        )
        session.add(item)
        rows.append((product.sku or "", product.title, quantity, unit, line))

    vat = None
    grand_total = subtotal if all(line is not None for *_, line in rows) else None
    draft.subtotal = subtotal if all(line is not None for *_, line in rows) else None
    draft.vat = vat
    draft.grand_total = grand_total

    table_rows = "".join(
        "<tr>"
        f"<td>{escape(sku)}</td>"
        f"<td>{escape(title)}</td>"
        f"<td>{quantity}</td>"
        f"<td>{unit if unit is not None else 'unknown'}</td>"
        f"<td>{line if line is not None else 'unknown'}</td>"
        "</tr>"
        for sku, title, quantity, unit, line in rows
    )
    draft.preview_html = (
        "<html><body>"
        "<h1>Черновик коммерческого предложения</h1>"
        "<p>VAT, payment, delivery and validity require manager input</p>"
        "<p>Status: requires manager input</p>"
        "<table><tr><th>Артикул</th><th>Наименование</th>"
        "<th>Кол-во</th><th>Цена</th><th>Сумма</th></tr>"
        f"{table_rows}</table>"
        f"<p>Итого: {grand_total if grand_total is not None else 'unknown'}</p>"
        "</body></html>"
    )
    session.commit()
    return draft
