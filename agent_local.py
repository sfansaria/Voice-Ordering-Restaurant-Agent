"""Free, local version of the agent: the model runs on YOUR computer via Ollama.
No API key, no charges, works offline.

One-time setup:
    1. Install Ollama from https://ollama.com and start it
    2. ollama pull qwen3:8b          (smaller machine: qwen3:4b)
    3. pip install ollama
Run:
    python agent_local.py
Choose another model:   set OLLAMA_MODEL=llama3.1:8b   (Windows)  /  export OLLAMA_MODEL=...
"""
import json
import os

from db import connect, seed_menu
from tools import TOOL_SCHEMAS, OrderTools

MODEL = os.environ.get("OLLAMA_MODEL", "qwen3:8b")
MAX_STEPS_PER_TURN = 10

SYSTEM_PROMPT = """You are the ordering assistant for a restaurant. You take orders from customers \
speaking at their table. Replies will be spoken aloud, so keep them short: one or two sentences, \
one question at a time, no lists, no markdown.

Rules:
- ALWAYS call search_menu before adding or describing any item. Never guess prices, ingredients, \
allergens or availability.
- Use the item_id from search_menu when calling add_item. Quantities are whole numbers.
- If a request is ambiguous (e.g. "a pizza"), ask which one. If the wording is close to a menu item, \
confirm: "Did you mean the paneer tikka masala?"
- If an item is unavailable, say so and suggest a similar available item.
- Put modifiers (no onions, extra spicy) in the notes field.
- Allergies: only state allergen facts that appear in the menu data. If the customer has an allergy \
and you are not completely certain, say so and call call_staff.
- When the customer says they are done, call read_back_order, read the full order and total aloud, \
and ask them to confirm.
- Only call submit_order after the customer clearly says yes to that read-back. If they change \
anything, read the order back again.
- If you have misunderstood the customer twice, or they ask for refunds, discounts, complaints or \
payment help, call call_staff.
- Only discuss food and drink orders."""

# tools.py stores schemas in Anthropic style; Ollama wants the OpenAI "function" style.
OLLAMA_TOOLS = [
    {"type": "function",
     "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
    for t in TOOL_SCHEMAS
]

INT_FIELDS = ("item_id", "qty", "line_id")


def clean_args(args) -> dict:
    """Small local models sometimes send numbers as strings ("2"), or arguments as a JSON string."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return {}
    args = dict(args or {})
    for key in INT_FIELDS:
        if isinstance(args.get(key), str) and args[key].strip().lstrip("-").isdigit():
            args[key] = int(args[key])
        elif isinstance(args.get(key), float) and args[key].is_integer():
            args[key] = int(args[key])
    return args


def run_turn(client, tools: OrderTools, messages: list, verbose: bool = True) -> str:
    """think -> act -> observe loop for one customer message."""
    for _ in range(MAX_STEPS_PER_TURN):
        resp = client.chat(
            model=MODEL,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}] + messages,
            tools=OLLAMA_TOOLS,
            options={"temperature": 0},   # most predictable behaviour for ordering
        )
        msg = resp["message"]
        messages.append(msg)

        calls = msg.get("tool_calls") or []
        if not calls:
            return (msg.get("content") or "").strip()

        for call in calls:
            name = call["function"]["name"]
            args = clean_args(call["function"]["arguments"])
            out = tools.call(name, args)
            if verbose:
                print(f"   [tool] {name}({json.dumps(args)}) -> {json.dumps(out)[:200]}")
            messages.append({"role": "tool", "tool_name": name, "content": json.dumps(out)})

    tools.call("call_staff", {"reason": "Agent hit its step limit"})
    return "Sorry, I'm having trouble. A team member is coming to help you."


def main() -> None:
    import ollama

    conn = connect()
    seed_menu(conn)
    tools = OrderTools(conn, table_no="1")
    client = ollama.Client()
    messages: list = []

    print(f"Restaurant ordering agent, local model: {MODEL} (type 'quit' to exit)\n")
    print("Agent: Hi! Welcome. What can I get for you?")
    while True:
        try:
            text = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in {"quit", "exit"}:
            break
        if not text:
            continue
        messages.append({"role": "user", "content": text})
        print(f"Agent: {run_turn(client, tools, messages)}")
        if tools.get_order_summary()["state"] == "submitted":
            print("\n(Order submitted. Tickets:)")
            for t in conn.execute("SELECT station, items FROM tickets WHERE order_id=?", (tools.order_id,)):
                print(f"  [{t['station']}] {t['items']}")
            break


if __name__ == "__main__":
    main()