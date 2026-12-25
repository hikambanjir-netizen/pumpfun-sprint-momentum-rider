"""Pumpfun Sprint Momentum Rider — deterministic paper-trading bot.

Strategy (fresh, risk-disciplined momentum riding on pump.fun bonding curves):
- Only buy coins already proving demand: real quote reserves in a liquid band,
  strong net SOL inflow over the last 2 minutes, many distinct buyers, buys
  dominating sells, no recent creator sell, and price (real reserves) rising
  versus 2 minutes ago without being absurdly parabolic versus 10 minutes ago.
- Size is capped by the harness 1%-of-real-reserve rule; we use most of that
  cap (with a safety margin so a small reserve dip does not reject the order)
  up to a fixed SOL ceiling, so early coins get small probes and proven coins
  get meaningful size. At most 5 positions (harness cap), preferring mints we
  have never round-tripped so the >=20 distinct-coin guardrail is met early.
- Exits are mechanical: hard stop-loss, take-profit, trailing stop once in
  profit, a time stop, and an inflow-collapse exit. No shorts, no leverage,
  no clock/env/random reads: every decision is a pure function of the batches.
"""
import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = 1_000_000_000

# --- tunable parameters (chosen by 4-slice dev backtest, robust not overfit) ---
P = {
    "min_real_sol": 3.0,          # liquidity floor for entry
    "max_real_sol": 40.0,         # above this the curve is late / near complete
    "min_age_sec": 45,            # let the first sniper seconds pass
    "max_age_sec": 5400,          # 90 min: stale coins rarely restart cleanly
    "win_sec": 120,               # inflow window
    "min_net_inflow_sol": 0.7,    # net buy SOL in window
    "min_net_inflow_frac": 0.03,  # ... or this fraction of real reserves
    "min_buys_win": 12,
    "min_unique_buyers_win": 9,
    "min_buy_sell_ratio": 2.3,    # buy SOL / (sell SOL + eps) in window
    "max_single_sell_frac": 0.35,  # biggest sell vs buy SOL in window
    "creator_sell_block_sec": 600,
    "min_rise_120": 0.02,         # real reserves vs ~120s ago
    "max_rise_600": 1.60,         # not already +160% in 10 min (buying the top)
    "size_cap_sol": 0.35,         # per-entry ceiling
    "size_cap_frac": 0.90,        # fraction of harness max_buy used
    "min_size_sol": 0.03,
    "stop_loss": -0.16,
    "take_profit": 0.30,
    "trail_arm": 0.12,            # trailing stop arms above +12%
    "trail_dist": 0.10,           # exit if give back 10 pts from peak pnl
    "time_stop_sec": 1500,        # 25 min max hold
    "stall_sec": 420,             # exit if held >7min and pnl still < +2%
    "stall_pnl": 0.02,
    "cooldown_sec": 600,          # per-mint re-entry cooldown after an exit
    "max_entries_per_mint": 2,
    "buy_slippage_bps": 1200,
    "sell_slippage_bps": 2000,
    "max_unique_buyers_win": 20,
    "use_scale_in": 1,
    "scale_in_pnl": 0.08,
    "scale_in_max_cost_sol": 1.20,
    "scale_in_size_sol": 0.35,
    "scale_in_gap_sec": 60,
    "use_pacing": 1,
    "pace_target_distinct": 26,
    "window_sec": 21600,
    "use_dip": 1,
}


class MintTrack:
    __slots__ = ("creator", "created_time", "trades", "snaps", "creator_sell_time",
                 "entries", "last_exit_time", "peak_real")

    def __init__(self):
        self.creator = None
        self.created_time = None
        self.trades = deque()   # (time, is_buy, sol_lamports, user)
        self.snaps = deque()    # (time, real_quote_lamports)
        self.creator_sell_time = -10**9
        self.entries = 0
        self.last_exit_time = -10**9
        self.peak_real = 0


