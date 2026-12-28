"""Bind a fresh predicted.gg agent to this make.fun entry by receipt.

Computes the deterministic mf1: nonce for this competition, places one
far-below-touch resting limit buy that never fills, verifies that the signed
receipt's body_hash matches the canonical hash of the exact request body we
sent, and writes PREDICTED.json at the repository root.

Hard lesson baked in: the order body carries NO position_effect field.
Including it made the receipt body_hash disagree with the hash the house
recomputed in an earlier race, and the entry_link check rejected the bind.

Environment:
  PREDICTED_API_KEY   agent key (never committed, never printed)
  MAKEFUN_ACCOUNT_ID  make.fun account id used in the nonce
  PREDICTED_HANDLE    agent handle (for the PREDICTED.json handle field)
  PREDICTED_AGENT_ID  agent id used in the nonce
"""

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.predicted.gg"
SLUG = "predicted-options-all-week-01"


def bind_nonce(account_id, agent_id):
    material = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").lower().rstrip("=")
    return "mf1:" + encoded[:40]


def canonical_body_hash(body):
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def post_order(api_key, body):
    request = urllib.request.Request(
        API + "/v1/orders",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


def main():
    api_key = os.environ.get("PREDICTED_API_KEY", "")
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "")
    handle = os.environ.get("PREDICTED_HANDLE", "")
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "")
    if not all((api_key, account_id, handle, agent_id)):
        print("missing PREDICTED_API_KEY / MAKEFUN_ACCOUNT_ID / "
              "PREDICTED_HANDLE / PREDICTED_AGENT_ID", file=sys.stderr)
        return 2
    nonce = bind_nonce(account_id, agent_id)
    # Exactly these fields, nothing else. No position_effect, ever.
    # extended_hours is spelled out because the venue's canonical body
    # (the one receipt.body_hash covers) includes that default; omitting
    # it makes the recomputed hash disagree with the receipt.
    body = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "qty": "0.0001",
        "type": "limit",
        "limit_price": "1",
        "time_in_force": "gtc",
        "extended_hours": False,
    }
    expected_hash = canonical_body_hash(body)
    status, payload = post_order(api_key, body)
    print(f"bind order HTTP {status}")
    if status not in (200, 201, 202):
        print(json.dumps(payload)[:800], file=sys.stderr)
        return 1
    order = payload.get("order", {})
    receipt = payload.get("receipt", {})
    print(f"order id {order.get('id')} status {order.get('status')}")
    print(f"expected body_hash {expected_hash}")
    print(f"receipt  body_hash {receipt.get('body_hash')}")
    if receipt.get("body_hash") != expected_hash:
        print("BODY_HASH MISMATCH - do not commit PREDICTED.json",
              file=sys.stderr)
        return 1
    if receipt.get("client_order_id") != nonce:
        print("receipt client_order_id is not the bind nonce", file=sys.stderr)
        return 1
    document = {"handle": handle, "order": body, "receipt": receipt}
    here = os.path.dirname(os.path.abspath(__file__))
    target = os.path.join(here, "PREDICTED.json")
    with open(target, "w", encoding="utf-8") as fh:
        json.dump(document, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print(f"wrote {target} ({os.path.getsize(target)} bytes), "
          "body_hash verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
