#!/usr/bin/env python3
"""Solana hourly momentum rotator for agent-fun/bars-replay/v1.

Fresh strategy, stdlib only, deterministic. Cross-sectional multi-horizon
momentum with volatility normalisation, a market-breadth exposure dial,
fast exits when a held symbol's momentum flips, and a fee-aware rebalance
band so hourly rotation does not bleed the 10bps fee + 5bps slippage.

Sizing is deliberately aggressive (the lesson of prior slow/small bots):
target weights come from a softmax over the top-ranked symbols, capped at
the harness max weight, and winners are compounded by re-targeting every
bar against current equity. A cash reserve is kept so buys in a reply are
never starved by sells in the same reply (sell proceeds do not fund buys
in the same reply under this protocol).
"""
import json
import math
import sys

# --- tunables -------------------------------------------------------------
TOP_K = 6                # symbols held at once (cap is 25% weight each)
BAND = 0.08              # rebalance band: ignore diffs under 8% of equity
EXIT_SCORE = -1.20       # held symbol below this score is sold outright
CASH_RESERVE = 0.05      # fraction of equity kept as buy-funding reserve
SOFTMAX_TEMP = 0.50
# Score weights on vol-normalised log returns. Hourly Solana bars show
# weak short-horizon continuation but clear 12-24h mean reversion, so the
# book leans contrarian at a day horizon and only lightly momentum intraday.
W_R1, W_R3, W_R12, W_R24, W_EMA = 0.30, 0.30, -0.50, -1.50, -0.60
EXPO_FLOOR, EXPO_K = 0.08, 14.0
# Execution ladders (max_slippage_bps vs decision close). Buys are sliced:
# the first slice only fills if the next open dips below the decision
# close, later slices accept progressively more chase. Sells mirror it:
# trim into strength first, accept weakness only on the last slice.
BUY_LADDER = (0, 8, 20, 45)
SELL_LADDER = (45, 90, 180, 320)
EXIT_SLIPPAGE_BPS = 400


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.max_weight = hello["caps"]["max_weight_bps"] / 10000.0
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup = hello.get("warmup_bars", 0)
        self.closes = {s: [] for s in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}  # symbol -> (qty, cost)
        self.seq = -1
        self.peak_equity = self.equity

    # -- accounting helpers -------------------------------------------------
    def value(self, symbol, qty):
        bar = self.latest.get(symbol)
        if bar is None or qty == 0:
            return 0
        m = self.meta[symbol]
        return qty * int(bar["c"]) * 10 ** self.quote_scale // 10 ** (
            m["qty_scale"] + m["price_scale"])

    def weight(self, symbol):
        if self.equity <= 0:
            return 0.0
        held = self.positions.get(symbol)
        return self.value(symbol, held[0] if held else 0) / self.equity

    # -- signal -------------------------------------------------------------
    def score(self, symbol):
        """Contrarian-day / momentum-hour score; None without history."""
        c = self.closes[symbol]
        if len(c) < 3:
            return None
        rets = [math.log(c[i] / c[i - 1]) for i in range(max(1, len(c) - 24), len(c))]
        mean = sum(rets) / len(rets)
        vol = max(math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets)), 0.0015)

        def r(h):
            return math.log(c[-1] / c[-1 - h]) / (vol * math.sqrt(h)) if len(c) > h else 0.0

        ema = c[max(0, len(c) - 72)]
        for p in c[max(0, len(c) - 72) + 1:]:
            ema += (2.0 / 25.0) * (p - ema)
        dist = math.log(c[-1] / ema) / vol
        return W_R1 * r(1) + W_R3 * r(3) + W_R12 * r(12) + W_R24 * r(24) + W_EMA * dist

    def exposure(self):
        """Market-trend dial: near-full risk when the board's 6h/24h trend
        is up (compounding with buy-and-hold, then beating it on tilt),
        defensive cash when it is down (where buy-and-hold bleeds)."""
        def mkt(h):
            vals = [math.log(self.closes[s][-1] / self.closes[s][-1 - h])
                    for s in self.symbols if len(self.closes[s]) > h]
            return sum(vals) / len(vals) if vals else 0.0
        trend = mkt(24) + mkt(6)
        expo = EXPO_FLOOR + (1.0 - EXPO_FLOOR) / (1.0 + math.exp(-EXPO_K * trend))
        return min(1.0, expo) * (1.0 - CASH_RESERVE)

    def targets(self, scores):
        ranked = sorted(
            ((s, v) for s, v in scores.items() if v is not None),
            key=lambda kv: (-kv[1], kv[0]))
        if not ranked:
            return {}
        expo = self.exposure()
        picks = ranked[:TOP_K]
        raw = {s: math.exp(v / SOFTMAX_TEMP) for s, v in picks}
        tot = sum(raw.values())
        weights = {s: min(self.max_weight, expo * raw[s] / tot) for s, _ in picks}
        for _ in range(3):
            spare = expo - sum(weights.values())
            room = [s for s, _ in picks if weights[s] < self.max_weight - 1e-9]
            if spare <= 0.001 or not room:
                break
            add = spare / len(room)
            for s in room:
                weights[s] = min(self.max_weight, weights[s] + add)
        return weights

    # -- decision -----------------------------------------------------------
    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            sym = bar["symbol"]
            if sym in self.closes:
                self.closes[sym].append(int(bar["c"]))
                self.latest[sym] = bar
        acct = batch["account"]
        self.cash = int(acct["cash_quote_units"])
        self.equity = int(acct["equity_quote_units"])
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in acct["positions"]}
        self.peak_equity = max(self.peak_equity, self.equity)
        if self.seq < self.warmup or self.equity <= 0:
            return []

        scores = {s: self.score(s) for s in self.symbols}
        tgt = self.targets(scores)
        # Drawdown brake: deep underwater, halve exposure targets.
        if self.peak_equity > 0 and self.equity < 0.88 * self.peak_equity:
            tgt = {s: w * 0.55 for s, w in tgt.items()}

        sells, buys = [], []
        for sym in self.symbols:
            cur = self.weight(sym)
            want = tgt.get(sym, 0.0)
            held = self.positions.get(sym)
            sc = scores.get(sym)
            if held and held[0] > 0:
                if sc is not None and sc < EXIT_SCORE and want == 0.0:
                    sells.append((sym, held[0], True))  # fast full exit
                    continue
                if cur - want > BAND:
                    frac = min(1.0, (cur - want) / cur) if cur > 0 else 1.0
                    qty = int(held[0] * frac)
                    if qty > 0 and self.value(sym, qty) >= self.min_notional:
                        sells.append((sym, qty, False))
            if want - cur > BAND:
                notional = int((want - cur) * self.equity)
                if notional >= self.min_notional:
                    buys.append((sym, notional, want - cur))

        # Expand into execution-ladder slices within the order cap.
        base = [("sell", sym, qty, is_exit) for sym, qty, is_exit in sells]
        buys.sort(key=lambda b: -b[2])
        cash_left = self.cash
        for sym, notional, _gap in buys:
            spend = min(notional, cash_left)
            if spend >= self.min_notional:
                base.append(("buy", sym, spend, False))
                cash_left -= spend
        orders = []
        if base:
            slices = max(1, min(4, self.max_orders // len(base)))
            for side, sym, amount, is_exit in base:
                ladder = (EXIT_SLIPPAGE_BPS,) if is_exit else (
                    BUY_LADDER if side == "buy" else SELL_LADDER)
                n = 1 if is_exit else slices
                per = amount // n
                for i in range(n):
                    part = per if i < n - 1 else amount - per * (n - 1)
                    if part <= 0:
                        continue
                    if side == "buy" and part < self.min_notional:
                        continue
                    if side == "sell" and part < amount and \
                            self.value(sym, part) < self.min_notional:
                        continue
                    order = {"side": side, "symbol": sym,
                             "max_slippage_bps": ladder[min(i, len(ladder) - 1)]}
                    if side == "buy":
                        order["notional_quote_units"] = str(part)
                    else:
                        order["qty"] = str(part)
                    orders.append(order)
        return orders[: self.max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg) if bot else []
            for i, o in enumerate(orders):
                o2 = {"side": o["side"], "client_id": "o%d-%d" % (msg["seq"], i)}
                o2.update({k: v for k, v in o.items() if k != "side"})
                orders[i] = o2
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
