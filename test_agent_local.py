"""Tests the local agent loop with a scripted fake model (no Ollama needed):  python test_agent_local.py"""
import json
import sqlite3
import unittest

import agent_local
from db import SCHEMA, seed_menu
from tools import OrderTools


def call(name, **args):
    return {"function": {"name": name, "arguments": args}}


class FakeClient:
    """Replays a fixed script of model replies, like a (very predictable) model."""
    def __init__(self, script):
        self.script, self.seen = list(script), []

    def chat(self, model, messages, tools, options=None):
        self.seen.append(len(messages))
        return {"message": self.script.pop(0)}


def fresh():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    seed_menu(conn)
    return OrderTools(conn)


class LocalLoopTests(unittest.TestCase):
    def test_full_order_with_sloppy_model_arguments(self):
        t = fresh()
        client = FakeClient([
            {"role": "assistant", "content": "", "tool_calls": [call("search_menu", query="margherita")]},
            # small models often send numbers as strings, or the whole args as a JSON string:
            {"role": "assistant", "content": "", "tool_calls": [call("add_item", item_id="1", qty="2", notes="no basil")]},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "add_item",
                                                                              "arguments": json.dumps({"item_id": 10, "qty": 1.0})}}]},
            {"role": "assistant", "content": "Two margheritas and a lemonade. Anything else?"},
            {"role": "assistant", "content": "", "tool_calls": [call("read_back_order")]},
            {"role": "assistant", "content": "That is £25.50. Shall I send it?"},
            {"role": "assistant", "content": "", "tool_calls": [call("submit_order")]},
            {"role": "assistant", "content": "Your order is with the kitchen."},
        ])
        msgs = [{"role": "user", "content": "two margheritas no basil and a lemonade"}]
        self.assertIn("Anything else", agent_local.run_turn(client, t, msgs, verbose=False))
        msgs.append({"role": "user", "content": "that's all"})
        agent_local.run_turn(client, t, msgs, verbose=False)
        msgs.append({"role": "user", "content": "yes"})
        agent_local.run_turn(client, t, msgs, verbose=False)

        self.assertEqual(t.get_order_summary()["state"], "submitted")
        stations = sorted(r["station"] for r in t.conn.execute("SELECT station FROM tickets"))
        self.assertEqual(stations, ["bar", "pizza"])

    def test_model_cannot_skip_confirmation(self):
        t = fresh()
        client = FakeClient([
            {"role": "assistant", "content": "", "tool_calls": [call("add_item", item_id=1, qty=1)]},
            {"role": "assistant", "content": "", "tool_calls": [call("submit_order")]},   # jumps the gate
            {"role": "assistant", "content": "Sorry, let me read that back first."},
        ])
        agent_local.run_turn(client, t, [{"role": "user", "content": "a margherita, send it"}], verbose=False)
        self.assertEqual(t.get_order_summary()["state"], "draft")
        self.assertEqual(t.conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0], 0)

    def test_step_limit_calls_staff(self):
        t = fresh()
        loop = {"role": "assistant", "content": "", "tool_calls": [call("get_order_summary")]}
        client = FakeClient([loop] * agent_local.MAX_STEPS_PER_TURN)
        reply = agent_local.run_turn(client, t, [{"role": "user", "content": "hi"}], verbose=False)
        self.assertIn("team member", reply)
        self.assertEqual(t.conn.execute("SELECT COUNT(*) FROM staff_calls").fetchone()[0], 1)

    def test_schema_conversion(self):
        names = {x["function"]["name"] for x in agent_local.OLLAMA_TOOLS}
        self.assertIn("submit_order", names)
        self.assertTrue(all(x["type"] == "function" and "parameters" in x["function"] for x in agent_local.OLLAMA_TOOLS))


if __name__ == "__main__":
    unittest.main(verbosity=2)