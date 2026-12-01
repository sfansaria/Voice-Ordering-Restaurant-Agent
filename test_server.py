"""End-to-end test of the web server with a scripted fake model (no Ollama needed):
    python test_server.py
"""
import os
import tempfile
import unittest

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["RESTAURANT_DB"] = _tmp.name        # must be set before importing server

from fastapi.testclient import TestClient      # noqa: E402

import server                                  # noqa: E402


def call(name, **args):
    return {"function": {"name": name, "arguments": args}}


def text(s):
    return {"role": "assistant", "content": s}


def tool(*calls):
    return {"role": "assistant", "content": "", "tool_calls": list(calls)}


class FakeClient:
    def __init__(self, script):
        self.script = list(script)

    def chat(self, model, messages, tools, options=None):
        return {"message": self.script.pop(0)}


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.http = TestClient(server.app)

    def order_one(self, table="7", notes="no basil"):
        server._client = FakeClient([
            tool(call("add_item", item_id=1, qty=2, notes=notes), call("add_item", item_id=10, qty=1)),
            text("Two margheritas and a lemonade. Anything else?"),
            tool(call("read_back_order")),
            text("That is £25.50. Shall I send it?"),
            # the typed "yes" below is handled by code (no model call)
        ])
        s = self.http.post("/api/session", json={"table_no": table}).json()
        sid = s["session_id"]
        r1 = self.http.post("/api/chat", json={"session_id": sid, "text": "two margheritas and a lemonade"}).json()
        self.assertEqual(r1["order"]["total"], "£25.50")
        self.assertFalse(r1["done"])
        self.http.post("/api/chat", json={"session_id": sid, "text": "that's all"})
        r3 = self.http.post("/api/chat", json={"session_id": sid, "text": "yes"}).json()
        return sid, r3

    def test_pages_load(self):
        for path in ("/", "/kitchen", "/staff"):
            r = self.http.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn("text/html", r.headers["content-type"])

    def test_order_flows_to_kitchen_by_station(self):
        _, done = self.order_one()
        self.assertTrue(done["done"])
        pizza = self.http.get("/api/tickets", params={"station": "pizza"}).json()["tickets"]
        bar = self.http.get("/api/tickets", params={"station": "bar"}).json()["tickets"]
        mine_pizza = [t for t in pizza if t["table_no"] == "7"]
        self.assertEqual(len(mine_pizza), 1)
        self.assertEqual(mine_pizza[0]["items"][0]["notes"], "no basil")
        self.assertEqual(mine_pizza[0]["items"][0]["qty"], 2)
        self.assertTrue(any(t["table_no"] == "7" for t in bar))

    def test_status_flow_and_order_complete_flag(self):
        self.order_one(table="8")
        tickets = [t for t in self.http.get("/api/tickets").json()["tickets"] if t["table_no"] == "8"]
        self.assertEqual(len(tickets), 2)
        self.assertFalse(any(t["order_all_ready"] for t in tickets))
        for t in tickets:
            self.assertEqual(self.http.post(f"/api/tickets/{t['id']}/status", json={"status": "preparing"}).status_code, 200)
            self.http.post(f"/api/tickets/{t['id']}/status", json={"status": "ready"})
        after = [t for t in self.http.get("/api/tickets", params={"include_ready": True}).json()["tickets"]
                 if t["table_no"] == "8"]
        self.assertTrue(all(t["status"] == "ready" and t["order_all_ready"] for t in after))
        # ready tickets leave the active list
        active = [t for t in self.http.get("/api/tickets").json()["tickets"] if t["table_no"] == "8"]
        self.assertEqual(active, [])

    def test_bad_status_and_unknown_ids(self):
        self.assertEqual(self.http.post("/api/tickets/1/status", json={"status": "teleported"}).status_code, 400)
        self.assertEqual(self.http.post("/api/tickets/99999/status", json={"status": "ready"}).status_code, 404)
        self.assertEqual(self.http.post("/api/chat", json={"session_id": "nope", "text": "hi"}).status_code, 404)
        self.assertEqual(self.http.post("/api/menu/999/available", json={"available": False}).status_code, 404)

    def test_chat_after_submit_is_locked(self):
        sid, _ = self.order_one(table="9")
        r = self.http.post("/api/chat", json={"session_id": sid, "text": "add a cola"}).json()
        self.assertTrue(r["done"])
        self.assertIn("kitchen", r["reply"])

    def test_model_failure_calls_staff_instead_of_hanging(self):
        class Broken:
            def chat(self, **kw):
                raise ConnectionError("ollama is not running")
        server._client = Broken()
        sid = self.http.post("/api/session", json={"table_no": "11"}).json()["session_id"]
        r = self.http.post("/api/chat", json={"session_id": sid, "text": "hello"}).json()
        self.assertIn("team member", r["reply"])
        calls = self.http.get("/api/staff_calls").json()["calls"]
        self.assertTrue(any(c["table_no"] == "11" for c in calls))

    def test_stock_toggle_blocks_ordering(self):
        self.assertEqual(self.http.post("/api/menu/5/available", json={"available": False}).status_code, 200)
        items = {i["id"]: i for i in self.http.get("/api/menu").json()["items"]}
        self.assertEqual(items[5]["available"], 0)
        server._client = FakeClient([tool(call("add_item", item_id=5, qty=1)), text("Sorry, that is unavailable.")])
        sid = self.http.post("/api/session", json={"table_no": "12"}).json()["session_id"]
        r = self.http.post("/api/chat", json={"session_id": sid, "text": "tandoori chicken"}).json()
        self.assertEqual(r["order"]["lines"], [])
        self.http.post("/api/menu/5/available", json={"available": True})

    def read_back_only(self, table):
        server._client = FakeClient([
            tool(call("add_item", item_id=10, qty=1)), text("One lemonade. Anything else?"),
            tool(call("read_back_order")), text("One lemonade, £3.50. Shall I send it?"),
        ])
        sid = self.http.post("/api/session", json={"table_no": table}).json()["session_id"]
        self.http.post("/api/chat", json={"session_id": sid, "text": "a lemonade"})
        r = self.http.post("/api/chat", json={"session_id": sid, "text": "that's all"}).json()
        self.assertEqual(r["order"]["state"], "awaiting_confirmation")
        return sid

    def test_confirm_button_sends_order_without_the_model(self):
        sid = self.read_back_only("13")
        server._client = FakeClient([])                 # a model call would raise
        r = self.http.post("/api/confirm", json={"session_id": sid}).json()
        self.assertTrue(r["done"])
        bar = [t for t in self.http.get("/api/tickets", params={"station": "bar"}).json()["tickets"] if t["table_no"] == "13"]
        self.assertEqual(len(bar), 1)
        again = self.http.post("/api/confirm", json={"session_id": sid}).json()   # double click is harmless
        self.assertTrue(again["done"])
        self.assertEqual(len([t for t in self.http.get("/api/tickets", params={"station": "bar"}).json()["tickets"]
                              if t["table_no"] == "13"]), 1)

    def test_confirm_refused_before_read_back(self):
        server._client = FakeClient([])
        sid = self.http.post("/api/session", json={"table_no": "14"}).json()["session_id"]
        self.assertEqual(self.http.post("/api/confirm", json={"session_id": sid}).status_code, 409)
        self.assertEqual(self.http.post("/api/confirm", json={"session_id": "nope"}).status_code, 404)

    def test_model_lying_about_confirmation_does_not_reach_the_customer(self):
        sid = self.read_back_only("15")
        server._client = FakeClient([text("Your order is confirmed! 🍕")])
        r = self.http.post("/api/chat", json={"session_id": sid, "text": "ok with strawberry ice cream"}).json()
        self.assertFalse(r["done"])
        self.assertIn("haven't sent", r["reply"])
        self.assertEqual([t for t in self.http.get("/api/tickets").json()["tickets"] if t["table_no"] == "15"], [])

    def test_input_limits(self):
        sid = self.http.post("/api/session", json={}).json()["session_id"]
        self.assertEqual(self.http.post("/api/chat", json={"session_id": sid, "text": ""}).status_code, 422)
        self.assertEqual(self.http.post("/api/chat", json={"session_id": sid, "text": "x" * 501}).status_code, 422)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        os.unlink(_tmp.name)