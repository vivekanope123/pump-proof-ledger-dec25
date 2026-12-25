"""Proof-ledger pump.fun paper bot for a fresh six-hour window.

Nothing here knows any coin in advance.  A young curve only earns
size when a wide set of separate wallets is net buying it after an
early pullback, the flow is not one wallet in a trench coat, the
creator is not quietly exiting, no single shock sell just landed,
and the buyers are not the same ring spraying every new launch.
Price also has to be lifting off its recent low while staying near
its recent high, so entries chase confirmed demand, not a falling
knife and not a vertical blow-off either.

Sizing is a ledger of proof: a first capped tranche, then further
tranches only while price holds or steps up behind continuing net
inflow.  A false start therefore stays small, while a real runner
compounds as its reserve (and with it the per-order cap) grows.
Exits cut losers fast, trail a winner's giveback, bank the whole
position at a large gain, trim near graduation, and never ride a curve
into completion.  A cash floor that rises once equity is well
ahead, a drawdown breaker shrinking fresh goals, and small paced
probes on liquid mints keep the round-trip guardrail met with
margin in quiet windows too.  Deterministic throughout.
"""

import os
import sys
from collections import deque

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "vendor"))
import makefun_bot  # noqa: E402

LAM = 1_000_000_000
FEE_KEEP = 0.9875
WINDOW = 175            # slots of flow judged for crowd quality
TAPE = 1350             # slots of trade history retained per mint
AGE_LO, AGE_HI = 140, 1200
RES_LO, RES_HI = 15.0, 70.0
DIP_LO, DIP_HI = 0.04, 0.50
RUNUP_CAP = 4.0
MIN_BUYERS, MIN_BUYS = 36, 11
MIN_NET = 2.4           # SOL of net buying inside the window
TOP_SHARE_CAP = 0.20
SHOCK = 0.11            # one sell this share of reserve blocks entry
CREATOR_OUT = 0.6       # SOL of net creator selling tolerated
SPRAY_MINTS, SPRAY_SHARE, SPRAY_SPAN = 3, 0.22, 2800
BOUNCE, NEAR_HIGH = 0.025, 0.78
GOAL_X, GOAL_CAP = 1.5, 24.0
FIRST_SHARE, STEP = 0.07, 0.01
MAX_ADDS, FAST_ADDS = 15, 5
STOP, BANK_AT = 0.14, 0.60
TRAIL_ARM, TRAIL_GIVE = 0.32, 0.19
STUB_KEEP = 0.93
DOOR_RES, DOOR_SHARE, GONE_RES = 70.0, 0.3, 82.0
HOLD_CAP, STALE, STALE_GAIN = 2400, 850, 0.08
COOLDOWN = 550
PROBE_LAM = 21_000_000
BREAKER_DD, BREAKER_SCALE = 0.11, 0.35
MAX_POS, MAX_ORD = 5, 16


def spot(curve):
    toks = curve.virtual_token_reserves
    return curve.virtual_quote_reserves / toks if toks else 0.0


def reserve(curve):
    return curve.real_quote_reserves / LAM


def sell_value(held, curve):
    """Lamports a full exit returns pre-fee, curve impact included."""
    amt = held.token_amount
    return amt * curve.virtual_quote_reserves // (
        curve.virtual_token_reserves + amt)


