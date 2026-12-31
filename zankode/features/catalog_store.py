# -*- coding: utf-8 -*-
"""Catalog persistence: plans, products and categories.

Extracted from :mod:`zankode.storage`, which re-exports every name here.
"""

from __future__ import annotations

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import (
    _PLAN_COLS_SQL,
    _PLAN_FROM_SQL,
    _PLAN_ORDER_SQL,
    _insert_returning_id,
    _row_get,
    db,
    now,
)

def active_plans():
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} "
            "WHERE p.is_active=1 AND (p.product_id IS NULL OR COALESCE(pr.is_active,1)=1) "
            + _PLAN_ORDER_SQL
        ).fetchall()

def all_plans():
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} " + _PLAN_ORDER_SQL
        ).fetchall()

def get_plan(pid: int):
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} WHERE p.id=?",
            (int(pid),),
        ).fetchone()

def plan_display_title(plan) -> str:
    """Human title of a plan = product title + optional variant label."""
    if not plan:
        return ""
    title = str(_row_get(plan, "title", "") or "")
    product_title = str(_row_get(plan, "product_title", "") or "")
    product_id = _row_get(plan, "product_id", 0)
    if not product_title and product_id:
        pr = get_product(int(product_id))
        product_title = str(pr["title"] or "") if pr else ""
    if product_title and title and title != product_title:
        return f"{product_title} — {title}"
    return product_title or title


# ----------------------- Catalog: categories & products -----------------------

def list_plan_categories(active_only: bool = False):
    with db() as c:
        where = " WHERE is_active=1" if active_only else ""
        return c.execute(
            f"SELECT * FROM plan_categories{where} ORDER BY sort_order, id"
        ).fetchall()

def get_plan_category(cid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM plan_categories WHERE id=?", (int(cid),)
        ).fetchone()

def create_plan_category(title: str) -> int:
    n = now()
    with db() as c:
        row = c.execute(
            "SELECT COALESCE(MAX(sort_order),0) m FROM plan_categories"
        ).fetchone()
        sort_order = int(row["m"] or 0) + 1
        return _insert_returning_id(
            c,
            "INSERT INTO plan_categories(title,sort_order,is_active,created_at,updated_at) "
            "VALUES(?,?,1,?,?)",
            (str(title)[:100], sort_order, n, n),
        )

def update_plan_category(cid: int, *, title: Optional[str] = None,
                         is_active: Optional[int] = None,
                         sort_order: Optional[int] = None) -> bool:
    fields, vals = [], []
    if title is not None:
        fields.append("title=?")
        vals.append(str(title)[:100])
    if is_active is not None:
        fields.append("is_active=?")
        vals.append(1 if is_active else 0)
    if sort_order is not None:
        fields.append("sort_order=?")
        vals.append(int(sort_order))
    if not fields:
        return False
    fields.append("updated_at=?")
    vals.append(now())
    vals.append(int(cid))
    with db() as c:
        cur = c.execute(
            f"UPDATE plan_categories SET {', '.join(fields)} WHERE id=?", vals
        )
        return cur.rowcount > 0

def delete_plan_category(cid: int) -> bool:
    with db() as c:
        c.execute("UPDATE products SET category_id=NULL,updated_at=? WHERE category_id=?",
                  (now(), int(cid)))
        cur = c.execute("DELETE FROM plan_categories WHERE id=?", (int(cid),))
        return cur.rowcount > 0

def move_plan_category(cid: int, direction: int) -> bool:
    """Swap sort_order with the neighbouring category (direction -1 up, +1 down)."""
    items = list_plan_categories()
    idx = next((i for i, r in enumerate(items) if int(r["id"]) == int(cid)), None)
    if idx is None:
        return False
    other = idx + (1 if direction > 0 else -1)
    if other < 0 or other >= len(items):
        return False
    n = now()
    # Normalize first so equal sort_order values still swap deterministically.
    order = [int(r["id"]) for r in items]
    order[idx], order[other] = order[other], order[idx]
    with db() as c:
        for pos, row_id in enumerate(order, start=1):
            c.execute(
                "UPDATE plan_categories SET sort_order=?,updated_at=? WHERE id=?",
                (pos, n, row_id),
            )
    return True


