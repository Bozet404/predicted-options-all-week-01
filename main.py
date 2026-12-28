"""Quiet Harbor Options - sandbox entrypoint.

The grader runs this file with no network and no secrets. Its one job is to
copy the bind-by-receipt file next to it into the output directory, byte for
byte, so the house can verify which predicted.gg agent this entry races.
The live trading bot is bot.py; it never runs inside the sandbox.
"""

import json
import os
import shutil
import sys

MAX_BIND_BYTES = 16384


def candidate_sources():
    """Places PREDICTED.json may sit, best first."""
    here = os.path.dirname(os.path.abspath(__file__))
    seen = []
    for path in ("/bot/PREDICTED.json", os.path.join(here, "PREDICTED.json"),
                 os.path.join(os.getcwd(), "PREDICTED.json")):
        if path not in seen:
            seen.append(path)
    return seen


def main():
    source = None
    for path in candidate_sources():
        if os.path.isfile(path):
            source = path
            break
    if source is None:
        print("PREDICTED.json not found beside the entrypoint", file=sys.stderr)
        return 1
    with open(source, "rb") as fh:
        raw = fh.read()
    if len(raw) > MAX_BIND_BYTES:
        print(f"PREDICTED.json is {len(raw)} bytes, over the "
              f"{MAX_BIND_BYTES} byte cap", file=sys.stderr)
        return 1
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        print(f"PREDICTED.json is not valid UTF-8 JSON: {error}",
              file=sys.stderr)
        return 1
    handle = document.get("handle")
    receipt = document.get("receipt") or {}
    if not handle or not receipt.get("signature"):
        print("PREDICTED.json lacks a handle or a signed receipt",
              file=sys.stderr)
        return 1
    print(f"bind file ok: handle={handle} "
          f"nonce={(document.get('order') or {}).get('client_order_id')}")
    out_dir = "/output" if os.path.isdir("/output") else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "output")
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(out_dir, "PREDICTED.json")
    if os.path.abspath(source) != os.path.abspath(target):
        shutil.copyfile(source, target)
    with open(target, "rb") as fh:
        size = len(fh.read())
    print(f"copied PREDICTED.json ({size} bytes) to {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