class LedgerBot:
    def __init__(self):
        self.book = {}        # mint -> launch record dict
        self.open_pos = {}    # mint -> position dict
        self.cool = {}
        self.probe_sent = {}
        self.probe_seen = set()
        self.trips = 0
        self.wallet_book = {}  # wallet -> {mint: last buy slot}
        self.peak_equity = 10.0
        self.first_slot = None

    # intake --------------------------------------------------------
    def ingest(self, state, batch):
        slot, touched = batch["slot"], []
        for ev in batch["events"]:
            mint, kind = ev["mint"], ev["event"]
            if kind.endswith("CompleteEvent"):
                self.probe_sent.pop(mint, None)
                self.open_pos.pop(mint, None)
                continue
            curve = state.curves.get(mint)
            if kind == "CreateEvent":
                px = spot(curve) if curve else 0.0
                self.book[mint] = {
                    "creator": ev.get("user"), "born": slot,
                    "first_px": px, "peak_px": px, "tape": deque(),
                }
                continue
            if kind != "TradeEvent" or curve is None:
                continue
            px = spot(curve)
            rec = self.book.get(mint)
            if rec is None:
                rec = {"creator": None, "born": None, "first_px": px,
                       "peak_px": px, "tape": deque()}
                self.book[mint] = rec
            rec["tape"].append((
                slot, ev["is_buy"],
                int(ev["quote_amount"]) / LAM,
                ev.get("user"), px, reserve(curve)))
            while rec["tape"][0][0] < slot - TAPE:
                rec["tape"].popleft()
            if px > rec["peak_px"]:
                rec["peak_px"] = px
            touched.append(mint)
            if ev["is_buy"] and ev.get("user"):
                self.wallet_book.setdefault(ev["user"], {})[mint] = slot
        return touched

    def flow(self, mint, slot):
        rec = self.book.get(mint)
        if rec is None or not rec["tape"]:
            return None
        since = slot - WINDOW
        net = bought = creator_net = 0.0
        buys = 0
        per_wallet = {}
        hi, lo = 0.0, float("inf")
        worst_sell = worst_buy = 0.0
        for at, is_buy, sol, wallet, px, res in rec["tape"]:
            if at < since:
                continue
            hi = max(hi, px)
            lo = min(lo, px)
            net += sol if is_buy else -sol
            if wallet == rec["creator"]:
                creator_net += sol if is_buy else -sol
            if is_buy:
                buys += 1
                bought += sol
                per_wallet[wallet] = per_wallet.get(wallet, 0.0) + sol
                if res > 0:
                    worst_buy = max(worst_buy, sol / res)
            elif res > 0:
                worst_sell = max(worst_sell, sol / res)
        if not buys:
            return None
        top = max(per_wallet.values()) / bought if bought else 1.0
        return {"net": net, "buys": buys, "buyers": len(per_wallet),
                "bought": bought, "hi": hi, "lo": lo,
                "worst_sell": worst_sell, "worst_buy": worst_buy,
                "top_share": top, "creator_net": creator_net,
                "per_wallet": per_wallet}

    # valuation -----------------------------------------------------
    def equity(self, state):
        total = state.cash
        for mint, held in state.positions.items():
            curve = state.curves.get(mint)
            if curve is not None:
                total += sell_value(held, curve) * FEE_KEEP
        return total / LAM

    def spendable(self, state, equity):
        floor = 0.48 if equity > 15.5 else 0.11
        return state.free_cash_lamports() / LAM - floor * equity

    @staticmethod
    def buy(mint, lamports):
        return {"side": "buy", "mint": mint,
                "quote_lamports": int(lamports),
                "max_slippage_bps": 2500}

    @staticmethod
    def sell(mint, tokens):
        return {"side": "sell", "mint": mint,
                "token_amount": int(tokens),
                "max_slippage_bps": 10000}

    # open positions --------------------------------------------------
    def manage(self, state, slot, touched, equity, pending):
        orders = []
        for mint, held in list(state.positions.items()):
            curve = state.curves.get(mint)
            if mint in pending["sell"] or curve is None or curve.complete:
                continue
            if mint in self.probe_sent:
                orders.append(self.sell(mint, held.token_amount))
                self.trips += 1
                del self.probe_sent[mint]
                continue
            pos = self.open_pos.get(mint)
            if pos is None:
                pos = {"opened": slot, "last_add": slot,
                       "last_px": spot(curve), "adds": 0,
                       "goal": GOAL_X * equity,
                       "spent": held.cost_lamports / LAM,
                       "best": 1.0, "banked": False, "trimmed": False}
                self.open_pos[mint] = pos
            if held.cost_lamports <= 0:
                continue
            mult = sell_value(held, curve) * FEE_KEEP / held.cost_lamports
            pos["best"] = max(pos["best"], mult)
            px, res = spot(curve), reserve(curve)
            flow = self.flow(mint, slot) if mint in touched else None
            age_held = slot - pos["opened"]
            shock = bool(flow) and (
                (flow["worst_sell"] > 0.10 and mult < 1.15)
                or (flow["net"] < -0.35 * res and mult < 1.1)
                or (flow["worst_buy"] > 0.16 and mult > 1.0))
            leave = (
                mult <= 1 - STOP or res >= GONE_RES or shock
                or age_held > HOLD_CAP
                or (pos["best"] >= 1 + TRAIL_ARM
                    and mult <= pos["best"] * (1 - TRAIL_GIVE))
                or (age_held > STALE and mult < 1 + STALE_GAIN
                    and pos["adds"] >= 1)
                or (pos["banked"] and mult <= pos["best"] * STUB_KEEP))
            if leave:
                orders.append(self.sell(mint, held.token_amount))
                self.cool[mint] = slot + COOLDOWN
                del self.open_pos[mint]
                self.trips += 1
                continue
            if res >= DOOR_RES and not pos["trimmed"]:
                part = int(held.token_amount * DOOR_SHARE)
                if part > 0:
                    orders.append(self.sell(mint, part))
                    pos["trimmed"] = True
                    continue
            if not pos["banked"] and mult >= 1 + BANK_AT:
                orders.append(self.sell(mint, held.token_amount))
                pos["banked"] = True
                continue
            confirmed = bool(flow) and flow["net"] > 0 and (
                (px >= pos["last_px"] * (1 + STEP)
                 and flow["buyers"] >= 5)
                or (pos["adds"] < FAST_ADDS and px >= pos["last_px"])
                or (mult > 1.05 and px >= pos["last_px"] * 0.92
                    and flow["buyers"] >= 5))
            if not (confirmed and pos["adds"] < MAX_ADDS
                    and mint not in pending["buy"]
                    and slot - pos["last_add"] >= 1
                    and pos["spent"] < pos["goal"] * 0.98
                    and res < DOOR_RES - 2
                    and flow["worst_sell"] <= SHOCK):
                continue
            cap = state.max_buy_lamports(mint) / LAM
            ladder = FIRST_SHARE * pos["goal"] * 1.8 ** pos["adds"]
            size = min(max(ladder, cap), cap * 0.98,
                       max(0.0, self.spendable(state, equity)))
            if size * LAM >= 15_000_000:
                orders.append(self.buy(mint, size * LAM))
                pos["adds"] += 1
                pos["last_add"] = slot
                pos["last_px"] = px
                pos["spent"] += size
        return orders

    # fresh entries ---------------------------------------------------
    def spray_share(self, mint, slot, per_wallet, bought):
        tainted = 0.0
        for wallet, volume in per_wallet.items():
            others = [m for m, when
                      in self.wallet_book.get(wallet, {}).items()
                      if m != mint and slot - when <= SPRAY_SPAN]
            if len(others) >= SPRAY_MINTS:
                tainted += volume
        return tainted / bought if bought else 0.0

    def candidates(self, state, slot, touched, pending):
        ranked = []
        for mint in dict.fromkeys(touched):
            if (mint in state.positions or mint in pending["buy"]
                    or mint in self.probe_sent
                    or self.cool.get(mint, 0) > slot):
                continue
            curve = state.curves.get(mint)
            rec = self.book.get(mint)
            if (curve is None or curve.complete or rec is None
                    or rec["born"] is None):
                continue
            res, age = reserve(curve), slot - rec["born"]
            if not RES_LO <= res <= RES_HI:
                continue
            if not AGE_LO <= age <= AGE_HI:
                continue
            px = spot(curve)
            if rec["first_px"] and px / rec["first_px"] > RUNUP_CAP:
                continue
            dip = 1 - px / rec["peak_px"] if rec["peak_px"] else 0.0
            if not DIP_LO <= dip <= DIP_HI:
                continue
            flow = self.flow(mint, slot)
            if flow is None:
                continue
            if (flow["buyers"] < MIN_BUYERS or flow["buys"] < MIN_BUYS
                    or flow["net"] < MIN_NET
                    or flow["top_share"] > TOP_SHARE_CAP
                    or flow["worst_sell"] > SHOCK
                    or flow["creator_net"] < -CREATOR_OUT):
                continue
            if self.spray_share(mint, slot, flow["per_wallet"],
                                flow["bought"]) > SPRAY_SHARE:
                continue
            if flow["lo"] > 0 and px / flow["lo"] - 1 < BOUNCE:
                continue
            if px < flow["hi"] * NEAR_HIGH:
                continue
            score = flow["net"] * flow["buyers"] ** 0.5 * (1 - dip)
            ranked.append((-score, mint, px))
        return sorted(ranked)

    def open_fresh(self, state, slot, touched, pending, equity,
                   scale, orders):
        free = MAX_POS - state.committed_position_count()
        if free <= 0 or len(orders) >= MAX_ORD - 2:
            return free
        for _score, mint, px in self.candidates(
                state, slot, touched, pending)[:free]:
            goal = min(GOAL_CAP, GOAL_X * equity) * scale
            cap = state.max_buy_lamports(mint) / LAM
            room = max(0.0, self.spendable(state, equity))
            first = min(FIRST_SHARE * goal, cap * 0.98, room)
            if goal >= cap:
                first = max(first, min(cap * 0.98, room))
            if first * LAM < 20_000_000:
                continue
            orders.append(self.buy(mint, first * LAM))
            self.open_pos[mint] = {
                "opened": slot, "last_add": slot, "last_px": px,
                "adds": 0, "goal": goal, "spent": first,
                "best": 1.0, "banked": False, "trimmed": False}
            free -= 1
            if len(orders) > MAX_ORD - 3:
                break
        return max(free, 0)

    def probe(self, state, slot, touched, pending, free, orders):
        stale = [m for m, sent in self.probe_sent.items()
                 if m not in state.positions
                 and m not in pending["buy"] and slot - sent > 30]
        for mint in stale:
            self.probe_seen.discard(mint)
            del self.probe_sent[mint]
        pace = (slot - self.first_slot) / 20_000
        behind = self.trips + len(state.positions) < pace
        if not behind or free <= 0 or self.probe_sent \
                or len(orders) >= MAX_ORD - 1:
            return
        for mint in dict.fromkeys(touched):
            if (mint in state.positions or mint in pending["buy"]
                    or mint in self.probe_seen):
                continue
            curve = state.curves.get(mint)
            rec = self.book.get(mint)
            if (curve is None or curve.complete or rec is None
                    or rec["born"] is None):
                continue
            if not 25.0 <= reserve(curve) <= 80.0:
                continue
            if not 100 <= slot - rec["born"] <= 3000:
                continue
            if state.max_buy_lamports(mint) <= PROBE_LAM - 1:
                continue
            if state.free_cash_lamports() <= PROBE_LAM + 200_000:
                break
            orders.append(self.buy(mint, PROBE_LAM))
            self.probe_seen.add(mint)
            self.probe_sent[mint] = slot
            break

    # entry point -----------------------------------------------------
    def decide(self, state, batch):
        slot = batch["slot"]
        touched = self.ingest(state, batch)
        if self.first_slot is None:
            self.first_slot = slot
        equity = self.equity(state)
        self.peak_equity = max(self.peak_equity, equity)
        dd = 1 - equity / self.peak_equity if self.peak_equity else 0.0
        scale = BREAKER_SCALE if dd > BREAKER_DD else 1.0
        pending = {
            side: {p.order["mint"] for p in state.pending.values()
                   if p.order["side"] == side}
            for side in ("buy", "sell")
        }
        orders = self.manage(state, slot, set(touched), equity, pending)
        free = self.open_fresh(state, slot, touched, pending,
                               equity, scale, orders)
        self.probe(state, slot, touched, pending, free, orders)
        return orders[:MAX_ORD]


_bot = LedgerBot()
if __name__ == "__main__":
    makefun_bot.run(_bot.decide)
