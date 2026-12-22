"""Idempotently import the reviewed Printing AI Agent master workbook.

The importer does not invent prices. It loads the product catalog into `products`
and publishes the workbook rows as one approved internal knowledge reference so the
customer agent can use sizes/specs/questions while respecting rows marked Needs Review.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

import database as db
from config import settings

CATALOG_TITLE = "Printing AI Agent Master Product Catalog"
GUIDE_TITLE = "Printing AI Agent AI Field Guide"


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _rows(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    workbook = load_workbook(path, data_only=True, read_only=True)
    if "Products_Master" not in workbook.sheetnames:
        raise ValueError("Workbook is missing Products_Master")

    sheet = workbook["Products_Master"]
    rows_iter = sheet.iter_rows(values_only=True)
    headers = [str(v).strip() if v is not None else "" for v in next(rows_iter)]
    products: list[dict[str, Any]] = []
    for values in rows_iter:
        row = {headers[i]: _clean(values[i]) for i in range(min(len(headers), len(values)))}
        if not row.get("Product") or row.get("Active") is False:
            continue
        products.append(row)

    guide_rows: list[dict[str, Any]] = []
    if "AI_Field_Guide" in workbook.sheetnames:
        guide = workbook["AI_Field_Guide"]
        for field, purpose, *_ in guide.iter_rows(min_row=2, values_only=True):
            if field and purpose:
                guide_rows.append({"field": str(field).strip(), "purpose": str(purpose).strip()})
    return products, guide_rows


def _catalog_text(rows: list[dict[str, Any]]) -> str:
    lines = [
        "Printing AI Agent product catalog imported from the admin-supplied master workbook.",
        "Use the listed facts as shop reference. Missing fields are unknown: do not invent them.",
        "Rows marked Needs Review are internal only and must NOT be presented as confirmed to customers.",
        "Rows marked Draft may be used for the facts that are explicitly present, but do not infer missing specifications.",
        "",
    ]
    for row in rows:
        fields = [
            f"ID={row.get('Product_ID')}",
            f"Category={row.get('Category')}",
            f"Product={row.get('Product')}",
            f"Size={row.get('Size')}",
            f"Material/Paper={row.get('Material_Paper')}",
            f"GSM/Thickness={row.get('GSM_Thickness')}",
            f"Color Options={row.get('Color_Options')}",
            f"Sides={row.get('Sides')}",
            f"Min Qty={row.get('Min_Qty')}",
            f"Unit={row.get('Unit')}",
            f"Lead Time Days={row.get('Lead_Time_Days')}",
            f"Design Required={row.get('Design_Required')}",
            f"Customer Question={row.get('Customer_Question')}",
            f"AI Notes={row.get('AI_Notes')}",
            f"Status={row.get('Status')}",
        ]
        lines.append(" | ".join(part for part in fields if not part.endswith("=None")))
    return "\n".join(lines)


def _replace_named_knowledge(title: str, content: str, category: str) -> int:
    matches = [
        item for item in db.get_active_knowledge(limit=10000)
        if (item.get("title") or "").strip() == title
    ]
    for item in matches:
        if (item.get("content") or "") == content and (item.get("category") or "") == category:
            return int(item["id"])
    for item in matches:
        db.deactivate_knowledge(int(item["id"]))
    return db.save_knowledge(content=content, created_by="Master Data Import", category=category, title=title)


def import_master(path: Path) -> dict[str, int]:
    if not path.is_file():
        raise FileNotFoundError(path)
    db.init_db()
    rows, guide_rows = _rows(path)
    if not rows:
        raise ValueError("Products_Master has no active product rows")

    by_product: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_product[str(row["Product"])].append(row)

    now = db.now_iso()
    conn = db.get_connection()
    try:
        for product_name, variants in by_product.items():
            summary = {
                "source": "master_catalog.xlsx",
                "category": variants[0].get("Category"),
                "variants": [
                    {
                        "size": v.get("Size"),
                        "material_paper": v.get("Material_Paper"),
                        "gsm_thickness": v.get("GSM_Thickness"),
                        "color_options": v.get("Color_Options"),
                        "sides": v.get("Sides"),
                        "customer_question": v.get("Customer_Question"),
                        "ai_notes": v.get("AI_Notes"),
                        "status": v.get("Status"),
                    }
                    for v in variants
                ],
            }
            conn.execute(
                """
                INSERT INTO products(name, description, active, created_at, updated_at)
                VALUES (?, ?, 1, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    description=excluded.description,
                    active=1,
                    updated_at=excluded.updated_at
                """,
                (product_name, json.dumps(summary, ensure_ascii=False), now, now),
            )
        conn.commit()
    finally:
        conn.close()

    catalog_id = _replace_named_knowledge(CATALOG_TITLE, _catalog_text(rows), "product_catalog")
    guide_id = 0
    if guide_rows:
        guide_text = "\n".join(f"{r['field']}: {r['purpose']}" for r in guide_rows)
        guide_id = _replace_named_knowledge(GUIDE_TITLE, guide_text, "ai_field_guide")

    return {
        "product_variants": len(rows),
        "unique_products": len(by_product),
        "catalog_knowledge_id": catalog_id,
        "guide_knowledge_id": guide_id,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--file",
        default=str(Path(__file__).resolve().parent / "reference" / "master_catalog.xlsx"),
        help="Path to the reviewed master workbook",
    )
    parser.add_argument("--database-url", help="Optional PostgreSQL URL override")
    args = parser.parse_args()

    if args.database_url:
        db.DATABASE_URL = args.database_url.strip()
        settings.database_url = db.DATABASE_URL

    result = import_master(Path(args.file).expanduser().resolve())
    print("MASTER DATA IMPORTED")
    for key, value in result.items():
        print(f"- {key}: {value}")
    print("- approved_prices_added: 0 (the workbook contains no approved price rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
