"""Checks that your local model setup works. Run this first when the agent says
"Sorry, I'm having trouble":

    python check_ollama.py
"""
import sys
import time

import agent_local


def fail(msg: str, fix: str) -> None:
    print(f"\nFAIL: {msg}\n  Fix: {fix}")
    sys.exit(1)


def main() -> None:
    model = agent_local.MODEL
    print(f"Model the app will use: {model}")
    print("  (change it with the OLLAMA_MODEL environment variable, in the SAME terminal you start the app from)")

    try:
        import ollama
    except ImportError:
        fail("the 'ollama' Python package is not installed", "pip install -r requirements.txt")

    client = ollama.Client()

    # 1. Is the Ollama program running?
    try:
        listing = client.list()
    except Exception as e:
        fail(f"cannot reach Ollama ({type(e).__name__})",
             "install Ollama from ollama.com and open it, then run 'ollama list' in a terminal to confirm it responds")
    installed = [m.model for m in listing.models]
    print(f"OK: Ollama is running. Downloaded models: {', '.join(installed) or 'none'}")

    # 2. Is the chosen model downloaded?
    wanted = model if ":" in model else model + ":latest"
    if wanted not in installed:
        fail(f"model '{model}' is not downloaded",
             f"run 'ollama pull {model}', or set OLLAMA_MODEL to one you already have (see the list above)")
    print(f"OK: '{model}' is downloaded.")

    # 3. Does it answer, and does it call tools?
    print("Asking it 'What pizzas do you have?' (the first call can take a while to load the model)...")
    start = time.time()
    try:
        resp = client.chat(
            model=model,
            messages=[{"role": "system", "content": agent_local.SYSTEM_PROMPT},
                      {"role": "user", "content": "What pizzas do you have?"}],
            tools=agent_local.OLLAMA_TOOLS,
            options={"temperature": 0},
        )
    except Exception as e:
        fail(f"the model failed to answer ({type(e).__name__}: {e})",
             "if it says the model does not support tools, pick a different one (qwen3:8b supports tools)")
    secs = time.time() - start
    calls = resp["message"].get("tool_calls") or []
    print(f"Answered in {secs:.1f}s.")
    if calls:
        names = [c["function"]["name"] for c in calls]
        print(f"OK: it called a tool ({', '.join(names)}). The agent should work.")
    else:
        print("WARNING: it answered without calling search_menu. It may invent menu items.\n"
              f"  It said: {(resp['message'].get('content') or '')[:150]!r}\n"
              "  Try a larger model (qwen3:14b) or re-run this check once; small models are inconsistent.")
    if secs > 15:
        print("NOTE: slow (over 15s). Use a smaller model, or close other heavy programs.")


if __name__ == "__main__":
    main()