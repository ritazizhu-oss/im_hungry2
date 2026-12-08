# filename: database.py
# Purpose: SQLite persistence for fridge inventory and calendar meal plans.

from __future__ import annotations

import json
import sqlite3
from datetime import date

DB_FILE = "app_data.db"

# Items expiring within this many days are flagged "soon"
EXPIRY_SOON_DAYS = 3


def get_conn():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS fridge_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            quantity REAL DEFAULT 1,
            unit TEXT DEFAULT '',
            category TEXT DEFAULT 'other',
            expiry_date TEXT,
            added_at TEXT DEFAULT (date('now'))
        );
        CREATE TABLE IF NOT EXISTS meal_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL UNIQUE,
            plan_type TEXT NOT NULL CHECK (plan_type IN ('eat_out', 'cook', 'buy_cook')),
            title TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            ingredients TEXT DEFAULT '[]',
            status TEXT DEFAULT 'planned'
        );
        CREATE TABLE IF NOT EXISTS recipe_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dish TEXT NOT NULL,
            source TEXT DEFAULT 'suggestion',
            created_at TEXT DEFAULT (date('now'))
        );
    """)
    conn.commit()
    conn.close()


# === FRIDGE ===

def _expiry_status(expiry_date: str | None) -> str:
    if not expiry_date:
        return "ok"
    try:
        days_left = (date.fromisoformat(expiry_date) - date.today()).days
    except ValueError:
        return "ok"
    if days_left < 0:
        return "expired"
    if days_left <= EXPIRY_SOON_DAYS:
        return "soon"
    return "ok"


def _item_to_dict(row) -> dict:
    item = dict(row)
    item["expiry_status"] = _expiry_status(item.get("expiry_date"))
    return item


def list_fridge_items() -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM fridge_items ORDER BY expiry_date IS NULL, expiry_date, name"
    ).fetchall()
    conn.close()
    return [_item_to_dict(r) for r in rows]


def add_fridge_item(name, quantity=1, unit="", category="other", expiry_date=None) -> dict:
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO fridge_items (name, quantity, unit, category, expiry_date) VALUES (?, ?, ?, ?, ?)",
        (name.strip(), quantity, unit, category, expiry_date or None),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM fridge_items WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    return _item_to_dict(row)


def update_fridge_item(item_id, name, quantity, unit, category, expiry_date) -> dict | None:
    conn = get_conn()
    conn.execute(
        "UPDATE fridge_items SET name=?, quantity=?, unit=?, category=?, expiry_date=? WHERE id=?",
        (name.strip(), quantity, unit, category, expiry_date or None, item_id),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM fridge_items WHERE id = ?", (item_id,)).fetchone()
    conn.close()
    return _item_to_dict(row) if row else None


def delete_fridge_item(item_id) -> bool:
    conn = get_conn()
    cur = conn.execute("DELETE FROM fridge_items WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def consume_fridge_items(names: list[str]) -> list[str]:
    """Remove one unit of each named item (case-insensitive); drop the row at zero.
    Returns the names actually deducted."""
    conn = get_conn()
    consumed = []
    for name in names:
        row = conn.execute(
            "SELECT id, quantity, name FROM fridge_items WHERE lower(name) = lower(?)",
            (name.strip(),),
        ).fetchone()
        if not row:
            continue
        if row["quantity"] and row["quantity"] > 1:
            conn.execute("UPDATE fridge_items SET quantity = quantity - 1 WHERE id = ?", (row["id"],))
        else:
            conn.execute("DELETE FROM fridge_items WHERE id = ?", (row["id"],))
        consumed.append(row["name"])
    conn.commit()
    conn.close()
    return consumed


# === RECIPE HISTORY ===

def add_recipe_history(dish: str, source: str = "suggestion"):
    if not dish or not dish.strip():
        return
    conn = get_conn()
    conn.execute("INSERT INTO recipe_history (dish, source) VALUES (?, ?)", (dish.strip(), source))
    conn.commit()
    conn.close()


def recent_dishes(days: int = 7) -> list[str]:
    """Distinct dishes suggested or planned within the last N days (planned meals count too)."""
    conn = get_conn()
    rows = conn.execute(
        """SELECT dish FROM recipe_history WHERE created_at >= date('now', ?)
           UNION
           SELECT title FROM meal_plans WHERE title != '' AND date >= date('now', ?)""",
        (f"-{days} days", f"-{days} days"),
    ).fetchall()
    conn.close()
    return sorted({r[0] for r in rows})


# === MEAL PLANS ===

def _plan_to_dict(row) -> dict:
    plan = dict(row)
    try:
        plan["ingredients"] = json.loads(plan.get("ingredients") or "[]")
    except json.JSONDecodeError:
        plan["ingredients"] = []
    return plan


def list_plans(start: str, end: str) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM meal_plans WHERE date BETWEEN ? AND ? ORDER BY date", (start, end)
    ).fetchall()
    conn.close()
    return [_plan_to_dict(r) for r in rows]


def get_plan(plan_date: str) -> dict | None:
    conn = get_conn()
    row = conn.execute("SELECT * FROM meal_plans WHERE date = ?", (plan_date,)).fetchone()
    conn.close()
    return _plan_to_dict(row) if row else None


def upsert_plan(plan_date, plan_type, title="", notes="", ingredients=None) -> dict:
    conn = get_conn()
    conn.execute(
        """INSERT INTO meal_plans (date, plan_type, title, notes, ingredients, status)
           VALUES (?, ?, ?, ?, ?, 'planned')
           ON CONFLICT(date) DO UPDATE SET
               plan_type=excluded.plan_type, title=excluded.title,
               notes=excluded.notes, ingredients=excluded.ingredients, status='planned'""",
        (plan_date, plan_type, title, notes, json.dumps(ingredients or [])),
    )
    conn.commit()
    conn.close()
    return get_plan(plan_date)


def set_plan_ingredients(plan_date: str, ingredients: list) -> None:
    conn = get_conn()
    conn.execute("UPDATE meal_plans SET ingredients = ? WHERE date = ?", (json.dumps(ingredients), plan_date))
    conn.commit()
    conn.close()


def delete_plan(plan_date: str) -> bool:
    conn = get_conn()
    cur = conn.execute("DELETE FROM meal_plans WHERE date = ?", (plan_date,))
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def complete_plan(plan_date: str) -> dict | None:
    """Mark a plan as eaten. For cook-type plans, deduct the fridge ingredients used."""
    plan = get_plan(plan_date)
    if not plan:
        return None
    consumed = []
    if plan["plan_type"] in ("cook", "buy_cook"):
        fridge_names = [i["name"] for i in plan["ingredients"] if i.get("have")]
        consumed = consume_fridge_items(fridge_names)
    conn = get_conn()
    conn.execute("UPDATE meal_plans SET status = 'done' WHERE date = ?", (plan_date,))
    conn.commit()
    conn.close()
    plan = get_plan(plan_date)
    plan["consumed"] = consumed
    return plan