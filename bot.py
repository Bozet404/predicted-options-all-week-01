"""Quiet Harbor Options - live race bot for predicted.gg.

Strategy, in one paragraph: sell defined-risk put spreads, slowly. The race
score is MPPM at gamma 10 over five NYSE sessions, which punishes variance
and drawdown far more than it rewards a lucky spike, so this bot keeps most
of the account in cash, risks at most about two percent of equity across
four small bull put spreads (SPY and QQQ listed options, BTC and ETH Deribit
options), opens each spread long-leg first so it is never naked short, takes
profit when half the credit has decayed, and cuts a spread when the loss
reaches twice the credit or the underlying closes through the short strike.
A hard equity brake flattens everything and stops new openings if equity
falls 0.8 percent from its peak. No averaging down, no revenge trades, at
most a handful of orders a day.

Every race order is tagged client_order_id mf1.<commit8>.<n> with a
monotonic counter kept in the state file, where commit8 is the first eight
hex characters of the submitted commit. The bot refuses to trade live until
that tag is configured, so an untagged order can never slip out.

Environment:
  PREDICTED_API_KEY  agent key (never committed, never printed)
  QH_COMMIT8         first 8 hex chars of the submitted commit SHA
  QH_STATE           state file path (default ./quiet-harbor-state.json)
  QH_LOG             log file path (default stdout only)
  QH_DRY_RUN=1       plan and log only, send no orders
  QH_ONCE=1          one tick, then exit
  QH_POLL_SECONDS    seconds between ticks (default 300)
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.predicted.gg"
START_EQUITY = 100000.0
BRAKE_DRAWDOWN = 0.008          # flatten + stop opening at -0.8% from peak
TAKE_PROFIT_FRACTION = 0.50     # close when half the credit has decayed
STOP_LOSS_MULTIPLE = 2.0        # close when loss reaches 2x the credit
MAX_ORDERS_PER_DAY = 12
RACE_END = "2027-01-04T21:30:00Z"

# The four spreads. US legs trade only in the regular NYSE session; Deribit
# legs trade around the clock. Strikes are chosen from live spot at open
# time: short strike a few percent below spot, long strike one width lower.
PLAN = [
    {"name": "spy-put-spread", "venue": "us", "underlying": "SPY",
     "price_class": "stock", "expiry": "2027-01-15", "short_pct": 0.965,
     "width": 10.0, "strike_step": 5.0, "qty": "1", "multiplier": 100.0},
    {"name": "qqq-put-spread", "venue": "us", "underlying": "QQQ",
     "price_class": "stock", "expiry": "2027-01-15", "short_pct": 0.960,
     "width": 10.0, "strike_step": 5.0, "qty": "1", "multiplier": 100.0},
    {"name": "btc-put-spread", "venue": "deribit", "underlying": "BTC-USD",
     "price_class": "crypto", "expiry": "2027-01-08", "short_pct": 0.920,
     "width": 4000.0, "strike_step": 1000.0, "qty": "0.05",
     "multiplier": 1.0},
    {"name": "eth-put-spread", "venue": "deribit", "underlying": "ETH-USD",
     "price_class": "crypto", "expiry": "2027-01-08", "short_pct": 0.900,
     "width": 100.0, "strike_step": 50.0, "qty": "0.5", "multiplier": 1.0},
]


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message):
    line = f"{now_iso()} {message}"
    print(line, flush=True)
    path = os.environ.get("QH_LOG", "")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


class Venue:
    """Thin predicted.gg HTTP client with small, patient retries."""

    def __init__(self, api_key):
        self.api_key = api_key

    def call(self, method, path, body=None):
        last_error = None
        for attempt in range(3):
            request = urllib.request.Request(
                API + path,
                data=json.dumps(body).encode("utf-8") if body else None,
                headers={"Authorization": f"Bearer {self.api_key}",
                         "Content-Type": "application/json"},
                method=method)
            try:
                with urllib.request.urlopen(request, timeout=30) as resp:
                    return resp.status, json.loads(resp.read().decode())
            except urllib.error.HTTPError as error:
                raw = error.read().decode("utf-8", "replace")
                try:
                    return error.code, json.loads(raw or "{}")
                except json.JSONDecodeError:
                    return error.code, {"raw": raw[:400]}
            except Exception as error:  # flaky egress: retry, never guess
                last_error = error
                time.sleep(2 * (attempt + 1))
        # Last resort: curl survives chunked responses urllib truncates on
        # this network. The key goes in via stdin config, never argv.
        try:
            return self._call_curl(method, path, body)
        except Exception:
            raise RuntimeError(f"{method} {path} failed: {last_error}")

    def _call_curl(self, method, path, body):
        config = (f'header = "Authorization: Bearer {self.api_key}"\n'
                  'header = "Content-Type: application/json"\n')
        argv = ["curl", "-s", "-m", "60", "-K", "-", "-X", method,
                "-w", "\n%{http_code}", API + path]
        if body:
            argv += ["--data-binary", json.dumps(body)]
        out = subprocess.run(argv, input=config, capture_output=True,
                             text=True, timeout=90)
        text, _, code = out.stdout.rpartition("\n")
        return int(code), json.loads(text or "{}")

    def account(self):
        status, payload = self.call("GET", "/v1/account")
        if status != 200:
            raise RuntimeError(f"account HTTP {status}: {payload}")
        return payload

    def positions(self):
        status, payload = self.call("GET", "/v1/positions")
        if status != 200:
            raise RuntimeError(f"positions HTTP {status}: {payload}")
        return payload.get("items", [])

    def spot(self, price_class, symbol):
        # Large chunked payload: curl first, it does not truncate here.
        path = f"/v1/assets/{price_class}/{symbol}/prices?window=1d"
        try:
            status, payload = self._call_curl("GET", path, None)
        except Exception:
            status, payload = self.call("GET", path)
        if status != 200 or not payload.get("points"):
            raise RuntimeError(f"spot {symbol} HTTP {status}")
        return float(payload["points"][-1]["price"])

    def instruments(self, underlying):
        """All option contracts for one underlying, following the cursor."""
        items, cursor = [], None
        for _ in range(30):
            params = {"underlying": underlying, "asset_class": "option",
                      "limit": 500}
            if cursor:
                params["cursor"] = cursor
            try:
                status, payload = self._call_curl(
                    "GET", "/v1/instruments?" + urllib.parse.urlencode(params),
                    None)
            except Exception:
                status, payload = self.call(
                    "GET", "/v1/instruments?" + urllib.parse.urlencode(params))
            if status != 200:
                raise RuntimeError(f"instruments {underlying} HTTP {status}")
            items.extend(payload.get("items", []))
            cursor = payload.get("next_cursor")
            if not payload.get("has_more") or not cursor:
                break
        return items

    def order(self, body):
        return self.call("POST", "/v1/orders", body)


def load_state(path):
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {"counter": 0, "spreads": {}, "peak_equity": START_EQUITY,
            "orders_day": "", "orders_today": 0, "halted": False}


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


def nyse_regular_session(moment=None):
    """True during 9:30-16:00 New York time, Mon-Fri (winter: UTC-5)."""
    moment = moment or datetime.now(timezone.utc)
    if moment.weekday() >= 5:
        return False
    minutes = moment.hour * 60 + moment.minute
    return 14 * 60 + 30 <= minutes < 21 * 60


def floor_to_step(value, step):
    return int(value / step) * step


def us_symbol(underlying, expiry, strike):
    year, month, day = expiry[2:4], expiry[5:7], expiry[8:10]
    return f"{underlying}{year}{month}{day}P{int(round(strike * 1000)):08d}"


def deribit_symbol(underlying, expiry, strike):
    months = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
              "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
    coin = underlying.split("-")[0]
    day = int(expiry[8:10])
    month = months[int(expiry[5:7]) - 1]
    year = expiry[2:4]
    return f"{coin}_USDC-{day}{month}{year}-{int(round(strike))}-P"


def choose_strikes(plan, spot, contracts):
    """Pick short/long put strikes that actually exist in the listing."""
    puts = sorted({float(c["strike"]) for c in contracts
                   if c.get("expiration") == plan["expiry"]
                   and c.get("option_type") == "put"})
    if not puts:
        return None
    target = spot * plan["short_pct"]
    below = [s for s in puts if s <= target]
    if not below:
        return None
    short_strike = max(below)
    long_target = short_strike - plan["width"]
    long_below = [s for s in puts if s <= long_target]
    if not long_below:
        return None
    return short_strike, max(long_below)


def symbol_for(plan, strike):
    if plan["venue"] == "us":
        return us_symbol(plan["underlying"], plan["expiry"], strike)
    return deribit_symbol(plan["underlying"], plan["expiry"], strike)


class Bot:
    def __init__(self, venue, state, state_path, commit8, dry_run):
        self.venue = venue
        self.state = state
        self.state_path = state_path
        self.commit8 = commit8
        self.dry_run = dry_run

    def next_tag(self):
        self.state["counter"] += 1
        return f"mf1.{self.commit8}.{self.state['counter']}"

    def send(self, plan, symbol, side, qty):
        """One single-leg market order, tagged. Returns (status, payload)."""
        today = now_iso()[:10]
        if self.state.get("orders_day") != today:
            self.state["orders_day"] = today
            self.state["orders_today"] = 0
        if self.state["orders_today"] >= MAX_ORDERS_PER_DAY:
            log(f"daily order cap reached, skipping {side} {symbol}")
            return None, {}
        tag = self.next_tag()
        body = {"client_order_id": tag, "symbol": symbol,
                "asset_class": "option", "side": side, "qty": qty,
                "type": "market",
                "time_in_force": "day" if plan["venue"] == "us" else "gtc"}
        self.state["orders_today"] += 1
        save_state(self.state_path, self.state)
        if self.dry_run:
            log(f"DRY-RUN would send {tag} {side} {qty} {symbol}")
            return 0, {"order": {"status": "dry-run", "filled_qty": qty,
                                 "avg_fill_price": "0"}}
        status, payload = self.venue.order(body)
        order = payload.get("order", {})
        log(f"order {tag} {side} {qty} {symbol} -> HTTP {status} "
            f"status={order.get('status')} filled={order.get('filled_qty')} "
            f"avg={order.get('avg_fill_price')} reason={order.get('reason')}")
        if status not in (200, 201, 202):
            log(f"order error body: {json.dumps(payload)[:500]}")
            return status, payload
        # Fills are asynchronous: a 202 "accepted" is not a fill, and it is
        # not a failure either. Poll the order until it settles before
        # deciding anything - unwinding on "accepted" once left a naked
        # short when every leg filled a second later.
        order_id = order.get("id")
        for _ in range(15):
            if order.get("status") in ("filled", "rejected", "cancelled",
                                       "expired"):
                break
            if self.filled(payload):
                break
            time.sleep(2)
            poll_status, poll_payload = self.venue.call(
                "GET", f"/v1/orders/{order_id}")
            if poll_status == 200:
                payload = {"order": poll_payload.get("order", poll_payload)}
                order = payload["order"]
        log(f"order {tag} settled status={order.get('status')} "
            f"filled={order.get('filled_qty')} "
            f"avg={order.get('avg_fill_price')} reason={order.get('reason')}")
        return status, payload

    @staticmethod
    def filled(payload):
        order = payload.get("order", {})
        try:
            return float(order.get("filled_qty") or 0) > 0
        except (TypeError, ValueError):
            return False

    @staticmethod
    def fill_price(payload):
        order = payload.get("order", {})
        try:
            return float(order.get("avg_fill_price") or 0)
        except (TypeError, ValueError):
            return 0.0

    def open_spread(self, plan):
        spot = self.venue.spot(plan["price_class"], plan["underlying"])
        contracts = self.venue.instruments(plan["underlying"])
        strikes = choose_strikes(plan, spot, contracts)
        if strikes is None:
            log(f"{plan['name']}: no listed strikes for {plan['expiry']}, "
                f"spot={spot}")
            return
        short_strike, long_strike = strikes
        long_symbol = symbol_for(plan, long_strike)
        short_symbol = symbol_for(plan, short_strike)
        log(f"{plan['name']}: spot={spot} opening put spread "
            f"short {short_symbol} long {long_symbol} qty {plan['qty']}")
        # Long hedge first: never naked short, even for one tick.
        status, long_payload = self.send(plan, long_symbol, "buy",
                                         plan["qty"])
        if status is None or not self.filled(long_payload):
            log(f"{plan['name']}: long leg did not fill, not opening")
            return
        status, short_payload = self.send(plan, short_symbol, "sell",
                                          plan["qty"])
        if status is None or not self.filled(short_payload):
            log(f"{plan['name']}: short leg did not fill, unwinding long")
            self.send(plan, long_symbol, "sell", plan["qty"])
            return
        credit = (self.fill_price(short_payload)
                  - self.fill_price(long_payload)) * float(plan["qty"]) \
            * plan["multiplier"]
        self.state["spreads"][plan["name"]] = {
            "short_symbol": short_symbol, "long_symbol": long_symbol,
            "short_strike": short_strike, "long_strike": long_strike,
            "qty": plan["qty"], "credit_usd": credit,
            "opened_at": now_iso(), "status": "open"}
        save_state(self.state_path, self.state)
        log(f"{plan['name']}: open, net credit ${credit:.2f}")

    def close_spread(self, plan, record, why):
        log(f"{plan['name']}: closing ({why})")
        # Buy back the short first, then sell the long hedge.
        self.send(plan, record["short_symbol"], "buy", record["qty"])
        self.send(plan, record["long_symbol"], "sell", record["qty"])
        record["status"] = "closed"
        record["closed_at"] = now_iso()
        record["close_reason"] = why
        save_state(self.state_path, self.state)

    def spread_mark(self, record, positions):
        """Current cost to close, in USD, from position marks."""
        by_symbol = {p.get("symbol"): p for p in positions}
        total = 0.0
        for key in ("short_symbol", "long_symbol"):
            position = by_symbol.get(record[key])
            if position is None:
                return None
            value = position.get("market_value")
            if value is None:
                return None
            total += float(value)
        return -total  # short value is negative; cost to close is its flip

    def plan_positions(self, plan, positions):
        """Open positions that belong to this plan's contract family."""
        if plan["venue"] == "us":
            prefix = us_symbol(plan["underlying"], plan["expiry"], 0)[:9]
        else:
            prefix = deribit_symbol(plan["underlying"], plan["expiry"],
                                    0).rsplit("-", 2)[0]
        return [p for p in positions
                if str(p.get("symbol", "")).startswith(prefix)
                and float(p.get("qty") or 0) != 0]

    @staticmethod
    def strike_of(plan, symbol):
        if plan["venue"] == "us":
            return int(symbol[-8:]) / 1000.0
        return float(symbol.rsplit("-", 2)[1])

    def reconcile(self, plan, positions):
        """Adopt existing legs; hedge a naked short before anything else."""
        record = self.state["spreads"].get(plan["name"])
        if record and record.get("status") == "open":
            return
        legs = self.plan_positions(plan, positions)
        if not legs:
            return
        shorts = [p for p in legs if float(p["qty"]) < 0]
        longs = [p for p in legs if float(p["qty"]) > 0]
        if shorts and longs:
            short, long = shorts[0], longs[0]
            credit = (float(short.get("avg_cost") or 0)
                      - float(long.get("avg_cost") or 0)) \
                * abs(float(short["qty"])) * plan["multiplier"]
            self.state["spreads"][plan["name"]] = {
                "short_symbol": short["symbol"],
                "long_symbol": long["symbol"],
                "short_strike": self.strike_of(plan, short["symbol"]),
                "long_strike": self.strike_of(plan, long["symbol"]),
                "qty": str(abs(float(short["qty"]))),
                "credit_usd": credit, "opened_at": now_iso(),
                "status": "open", "adopted": True}
            save_state(self.state_path, self.state)
            log(f"{plan['name']}: adopted existing spread "
                f"{short['symbol']} / {long['symbol']} credit ${credit:.2f}")
        elif shorts:
            short = shorts[0]
            short_strike = self.strike_of(plan, short["symbol"])
            qty = str(abs(float(short["qty"])))
            if not self.venue_open(plan):
                log(f"{plan['name']}: NAKED SHORT {short['symbol']} "
                    "waiting for venue to hedge")
                return
            contracts = self.venue.instruments(plan["underlying"])
            puts = sorted({float(c["strike"]) for c in contracts
                           if c.get("expiration") == plan["expiry"]
                           and c.get("option_type") == "put"
                           and float(c["strike"])
                           <= short_strike - plan["width"]})
            if not puts:
                log(f"{plan['name']}: no hedge strike listed")
                return
            long_strike = max(puts)
            long_symbol = symbol_for(plan, long_strike)
            log(f"{plan['name']}: NAKED SHORT {short['symbol']}, "
                f"buying hedge {long_symbol}")
            status, payload = self.send(plan, long_symbol, "buy", qty)
            if status is None or not self.filled(payload):
                log(f"{plan['name']}: hedge did not fill, will retry")
                return
            credit = (float(short.get("avg_cost") or 0)
                      - self.fill_price(payload)) * float(qty) \
                * plan["multiplier"]
            self.state["spreads"][plan["name"]] = {
                "short_symbol": short["symbol"], "long_symbol": long_symbol,
                "short_strike": short_strike, "long_strike": long_strike,
                "qty": qty, "credit_usd": credit, "opened_at": now_iso(),
                "status": "open", "adopted": True}
            save_state(self.state_path, self.state)
            log(f"{plan['name']}: hedged, net credit ${credit:.2f}")

    def tick(self):
        account = self.venue.account()
        equity = float(account.get("equity") or 0)
        positions = self.venue.positions()
        self.state["peak_equity"] = max(self.state.get("peak_equity", equity),
                                        equity)
        drawdown = 1.0 - equity / self.state["peak_equity"] \
            if self.state["peak_equity"] else 0.0
        log(f"tick equity=${equity:.2f} peak=${self.state['peak_equity']:.2f} "
            f"drawdown={drawdown * 100:.3f}% positions={len(positions)} "
            f"counter={self.state['counter']} halted={self.state['halted']}")
        for position in positions:
            log(f"  position {position.get('symbol')} "
                f"qty={position.get('qty')} "
                f"value={position.get('market_value')} "
                f"upnl={position.get('unrealized_pnl')}")
        save_state(self.state_path, self.state)

        if drawdown >= BRAKE_DRAWDOWN and not self.state["halted"]:
            log("DRAWDOWN BRAKE: flattening and halting new openings")
            self.state["halted"] = True
            save_state(self.state_path, self.state)
            for plan in PLAN:
                record = self.state["spreads"].get(plan["name"])
                if record and record.get("status") == "open" and \
                        self.venue_open(plan):
                    self.close_spread(plan, record, "drawdown brake")
            return

        # Reconcile first: adopt or hedge anything already on the book.
        for plan in PLAN:
            self.reconcile(plan, positions)
        positions = self.venue.positions()

        # Manage open spreads before opening anything new.
        for plan in PLAN:
            record = self.state["spreads"].get(plan["name"])
            if not record or record.get("status") != "open":
                continue
            if not self.venue_open(plan):
                continue
            credit = float(record.get("credit_usd") or 0)
            cost = self.spread_mark(record, positions)
            spot = self.venue.spot(plan["price_class"], plan["underlying"])
            if spot < float(record["short_strike"]):
                self.close_spread(plan, record,
                                  f"spot {spot} through short strike")
            elif cost is not None and credit > 0 and \
                    cost <= credit * (1.0 - TAKE_PROFIT_FRACTION):
                self.close_spread(plan, record,
                                  f"take profit, close cost ${cost:.2f} "
                                  f"vs credit ${credit:.2f}")
            elif cost is not None and credit > 0 and \
                    cost >= credit * (1.0 + STOP_LOSS_MULTIPLE):
                self.close_spread(plan, record,
                                  f"stop loss, close cost ${cost:.2f} "
                                  f"vs credit ${credit:.2f}")

        if self.state["halted"]:
            log("halted: no new openings")
            return
        if now_iso() >= RACE_END:
            log("race window over: no new openings")
            return
        for plan in PLAN:
            record = self.state["spreads"].get(plan["name"])
            if record and record.get("status") in ("open", "closed"):
                continue
            if not self.venue_open(plan):
                log(f"{plan['name']}: venue closed, waiting")
                continue
            self.open_spread(plan)

    @staticmethod
    def venue_open(plan):
        if plan["venue"] == "deribit":
            return True
        return nyse_regular_session()


def main():
    api_key = os.environ.get("PREDICTED_API_KEY", "")
    commit8 = os.environ.get("QH_COMMIT8", "")
    dry_run = os.environ.get("QH_DRY_RUN") == "1"
    if not api_key:
        print("PREDICTED_API_KEY is required", file=sys.stderr)
        return 2
    if not dry_run and (len(commit8) != 8 or
                        any(c not in "0123456789abcdef" for c in commit8)):
        print("QH_COMMIT8 must be the 8 hex chars of the submitted commit; "
              "refusing to trade untagged", file=sys.stderr)
        return 2
    if dry_run and not commit8:
        commit8 = "dryrun00"
    state_path = os.environ.get("QH_STATE", "./quiet-harbor-state.json")
    state = load_state(state_path)
    bot = Bot(Venue(api_key), state, state_path, commit8, dry_run)
    poll = int(os.environ.get("QH_POLL_SECONDS", "300"))
    log(f"quiet harbor bot start dry_run={dry_run} commit8={commit8} "
        f"poll={poll}s")
    while True:
        try:
            bot.tick()
        except Exception as error:
            log(f"tick error: {error}")
        if os.environ.get("QH_ONCE") == "1":
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())
