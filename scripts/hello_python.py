"""Minimal example of a Python app triggered by a key.

Run it from a key with the "Run Python script" action. Arguments from the key
config arrive in sys.argv. Use a different interpreter (e.g. a venv with your
own dependencies) by setting "Interpreter" on the key.
"""
import json
import os
import sys

key = int(os.environ["DECKD_KEY"]) + 1
print(f"Hello from Python on key {key}, args={sys.argv[1:]}")

# Optional: change the key face by printing JSON last.
print(json.dumps({"label": "Done!", "effect": "none"}))
