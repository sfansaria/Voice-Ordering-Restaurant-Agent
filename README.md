# Voice-Ordering-Restaurant-Agent
A customer places an order by chatting with an AI agent. When they confirm, the order appears on the right kitchen screens with no waiter in between. The language model runs **locally with Ollama**, so
there are no API keys and no charges.

> Status: working text version. Voice input and output are the next step.

## How it works

```
Customer page ──► server.py (FastAPI) ──► agent_local.py ──► Ollama (local model)
Kitchen page  ◄──►        │                      │
Staff page    ◄──►        ▼                  tools.py (the rules)
                   restaurant.db (SQLite) ◄──────┘
```

1. The customer chats. The model interprets the request and asks for **tools** (`search_menu`, `add_item`, ...).
2. `tools.py` runs them against the database. Prices, stock, allergens and totals come from the
   database, never from the model.
3. The customer hears a read-back of the order and confirms (typing "yes" or pressing **Confirm**).
4. The order is split into one ticket per kitchen station and shown live on `/kitchen`.

### Rules enforced in code (not just in the prompt)
- An order can only be submitted after a read-back. Any edit after the read-back cancels it.
- Confirmation is decided by code: a plain "yes" or the Confirm button submits, not the model.
- If the model claims the order was sent when it wasn't, the customer sees a corrected message.
- Submitting twice does nothing the second time, and a submitted order is locked.
- Quantities, item ids and stock are validated. Allergy doubts go to a human (`call_staff`).

## Requirements
- Python 3.10 or newer (3.12 recommended)
- [Ollama](https://ollama.com) installed and running
- Enough memory for the model: about 16 GB RAM for `qwen3:8b` (use `qwen3:4b` on smaller machines)

## Setup
```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
ollama pull qwen3:8b
python check_ollama.py             # confirms Ollama, the model and tool calling work
```

To use a different model, set it in the same terminal before starting the app:
```bash
export OLLAMA_MODEL=qwen3:14b      # PowerShell: $env:OLLAMA_MODEL="qwen3:14b"
```

## Run
```bash
python -m uvicorn server:app --reload
```
Use `python -m uvicorn` so the app runs with your virtual environment's Python.

| Page | Address | Purpose |
|---|---|---|
| Customer | http://127.0.0.1:8000/?table=5 | Chat to order |
| Kitchen | http://127.0.0.1:8000/kitchen | Tickets by station: New, Preparing, Ready |
| Staff | http://127.0.0.1:8000/staff | Help requests and stock toggles |

Terminal-only chat (no web pages): `python agent_local.py`

## Tests
No model or internet needed. They use a scripted fake model.
```bash
python test_tools.py
python test_agent_local.py
python test_server.py
```

## Files
| File | Purpose |
|---|---|
| `db.py` | Database tables and the sample menu |
| `tools.py` | Tools and business rules (confirmation gate, stock, ticket splitting) |
| `agent_local.py` | System prompt, agent loop, confirmation safeguards |
| `server.py` | Web server and API |
| `static/` | Customer, kitchen and staff pages |
| `check_ollama.py` | Setup checker: run this first if the agent says "I'm having trouble" |
| `agent.py` | Older version that uses the paid Claude API (optional, not used by the app) |

## Troubleshooting
- **"Sorry, I'm having trouble"**: run `python check_ollama.py`. The real error is also printed in the
  terminal running the server and shown on the `/staff` page.
- **`ModuleNotFoundError`**: the virtual environment isn't active, or the server wasn't started with
  `python -m uvicorn`.
- **Model not found**: run `ollama pull <model>`, or set `OLLAMA_MODEL` in the same terminal.
- **Old database errors after updating**: delete `restaurant.db`. It is recreated on the next run.
- **Slow replies**: use a smaller model, or close other heavy programs.

## Known limitations
- Small local models are less reliable than large hosted ones. Always check the read-back.
- The kitchen and staff pages have no login. Run on a trusted network only.
- Open conversations are kept in memory and are lost when the server restarts. Submitted orders are kept.
- No payments yet.

## Roadmap
- [x] Text ordering agent with safety rules
- [x] Kitchen display, staff page, confirm button
- [ ] Voice in and out, with contextual biasing for menu words and accents
- [ ] Test set of scripted orders to compare models
- [ ] Conversation logging and a "this order was wrong" feedback loop
- [ ] Logins, payments, pilot at one table