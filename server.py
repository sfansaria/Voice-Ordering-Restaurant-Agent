"""Web app: customer chat page, kitchen display, and the JSON API behind both.

Run:  uvicorn server:app --reload
Then open:
    http://localhost:8000/          customer ordering page
    http://localhost:8000/kitchen   kitchen screens (pick a station)
    http://localhost:8000/staff     staff: stock toggles and call-staff alerts
"""
import json
import logging
import os
import threading
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from agent_local import confirm_order, run_turn
from db import connect, seed_menu
from tools import OrderTools

BASE = Path(__file__).parent
STATIC = BASE / "static"
DB_PATH = os.environ.get("RESTAURANT_DB", str(BASE / "restaurant.db"))
GREETING = "Hi! Welcome. What can I get for you?"
TICKET_STATUSES = ["new", "preparing", "ready"]
MAX_MESSAGE_CHARS = 500

app = FastAPI(title="Restaurant ordering agent")

# In-memory conversations. Order data lives in the database; only the chat history
# (needed by the model) is kept here. A restart loses open chats but not submitted orders.
_sessions: dict[str, dict] = {}
_sessions_lock = threading.Lock()

_client = None


def get_client():
    """The model client. Tests replace this with a scripted fake."""
    global _client
    if _client is None:
        import ollama  # free local model; see agent_local.py
        _client = ollama.Client()
    return _client


def db():
    conn = connect(DB_PATH)
    seed_menu(conn)
    return conn


# ---------------- pages ----------------

@app.get("/")
def customer_page():
    return FileResponse(STATIC / "customer.html")


@app.get("/kitchen")
def kitchen_page():
    return FileResponse(STATIC / "kitchen.html")


@app.get("/staff")
def staff_page():
    return FileResponse(STATIC / "staff.html")


# ---------------- customer API ----------------

class NewSession(BaseModel):
    table_no: str = Field("1", max_length=10)


class ChatIn(BaseModel):
    session_id: str
    text: str = Field(..., min_length=1, max_length=MAX_MESSAGE_CHARS)


@app.post("/api/session")
def new_session(body: NewSession):
    conn = db()
    try:
        tools = OrderTools(conn, table_no=body.table_no)
        sid = uuid.uuid4().hex
        with _sessions_lock:
            _sessions[sid] = {"order_id": tools.order_id, "messages": [], "lock": threading.Lock()}
        return {"session_id": sid, "reply": GREETING, "order": tools.get_order_summary()}
    finally:
        conn.close()


@app.post("/api/chat")
def chat(body: ChatIn):
    with _sessions_lock:
        session = _sessions.get(body.session_id)
    if session is None:
        raise HTTPException(404, "Unknown session. Start a new one.")

    conn = db()
    try:
        tools = OrderTools(conn, order_id=session["order_id"])
        # One message at a time per session so history can't interleave.
        with session["lock"]:
            if tools.get_order_summary()["state"] == "submitted":
                return {"reply": "Your order is already with the kitchen. For changes, please ask a team member.",
                        "order": tools.get_order_summary(), "done": True}
            session["messages"].append({"role": "user", "content": body.text})
            try:
                reply = run_turn(get_client(), tools, session["messages"], verbose=False)
            except Exception as e:  # model/network failure: never leave the customer stuck
                # Show the real cause in the terminal and on the staff page (the customer only sees an apology).
                logging.getLogger("uvicorn.error").exception("Agent failed (is Ollama running and the model pulled?)")
                tools.call("call_staff", {"reason": f"Agent error: {type(e).__name__}: {str(e)[:200]}"})
                session["messages"].pop()  # drop the unanswered message
                return {"reply": "Sorry, I'm having trouble. A team member is coming to help you.",
                        "order": tools.get_order_summary(), "done": False}
        summary = tools.get_order_summary()
        return {"reply": reply, "order": summary, "done": summary["state"] == "submitted"}
    finally:
        conn.close()


class ConfirmIn(BaseModel):
    session_id: str