def list_products(active_only: bool = False, category_id: Optional[int] = None):
    where, params = [], []
    if active_only:
        where.append("pr.is_active=1")
    if category_id == 0:
        where.append("pr.category_id IS NULL")
    elif category_id is not None:
        where.append("pr.category_id=?")
        params.append(int(category_id))
    sql = (
        "SELECT pr.*, pc.title AS category_title "
        "FROM products pr LEFT JOIN plan_categories pc ON pc.id=pr.category_id "
        + ("WHERE " + " AND ".join(where) + " " if where else "")
        + "ORDER BY pr.sort_order, pr.id"
    )
    with db() as c:
        return c.execute(sql, params).fetchall()

def get_product(pid: int):
    with db() as c:
        return c.execute(
            "SELECT pr.*, pc.title AS category_title "
            "FROM products pr LEFT JOIN plan_categories pc ON pc.id=pr.category_id "
            "WHERE pr.id=?",
            (int(pid),),
        ).fetchone()

def create_product(title: str, *, category_id: Optional[int] = None,
                   kind: str = "vpn", description: str = "") -> int:
    n = now()
    kind = kind if kind in PLAN_KINDS else "vpn"
    with db() as c:
        row = c.execute("SELECT COALESCE(MAX(sort_order),0) m FROM products").fetchone()
        sort_order = int(row["m"] or 0) + 1
        return _insert_returning_id(
            c,
            "INSERT INTO products(title,category_id,kind,description,is_active,sort_order,created_at,updated_at) "
            "VALUES(?,?,?,?,1,?,?,?)",
            (str(title)[:200], category_id, kind, str(description or "")[:2000], sort_order, n, n),
        )

def update_product(pid: int, *, title: Optional[str] = None,
                   category_id="keep",
                   kind: Optional[str] = None,
                   description: Optional[str] = None,
                   is_active: Optional[int] = None) -> bool:
    fields, vals = [], []
    if title is not None:
        fields.append("title=?")
        vals.append(str(title)[:200])
    if category_id != "keep":
        fields.append("category_id=?")
        vals.append(int(category_id) if category_id else None)
    if kind is not None:
        fields.append("kind=?")
        vals.append(kind if kind in PLAN_KINDS else "vpn")
    if description is not None:
        fields.append("description=?")
        vals.append(str(description)[:2000])
    if is_active is not None:
        fields.append("is_active=?")
        vals.append(1 if is_active else 0)
    if not fields:
        return False
    fields.append("updated_at=?")
    vals.append(now())
    vals.append(int(pid))
    with db() as c:
        cur = c.execute(f"UPDATE products SET {', '.join(fields)} WHERE id=?", vals)
        return cur.rowcount > 0

def products_with_plans(active_only: bool = True, category_id: Optional[int] = None):
    """Products that have at least one active plan, ordered for the catalog."""
    where: list[str] = []
    if active_only:
        where.append("pr.is_active=1")
    params: list[Any] = []
    if category_id == 0:
        where.append("pr.category_id IS NULL")
    elif category_id is not None:
        where.append("pr.category_id=?")
        params.append(int(category_id))
    where_sql = ("WHERE " + " AND ".join(where) + " ") if where else "WHERE "
    with db() as c:
        return c.execute(
            "SELECT pr.*, pc.title AS category_title, "
            "(SELECT COUNT(*) FROM plans p WHERE p.product_id=pr.id AND p.is_active=1) plan_count "
            "FROM products pr LEFT JOIN plan_categories pc ON pc.id=pr.category_id "
            + where_sql +
            "AND EXISTS(SELECT 1 FROM plans p WHERE p.product_id=pr.id AND p.is_active=1) "
            "ORDER BY pr.sort_order, pr.id",
            params,
        ).fetchall()

def plans_for_product(product_id: int, active_only: bool = True):
    where = ["p.product_id=?"]
    if active_only:
        where.append("p.is_active=1")
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} WHERE " + " AND ".join(where) +
            " ORDER BY p.price, p.id",
            (int(product_id),),
        ).fetchall()

def orphan_active_plans():
    """Active plans not attached to any product (legacy/manual inserts)."""
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} "
            "WHERE p.is_active=1 AND p.product_id IS NULL ORDER BY p.id"
        ).fetchall()

def catalog_categories():
    """Active categories plus uncategorized products for the user catalog."""
    cats = list_plan_categories(active_only=True)
    out = []
    for cat in cats:
        items = products_with_plans(active_only=True, category_id=int(cat["id"]))
        if items:
            out.append({"id": int(cat["id"]), "title": str(cat["title"]), "products": items})
    loose = products_with_plans(active_only=True, category_id=0)
    if loose:
        out.append({"id": 0, "title": "سایر", "products": loose})
    return out
