"""Database layer: schema + sample menu. Facts (prices, stock, allergens) live here,
never in the model's memory."""
import json
import sqlite3

DB_PATH = "restaurant.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS menu_items (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT,
    price_cents INTEGER NOT NULL,
    station TEXT NOT NULL,          -- which kitchen station prepares it
    allergens TEXT NOT NULL,        -- JSON list, e.g. ["gluten","dairy"]
    vegetarian INTEGER NOT NULL DEFAULT 0,
    available INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'draft',   -- draft -> awaiting_confirmation -> submitted
    table_no TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    qty INTEGER NOT NULL,
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    station TEXT NOT NULL,
    items TEXT NOT NULL,            -- JSON list of {name, qty, notes}
    status TEXT NOT NULL DEFAULT 'new',   -- new -> preparing -> ready
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS staff_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT,
    reason TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

# (id, name, category, description, price_cents, station, allergens, vegetarian)
MENU = [
    (1, "Margherita Pizza", "pizza", "Tomato, mozzarella, basil", 1100, "pizza", ["gluten", "dairy"], 1),
    (2, "Pepperoni Pizza", "pizza", "Tomato, mozzarella, pepperoni", 1300, "pizza", ["gluten", "dairy"], 0),
    (3, "Quattro Formaggi Pizza", "pizza", "Four cheese pizza", 1400, "pizza", ["gluten", "dairy"], 1),
    (4, "Paneer Tikka Masala", "mains", "Paneer in spiced tomato cream sauce", 1250, "grill", ["dairy", "nuts"], 1),
    (5, "Tandoori Chicken", "mains", "Yoghurt-marinated chicken from the tandoor", 1450, "grill", ["dairy"], 0),
    (6, "Caesar Salad", "starters", "Romaine, parmesan, croutons, anchovy dressing", 900, "cold", ["gluten", "dairy", "fish", "egg"], 0),
    (7, "Garlic Bread", "starters", "Toasted ciabatta with garlic butter", 600, "pizza", ["gluten", "dairy"], 1),
    (8, "Chicken Wings", "starters", "Six wings with hot sauce", 950, "fryer", [], 0),
    (9, "French Fries", "sides", "Crispy fries with sea salt", 450, "fryer", [], 1),
    (10, "Lemonade", "drinks", "Fresh lemonade", 350, "bar", [], 1),
    (11, "Mango Lassi", "drinks", "Yoghurt mango drink", 450, "bar", ["dairy"], 1),
    (12, "Cola", "drinks", "330ml can", 300, "bar", [], 1),
    (13, "Chocolate Brownie", "desserts", "Warm brownie with vanilla ice cream", 650, "dessert", ["gluten", "dairy", "egg", "nuts"], 1),
    (14, "Gulab Jamun", "desserts", "Two milk dumplings in syrup", 550, "dessert", ["dairy", "gluten"], 1),
]


def connect(path: str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def seed_menu(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT COUNT(*) FROM menu_items").fetchone()[0]:
        return
    conn.executemany(
        "INSERT INTO menu_items (id,name,category,description,price_cents,station,allergens,vegetarian)"
        " VALUES (?,?,?,?,?,?,?,?)",
        [(i, n, c, d, p, s, json.dumps(a), v) for i, n, c, d, p, s, a, v in MENU],
    )
    conn.commit()