@app.post("/api/confirm")
def confirm(body: ConfirmIn):
    """The Confirm button. Sends the order to the kitchen from code, with no model involved."""
    with _sessions_lock:
        session = _sessions.get(body.session_id)
    if session is None:
        raise HTTPException(404, "Unknown session. Start a new one.")
    conn = db()
    try:
        tools = OrderTools(conn, order_id=session["order_id"])
        with session["lock"]:
            state = tools.get_order_summary()["state"]
            if state == "awaiting_confirmation":
                session["messages"].append({"role": "user", "content": "Yes, confirm."})
                reply = confirm_order(tools, session["messages"])
            elif state == "submitted":
                reply = "Your order is already with the kitchen."
            else:
                raise HTTPException(409, "Nothing to confirm yet. Finish ordering and hear the read-back first.")
        summary = tools.get_order_summary()
        return {"reply": reply, "order": summary, "done": summary["state"] == "submitted"}
    finally:
        conn.close()


# ---------------- kitchen API ----------------

class StatusIn(BaseModel):
    status: str


@app.get("/api/stations")
def stations():
    conn = db()
    try:
        rows = conn.execute("SELECT DISTINCT station FROM menu_items ORDER BY station").fetchall()
        return {"stations": [r["station"] for r in rows]}
    finally:
        conn.close()


@app.get("/api/tickets")
def tickets(station: str | None = None, include_ready: bool = False):
    """Active tickets (oldest first). Each ticket also says whether its whole order is ready."""
    conn = db()
    try:
        sql = ("SELECT t.id, t.order_id, t.station, t.items, t.status, t.created_at, o.table_no, "
               "CAST((julianday('now') - julianday(t.created_at)) * 86400 AS INTEGER) AS age_seconds "
               "FROM tickets t JOIN orders o ON o.id = t.order_id")
        where, args = [], []
        if station:
            where.append("t.station = ?")
            args.append(station)
        if not include_ready:
            where.append("t.status != 'ready'")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY t.created_at, t.id"
        out = []
        for r in conn.execute(sql, args).fetchall():
            pending = conn.execute(
                "SELECT COUNT(*) FROM tickets WHERE order_id=? AND status != 'ready'", (r["order_id"],)
            ).fetchone()[0]
            out.append({
                "id": r["id"], "order_id": r["order_id"], "table_no": r["table_no"],
                "station": r["station"], "status": r["status"], "age_seconds": r["age_seconds"],
                "items": json.loads(r["items"]),
                "order_all_ready": pending == 0,
            })
        return {"tickets": out}
    finally:
        conn.close()


@app.post("/api/tickets/{ticket_id}/status")
def set_ticket_status(ticket_id: int, body: StatusIn):
    if body.status not in TICKET_STATUSES:
        raise HTTPException(400, f"Status must be one of {TICKET_STATUSES}")
    conn = db()
    try:
        cur = conn.execute("UPDATE tickets SET status=? WHERE id=?", (body.status, ticket_id))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "No such ticket")
        return {"id": ticket_id, "status": body.status}
    finally:
        conn.close()


# ---------------- staff API ----------------

class AvailableIn(BaseModel):
    available: bool


@app.get("/api/menu")
def menu():
    conn = db()
    try:
        rows = conn.execute("SELECT id, name, category, station, price_cents, available "
                            "FROM menu_items ORDER BY category, name").fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/menu/{item_id}/available")
def set_available(item_id: int, body: AvailableIn):
    conn = db()
    try:
        cur = conn.execute("UPDATE menu_items SET available=? WHERE id=?", (int(body.available), item_id))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "No such item")
        return {"id": item_id, "available": body.available}
    finally:
        conn.close()


@app.get("/api/staff_calls")
def staff_calls():
    conn = db()
    try:
        rows = conn.execute(
            "SELECT s.id, s.order_id, s.reason, s.created_at, o.table_no FROM staff_calls s "
            "LEFT JOIN orders o ON o.id = s.order_id ORDER BY s.id DESC LIMIT 20"
        ).fetchall()
        return {"calls": [dict(r) for r in rows]}
    finally:
        conn.close()