class Strategy:
    def __init__(self, params=None):
        self.p = dict(P)
        if params:
            self.p.update(params)
        self.tracks = {}
        self.pos_meta = {}      # mint -> {entry_time, peak_pnl, cost}
        self.roundtripped = set()
        self.now = 0            # last block_time seen (deterministic, from data)
        self.start_time = None
        self.distinct_entered = set()

    # ---------- feature helpers ----------
    def _track(self, mint):
        t = self.tracks.get(mint)
        if t is None:
            t = MintTrack()
            self.tracks[mint] = t
        return t

    def _ingest(self, batch):
        for e in batch["events"]:
            kind = e["event"]
            bt = e.get("block_time") or e.get("timestamp")
            if bt is not None:
                bt = int(bt)
                if self.start_time is None:
                    self.start_time = bt
                if bt > self.now:
                    self.now = bt
            mint = e["mint"]
            tr = self._track(mint)
            if kind == "CreateEvent":
                tr.creator = e.get("creator") or e.get("user")
                if bt is not None:
                    tr.created_time = bt
            elif kind == "TradeEvent":
                t = bt if bt is not None else self.now
                sol = int(e.get("sol_amount") or e.get("quote_amount") or 0)
                is_buy = bool(e.get("is_buy"))
                user = e.get("user")
                tr.trades.append((t, is_buy, sol, user))
                real = int(e.get("real_quote_reserves") or 0)
                tr.snaps.append((t, real))
                if real > tr.peak_real:
                    tr.peak_real = real
                creator = e.get("creator") or tr.creator
                if creator and user == creator and not is_buy:
                    tr.creator_sell_time = t
                # prune old history (keep 15 min)
                cutoff = t - 900
                while tr.trades and tr.trades[0][0] < cutoff:
                    tr.trades.popleft()
                while tr.snaps and tr.snaps[0][0] < cutoff:
                    tr.snaps.popleft()

    def _window_stats(self, tr, win):
        cutoff = self.now - win
        buy_sol = sell_sol = 0
        buys = sells = 0
        buyers = set()
        max_sell = 0
        for (t, is_buy, sol, user) in reversed(tr.trades):
            if t < cutoff:
                break
            if is_buy:
                buy_sol += sol
                buys += 1
                if user:
                    buyers.add(user)
            else:
                sell_sol += sol
                sells += 1
                if sol > max_sell:
                    max_sell = sol
        return buy_sol, sell_sol, buys, sells, len(buyers), max_sell

    def _real_ago(self, tr, sec):
        target = self.now - sec
        best = None
        for (t, real) in tr.snaps:
            if t <= target:
                best = real
            else:
                break
        return best

    @staticmethod
    def _mark_value_lamports(curve, token_amount):
        """Estimated net SOL from selling token_amount into the curve now."""
        vt = curve.virtual_token_reserves
        vq = curve.virtual_quote_reserves
        if vt <= 0 or vq <= 0 or token_amount <= 0:
            return 0
        gross = vq - (vt * vq) // (vt + token_amount)
        return gross * 9875 // 10000  # minus ~125bps protocol+creator fee

    # ---------- main decision ----------
    def on_batch(self, state, batch):
        self._ingest(batch)
        p = self.p
        orders = []
        pending_mints = {o.order["mint"] for o in state.pending.values()}

        # ---- exits first (free slots, lock in / cut losses) ----
        for mint in sorted(state.positions):
            if mint in pending_mints:
                continue
            curve = state.curves.get(mint)
            hold = state.positions[mint]
            if curve is None or hold.cost_lamports <= 0:
                continue
            meta = self.pos_meta.get(mint)
            if meta is None:
                meta = {"entry_time": self.now, "peak_pnl": -9.9}
                self.pos_meta[mint] = meta
            value = self._mark_value_lamports(curve, hold.token_amount)
            pnl = value / hold.cost_lamports - 1.0
            if pnl > meta["peak_pnl"]:
                meta["peak_pnl"] = pnl
            held = self.now - meta["entry_time"]
            tr = self.tracks.get(mint)
            reason = None
            if curve.complete:
                reason = None  # harness closes it; ordering would be rejected
            elif pnl <= p["stop_loss"]:
                reason = "stop"
            elif pnl >= p["take_profit"]:
                reason = "tp"
            elif meta["peak_pnl"] >= p["trail_arm"] and pnl <= meta["peak_pnl"] - p["trail_dist"]:
                reason = "trail"
            elif held >= p["time_stop_sec"]:
                reason = "time"
            elif held >= p["stall_sec"] and pnl < p["stall_pnl"]:
                reason = "stall"
            elif tr is not None and self.now - tr.creator_sell_time <= 120 and pnl < 0.05:
                reason = "creator_dump"
            if reason:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": hold.token_amount,
                               "max_slippage_bps": p["sell_slippage_bps"]})
                if tr is not None:
                    tr.last_exit_time = self.now
                self.roundtripped.add(mint)
                self.pos_meta.pop(mint, None)

        # ---- scale into winners (cap grows as real reserves grow) ----
        if p["use_scale_in"]:
            for mint in sorted(state.positions):
                if mint in pending_mints or len(orders) >= 16:
                    continue
                if any(o["mint"] == mint for o in orders):
                    continue
                curve = state.curves.get(mint)
                hold = state.positions[mint]
                meta = self.pos_meta.get(mint)
                tr = self.tracks.get(mint)
                if curve is None or meta is None or tr is None or curve.complete:
                    continue
                if hold.cost_lamports >= p["scale_in_max_cost_sol"] * SOL:
                    continue
                if self.now - meta.get("last_add", -10**9) < p["scale_in_gap_sec"]:
                    continue
                value = self._mark_value_lamports(curve, hold.token_amount)
                pnl = value / hold.cost_lamports - 1.0 if hold.cost_lamports else 0
                if pnl < p["scale_in_pnl"]:
                    continue
                buy_sol, sell_sol, buys, sells, uniq, max_sell = \
                    self._window_stats(tr, p["win_sec"])
                if buy_sol - sell_sol < 0.3 * SOL:
                    continue
                if self.now - tr.creator_sell_time < 300:
                    continue
                cap = state.max_buy_lamports(mint)
                room = p["scale_in_max_cost_sol"] * SOL - hold.cost_lamports
                size = int(min(p["scale_in_size_sol"] * SOL, cap * p["size_cap_frac"], room))
                if size < 0.02 * SOL:
                    continue
                if size + state.tx_fee_lamports() > state.free_cash_lamports():
                    continue
                orders.append({"side": "buy", "mint": mint, "quote_lamports": size,
                               "max_slippage_bps": p["buy_slippage_bps"]})
                meta["last_add"] = self.now

        # ---- entries ----
        # Pacing: the guardrail needs >=20 distinct round trips in 6h. If the
        # distinct-coin pace falls behind schedule, relax entry filters for
        # smaller probe sizes rather than missing the guardrail entirely.
        relaxed = False
        if p["use_pacing"] and self.start_time is not None:
            elapsed = max(0, self.now - self.start_time)
            expected = p["pace_target_distinct"] * elapsed / p["window_sec"]
            have = len(self.distinct_entered)
            if elapsed > 900 and have < expected - 1.5:
                relaxed = True
            if elapsed > p["window_sec"] * 0.75 and have < 22:
                relaxed = True
        slots_free = 5 - state.committed_position_count()
        if slots_free > 0 and len(orders) < 16:
            traded_now = []
            seen = set()
            for e in batch["events"]:
                if e["event"] == "TradeEvent" and e["mint"] not in seen:
                    seen.add(e["mint"])
                    traded_now.append(e["mint"])
            min_real = 1.5 if relaxed else p["min_real_sol"]
            min_net = p["min_net_inflow_sol"] * (0.45 if relaxed else 1.0)
            min_uniq = 4 if relaxed else p["min_unique_buyers_win"]
            min_buys = 5 if relaxed else p["min_buys_win"]
            min_ratio = 1.6 if relaxed else p["min_buy_sell_ratio"]
            cands = []
            for mint in traded_now:
                if mint in state.positions or mint in pending_mints:
                    continue
                if any(o["mint"] == mint for o in orders):
                    continue
                curve = state.curves.get(mint)
                tr = self.tracks.get(mint)
                if curve is None or tr is None or curve.complete:
                    continue
                real_sol = curve.real_quote_reserves / SOL
                if not (min_real <= real_sol <= p["max_real_sol"]):
                    continue
                age = None
                if tr.created_time is not None:
                    age = self.now - tr.created_time
                    if age < p["min_age_sec"] or age > p["max_age_sec"]:
                        continue
                if tr.entries >= p["max_entries_per_mint"]:
                    continue
                if self.now - tr.last_exit_time < p["cooldown_sec"]:
                    continue
                if self.now - tr.creator_sell_time < p["creator_sell_block_sec"]:
                    continue
                buy_sol, sell_sol, buys, sells, uniq, max_sell = \
                    self._window_stats(tr, p["win_sec"])
                net = (buy_sol - sell_sol) / SOL
                if uniq > p["max_unique_buyers_win"] and not relaxed:
                    continue
                dip = (curve.real_quote_reserves / tr.peak_real - 1.0) if tr.peak_real else 0.0
                is_dip = bool(p["use_dip"] and real_sol >= 8 and -0.60 <= dip <= -0.25
                              and age is not None and age >= 900)
                if is_dip:
                    if net < 0.3 or uniq < 5 or buy_sol < 1.5 * max(sell_sol, 1):
                        continue
                else:
                    if net < max(min_net, p["min_net_inflow_frac"] * real_sol):
                        continue
                    if buys < min_buys or uniq < min_uniq:
                        continue
                    if buy_sol < min_ratio * max(sell_sol, 1):
                        continue
                    if max_sell > p["max_single_sell_frac"] * max(buy_sol, 1):
                        continue
                    real120 = self._real_ago(tr, 120)
                    if real120 and real120 > 0 and not relaxed:
                        if curve.real_quote_reserves / real120 - 1.0 < p["min_rise_120"]:
                            continue
                    real600 = self._real_ago(tr, 600)
                    if real600 and real600 > 0:
                        if curve.real_quote_reserves / real600 - 1.0 > p["max_rise_600"]:
                            continue
                score = net / max(real_sol, 1.0) + 0.01 * uniq + 0.02 * buys
                if mint not in self.roundtripped and tr.entries == 0:
                    score += 0.05
                if is_dip:
                    score -= 0.03
                size_cap = 0.12 if relaxed else p["size_cap_sol"]
                cands.append((score, mint, size_cap))
            cands.sort(key=lambda x: (-x[0], x[1]))
            free_cash = state.free_cash_lamports()
            for score, mint, size_cap in cands:
                if slots_free <= 0 or len(orders) >= 16:
                    break
                cap = state.max_buy_lamports(mint)
                size = int(min(size_cap * SOL, cap * p["size_cap_frac"]))
                if size < p["min_size_sol"] * SOL:
                    continue
                if size + state.tx_fee_lamports() > free_cash:
                    continue
                orders.append({"side": "buy", "mint": mint, "quote_lamports": size,
                               "max_slippage_bps": p["buy_slippage_bps"]})
                tr = self.tracks[mint]
                tr.entries += 1
                self.distinct_entered.add(mint)
                self.pos_meta[mint] = {"entry_time": self.now, "peak_pnl": -9.9,
                                       "last_add": self.now}
                free_cash -= size + state.tx_fee_lamports()
                slots_free -= 1

        # Final safety guard before replying. (1) Never exceed the harness
        # per-batch order cap from hello -- exits come first in `orders`, so
        # truncation drops entries, not exits. (2) Orders decided in this
        # batch are not pending yet, so free_cash_lamports() ignores them:
        # scale-ins and entries together could overdraw cash and earn
        # insufficient_cash rejects that still pay the tx fee. Drop buys
        # whose amount + tx fee exceeds the remaining budget; sells are
        # always kept (their fee still counts against the budget).
        max_orders = int(state.hello.get("caps", {}).get("max_orders_per_batch") or 16)
        budget = state.free_cash_lamports()
        tx_fee = state.tx_fee_lamports()
        kept = []
        for o in orders:
            if len(kept) >= max_orders:
                break
            cost = tx_fee + (o["quote_lamports"] if o["side"] == "buy" else 0)
            if o["side"] == "buy" and cost > budget:
                continue
            budget -= cost
            kept.append(o)
        return kept


_strategy = Strategy()


def on_batch(state, batch):
    return _strategy.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
