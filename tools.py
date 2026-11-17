"""Tools the agent can call. The model only *asks*; this code enforces the rules.

Key design points:
- order_id is injected by the harness; the model never sees or chooses it.
- Prices, stock and allergens come from the database, never from the model.
- Confirmation is a state machine enforced in code:
    draft -> awaiting_confirmation -> submitted
  Any edit after read-back drops the order back to draft, so the customer can never
  confirm something different from what was read to them.
"""
import difflib
import json
import sqlite3
import uuid

MAX_QTY = 20


def money(cents: int) -> str:
    return f"£{cents / 100:.2f}"


# ---------- Tool schemas (what the model sees) ----------

TOOL_SCHEMAS = [
    {
        "name": "search_menu",
        "description": (
            "Search the menu by dish name, category (pizza, mains, starters, sides, drinks, "
            "desserts), ingredient or dietary term such as 'vegetarian'. Returns matching items "
            "with id, price, allergens and availability. Use this before adding anything, and "
            "whenever the customer asks what is on the menu."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "What the customer asked for"}},
            "required": ["query"],
        },
    },
    {
        "name": "add_item",
        "description": (
            "Add a menu item to the customer's draft order. Use the item_id from search_menu. "
            "Put customer requests like 'no onions' or 'extra spicy' in notes. Do not use this "
            "for unavailable items."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "item_id": {"type": "integer"},
                "qty": {"type": "integer", "minimum": 1, "maximum": MAX_QTY},
                "notes": {"type": "string", "description": "Modifiers, e.g. 'no basil'"},
            },
            "required": ["item_id", "qty"],
        },
    },
    {
        "name": "update_item",
        "description": "Change the quantity or notes of a line already in the order, using its line_id from get_order_summary.",
        "input_schema": {
            "type": "object",
            "properties": {
                "line_id": {"type": "integer"},
                "qty": {"type": "integer", "minimum": 1, "maximum": MAX_QTY},
                "notes": {"type": "string"},
            },
            "required": ["line_id"],
        },
    },
    {
        "name": "remove_item",
        "description": "Remove a line from the order, using its line_id from get_order_summary.",
        "input_schema": {
            "type": "object",
            "properties": {"line_id": {"type": "integer"}},
            "required": ["line_id"],
        },
    },
    {
        "name": "get_order_summary",
        "description": "Return the current order lines, line_ids, and total. Use it to check the order at any time.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "read_back_order",
        "description": (
            "Call when the customer says they are finished ordering. Returns the full order and "
            "total to read aloud, and moves the order to 'awaiting_confirmation'. After calling "
            "it, read the order to the customer and ask them to confirm."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "submit_order",
        "description": (
            "Send the order to the kitchen. ONLY call this after read_back_order AND after the "
            "customer has clearly said yes to that read-back. If anything changed since the "
            "read-back, this will fail and you must read the order back again."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "call_staff",
        "description": (
            "Ask a human staff member to come to the table. Use for allergy questions you cannot "
            "answer from the menu data, complaints, payment problems, or when you are stuck or "
            "have misunderstood the customer more than twice."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
        },
    },
]


# ---------- Implementation ----------

class OrderTools:
    def __init__(self, conn: sqlite3.Connection, table_no: str = "1", order_id: str | None = None):
        """Start a new order, or resume an existing one when order_id is given
        (the web server resumes the same order on every request)."""
        self.conn = conn
        if order_id is not None:
            if not conn.execute("SELECT 1 FROM orders WHERE id=?", (order_id,)).fetchone():
                raise ValueError(f"Unknown order {order_id}")
            self.order_id = order_id
            return
        self.order_id = uuid.uuid4().hex[:8]
        conn.execute("INSERT INTO orders (id, table_no) VALUES (?, ?)", (self.order_id, table_no))
        conn.commit()

    # -- helpers --
    def _state(self) -> str:
        return self.conn.execute("SELECT state FROM orders WHERE id=?", (self.order_id,)).fetchone()[0]

    def _set_state(self, state: str) -> None:
        self.conn.execute("UPDATE orders SET state=? WHERE id=?", (state, self.order_id))
        self.conn.commit()

    def _editable_or_error(self):
        if self._state() == "submitted":
            return {"error": "This order was already sent to the kitchen and cannot be changed. Call staff for changes."}
        return None

    def _reopen_if_needed(self) -> None:
        # Any edit invalidates a previous read-back.
        if self._state() == "awaiting_confirmation":
            self._set_state("draft")

    def _lines(self):
        return self.conn.execute(
            "SELECT oi.id AS line_id, oi.qty, oi.notes, m.name, m.price_cents, m.station "
            "FROM order_items oi JOIN menu_items m ON m.id = oi.item_id "
            "WHERE oi.order_id=? ORDER BY oi.id",
            (self.order_id,),
        ).fetchall()

    def _summary(self) -> dict:
        lines = self._lines()
        total = sum(r["qty"] * r["price_cents"] for r in lines)
        return {
            "state": self._state(),
            "lines": [
                {
                    "line_id": r["line_id"],
                    "name": r["name"],
                    "qty": r["qty"],
                    "notes": r["notes"],
                    "line_total": money(r["qty"] * r["price_cents"]),
                }
                for r in lines
            ],
            "total": money(total),
        }

    @staticmethod
    def _item_view(row) -> dict:
        return {
            "item_id": row["id"],
            "name": row["name"],
            "category": row["category"],
            "description": row["description"],
            "price": money(row["price_cents"]),
            "allergens": json.loads(row["allergens"]),
            "vegetarian": bool(row["vegetarian"]),
            "available": bool(row["available"]),
        }

    # -- tools --
    def search_menu(self, query: str) -> dict:
        q = query.lower().strip()
        rows = self.conn.execute("SELECT * FROM menu_items").fetchall()
        hits = []
        for r in rows:
            haystack = f"{r['name']} {r['category']} {r['description']}".lower()
            if r["vegetarian"]:
                haystack += " vegetarian veg"
            if q and (q in haystack or any(w in haystack for w in q.split() if len(w) > 2)):
                hits.append(r)
        if not hits and q:
            # Fuzzy fallback for mis-heard / mis-spelled names (a first taste of "menu snapping").
            names = {r["name"].lower(): r for r in rows}
            for close in difflib.get_close_matches(q, names.keys(), n=3, cutoff=0.5):
                hits.append(names[close])
        if not hits:
            return {"matches": [], "note": "No matches. Ask the customer to rephrase or describe what they want."}
        return {"matches": [self._item_view(r) for r in hits[:8]]}

    def add_item(self, item_id: int, qty: int, notes: str = "") -> dict:
        if (err := self._editable_or_error()):
            return err
        if not isinstance(qty, int) or not 1 <= qty <= MAX_QTY:
            return {"error": f"Quantity must be between 1 and {MAX_QTY}. Ask the customer to confirm."}
        row = self.conn.execute("SELECT * FROM menu_items WHERE id=?", (item_id,)).fetchone()
        if not row:
            return {"error": f"No menu item with id {item_id}. Use search_menu to find the right id."}
        if not row["available"]:
            return {"error": f"{row['name']} is not available right now. Offer an alternative."}
        self.conn.execute(
            "INSERT INTO order_items (order_id, item_id, qty, notes) VALUES (?,?,?,?)",
            (self.order_id, item_id, qty, notes.strip()),
        )
        self.conn.commit()
        self._reopen_if_needed()
        return {"added": f"{qty} x {row['name']}", "order": self._summary()}

    def update_item(self, line_id: int, qty: int | None = None, notes: str | None = None) -> dict:
        if (err := self._editable_or_error()):
            return err
        line = self.conn.execute(
            "SELECT * FROM order_items WHERE id=? AND order_id=?", (line_id, self.order_id)
        ).fetchone()
        if not line:
            return {"error": f"No line {line_id} in this order. Call get_order_summary to see valid line_ids."}
        if qty is not None:
            if not isinstance(qty, int) or not 1 <= qty <= MAX_QTY:
                return {"error": f"Quantity must be between 1 and {MAX_QTY}."}
            self.conn.execute("UPDATE order_items SET qty=? WHERE id=?", (qty, line_id))
        if notes is not None:
            self.conn.execute("UPDATE order_items SET notes=? WHERE id=?", (notes.strip(), line_id))
        self.conn.commit()
        self._reopen_if_needed()
        return {"updated": line_id, "order": self._summary()}

    def remove_item(self, line_id: int) -> dict:
        if (err := self._editable_or_error()):
            return err
        cur = self.conn.execute(
            "DELETE FROM order_items WHERE id=? AND order_id=?", (line_id, self.order_id)
        )
        self.conn.commit()
        if cur.rowcount == 0:
            return {"error": f"No line {line_id} in this order. Call get_order_summary to see valid line_ids."}
        self._reopen_if_needed()
        return {"removed": line_id, "order": self._summary()}

    def get_order_summary(self) -> dict:
        return self._summary()

    def read_back_order(self) -> dict:
        if (err := self._editable_or_error()):
            return err
        if not self._lines():
            return {"error": "The order is empty. Ask the customer what they would like."}
        self._set_state("awaiting_confirmation")
        return {**self._summary(), "instruction": "Read this order and total to the customer and ask them to confirm."}

    def submit_order(self) -> dict:
        state = self._state()
        if state == "submitted":
            return {"status": "already_submitted", "note": "The kitchen already has this order. Do not resubmit."}  # idempotent
        if state != "awaiting_confirmation":
            return {"error": "Cannot submit yet. Call read_back_order, read the order to the customer, and get a clear yes first."}

        # Split into one ticket per station.
        by_station: dict[str, list] = {}
        for r in self._lines():
            by_station.setdefault(r["station"], []).append(
                {"name": r["name"], "qty": r["qty"], "notes": r["notes"]}
            )
        for station, items in by_station.items():
            self.conn.execute(
                "INSERT INTO tickets (order_id, station, items) VALUES (?,?,?)",
                (self.order_id, station, json.dumps(items)),
            )
        self._set_state("submitted")
        return {
            "status": "submitted",
            "order_id": self.order_id,
            "stations": sorted(by_station),
            "total": self._summary()["total"],
            "note": "Tell the customer the order has gone to the kitchen.",
        }

    def call_staff(self, reason: str) -> dict:
        self.conn.execute("INSERT INTO staff_calls (order_id, reason) VALUES (?,?)", (self.order_id, reason))
        self.conn.commit()
        return {"status": "staff_notified", "note": "Tell the customer a team member is on the way."}

    # -- dispatcher --
    def call(self, name: str, args: dict) -> dict:
        fn = getattr(self, name, None)
        if name not in {t["name"] for t in TOOL_SCHEMAS} or fn is None:
            return {"error": f"Unknown tool: {name}"}
        try:
            return fn(**args)
        except TypeError as e:  # wrong/missing arguments from the model
            return {"error": f"Bad arguments for {name}: {e}"}