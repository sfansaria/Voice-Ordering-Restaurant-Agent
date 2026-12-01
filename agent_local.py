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
import re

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


# ---- Confirmation is decided by CODE, not by the model --------------------------------
# Small models sometimes say "Your order is confirmed!" without ever calling submit_order,
# so the kitchen gets nothing. Two safeguards:
#   1. After a read-back, a plain "yes" submits the order directly (no model involved).
#   2. If the model claims the order was sent when it wasn't, its reply is replaced.

YES_WORDS = {"yes", "yeah", "yep", "yup", "yea", "confirm", "confirmed", "correct", "sure", "right", "send", "go"}
FILLER_WORDS = {"please", "thats", "that's", "that", "is", "it", "order", "thanks", "thank", "you", "ahead", "the", "my"}
CLAIMS_SENT = re.compile(
    r"\b(confirmed|sent to the kitchen|has been sent|been submitted|is with the kitchen|on its way)\b", re.I
)


def is_plain_yes(text: str) -> bool:
    """True only for a bare confirmation like 'yes', 'yes yes', 'yeah please', 'yes, send it'.
    Anything with other content ('ok with strawberry', 'yes but add a cola') is NOT a plain yes."""
    words = re.findall(r"[a-z']+", (text or "").lower())
    return bool(words) and all(w in YES_WORDS | FILLER_WORDS for w in words) and any(w in YES_WORDS for w in words)


def confirm_order(tools: OrderTools, messages: list) -> str:
    """Submit the order from code and record the exchange in the conversation history."""
    out = tools.submit_order()
    if out.get("status") in ("submitted", "already_submitted"):
        reply = "Thank you! Your order has been sent to the kitchen."
    else:
        tools.call("call_staff", {"reason": "Could not submit order after customer confirmed"})
        reply = "Sorry, I couldn't send your order. A team member is coming to help you."
    messages.append({"role": "assistant", "content": reply})
    return reply


def guard_reply(reply: str, state: str) -> str:
    """Never let the customer be told the order was sent when it was not."""
    if state == "submitted" or not CLAIMS_SENT.search(reply):
        return reply
    if state == "awaiting_confirmation":
        return "I haven't sent your order yet. Please say yes, or press Confirm, to send it to the kitchen."
    return "Your order isn't finished yet. Tell me if you'd like anything else, or say that's all and I'll read it back."


def _last_user_text(messages: list) -> str:
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str):
            return m["content"]
    return ""


def run_turn(client, tools: OrderTools, messages: list, verbose: bool = True) -> str:
    """think -> act -> observe loop for one customer message."""
    if tools.get_order_summary()["state"] == "awaiting_confirmation" and is_plain_yes(_last_user_text(messages)):
        return confirm_order(tools, messages)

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
            reply = (msg.get("content") or "").strip()
            safe = guard_reply(reply, tools.get_order_summary()["state"])
            if safe != reply:   # keep the false claim out of the conversation history too
                messages[-1] = {"role": "assistant", "content": safe}
            return safe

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