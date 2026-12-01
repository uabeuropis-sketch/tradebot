"""План, ведение, разбор и тени сделки — для любого рынка.

1. При открытии — план (паспорт сделки): решение мозга с номером, вход, стоп, цель, «единица хода» (ATR дня или
   риск до стопа), когда сработает безубыток, что против входа. Хранится в <state>/plans.json.
2. Каждую минуту — ведение: лучшая и худшая цена внутри сделки (для честных MFE/MAE) и ТЕНЬ БЕЗУБЫТКА: если сделка
   ушла в плюс на BE_UNITS единиц и вернулась к цене входа, тень «закрыла бы» в ноль. Правило бота тень не меняет:
   она копит доказательства, помог бы безубыток или срезал бы прибыль (<state>/shadows.csv).
3. При закрытии — запись в базу сделок в той же схеме, что у крипты (tradedb: index.csv + JSON), разбор
   crypto.postmortem.instant (процесс отдельно от итога, метки, урок) и цена ошибки в % счёта бота и всего счёта.
   Одна схема на все рынки — значит, ревизия, Центр обучения, начальники и разбор причин видят акции так же,
   как крипту, без отдельного кода.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

from ..crypto import postmortem
from ..crypto.tradedb import INDEX_HEADER
from .gate import Decision

BE_UNITS = 1.0          # сделка ушла в плюс на 1 единицу хода → мозг переносит стоп в безубыток
TRAIL_START = 2.0       # на 2 единицах → скользящий стоп за прибылью
TRAIL_GAP = 1.5         # на расстоянии 1.5 единицы от лучшей цены
EMERGENCY_UNITS = 2.0   # золотое правило: позиции без стопа нет — мозг ставит аварийный стоп в 2 единицах
SHADOW_HEAD = ["close_utc", "id", "bot", "symbol", "side", "shadow", "armed_utc", "shadow_exit", "actual_pnl",
               "shadow_pnl", "better_usd"]


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def cost_level(pct: float) -> str:
    """Цена ошибки (цели Станислава: сделка ≤ 1% счёта, бот за сутки ≤ 2%, разворот ≤ 5%)."""
    x = -pct
    if x <= 0:
        return "в плюс"
    if x <= 0.01:
        return "капля в море (≤1%)"
    if x <= 0.02:
        return "❗ дороже 1% счёта"
    if x <= 0.05:
        return "❗❗ дороже 2% счёта"
    return "🛑 дороже 5% счёта"


class TradeReview:
    def __init__(self, state_dir: Path | None, book: str, bench: str, prefix: str):
        self.dir = Path(state_dir) if state_dir else None
        self.book, self.bench, self.prefix = book, bench, prefix
        self.plans: dict[str, dict] = {}
        self.seq = 0
        if self.dir and (self.dir / "plans.json").exists():
            try:
                d = json.loads((self.dir / "plans.json").read_text())
                self.plans, self.seq = d.get("plans", {}), int(d.get("seq", 0))
            except (OSError, ValueError):
                pass

    @staticmethod
    def key(bot: str, sym: str) -> str:
        return f"{bot}|{sym}"

    def _persist(self) -> None:
        if not self.dir:
            return
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / "plans.tmp"
            tmp.write_text(json.dumps({"seq": self.seq, "plans": self.plans}, ensure_ascii=False, indent=1))
            tmp.replace(self.dir / "plans.json")
        except OSError as e:
            print(f"plans write failed: {e}", flush=True)

    # ---------- 1. план ----------
    def open(self, bot: str, sym: str, side: int, price: float, stop: float, now: float, decision: Decision | None,
             unit_pct: float, target: float | None = None, ctx: dict | None = None, plan_extra: str = "",
             managed: bool = True) -> str:
        unit = max(unit_pct, 1e-4) * price
        be = price + side * BE_UNITS * unit
        golden = ""
        if not stop or (price - stop) * side <= 0:          # стопа нет или он не с той стороны
            stop = price - side * EMERGENCY_UNITS * unit
            golden = f"⚠️ у бота не было стопа — мозг поставил аварийный ${stop:,.2f} (золотое правило)"
        p = {"bot": bot, "symbol": sym, "side": side, "entry": price, "stop": stop, "target": target,
             "unit_pct": unit_pct, "unit": unit, "be_at": be, "bstop": stop, "bstop_why": "стоп плана",
             "managed": managed, "best": price, "worst": price, "armed": "", "be_hit": "",
             "opened": _iso(now), "decision": decision.id if decision else "", "ctx": ctx or {},
             "reasons": decision.reasons if decision else [], "critic": decision.critic if decision else []}
        self.plans[self.key(bot, sym)] = p
        self._persist()
        how = (f"мозг ведёт: с ${be:,.2f} стоп в безубыток, с {TRAIL_START:g} ед. хода — скользящий за прибылью"
               if managed else f"контрольный бот: мозг не ведёт, тень безубытка с ${be:,.2f}")
        lines = [f"📋 План: стоп ${stop:,.2f}" + (f", цель ${target:,.2f}" if target else "") + f"; {how}"
                 + (f"; {plan_extra}" if plan_extra else "")] + ([golden] if golden else [])
        return "\n".join(lines)

    # ---------- 2. ведение ----------
    def track(self, prices: dict, now: float) -> list[dict]:
        """Ведение каждую минуту. Возвращает команды мозга «закрыть» (бот обязан исполнить): цена дошла до стопа мозга.
        Стоп мозга только подтягивается (безубыток → скользящий за прибылью), никогда не отодвигается."""
        changed, orders = False, []
        for p in self.plans.values():
            c = prices.get(p["symbol"])
            if not c:
                continue
            s = p["side"]
            if (c - p["best"]) * s > 0:
                p["best"], changed = c, True
            if (c - p["worst"]) * s < 0:
                p["worst"], changed = c, True
            if not p["armed"] and (c - p["be_at"]) * s >= 0:
                p["armed"], changed = _iso(now), True
            if p["armed"] and not p["be_hit"] and (c - p["entry"]) * s <= 0:
                p["be_hit"], changed = _iso(now), True
            if not p.get("managed", False):
                continue
            unit = p.get("unit") or p["entry"] * (p.get("unit_pct") or 0.01)
            gain = (p["best"] - p["entry"]) * s / unit
            new, why = p.get("bstop", p["stop"]), p.get("bstop_why", "стоп плана")
            if gain >= BE_UNITS:
                be = p["entry"] + s * 0.1 * unit                # безубыток с запасом на издержки
                if (be - new) * s > 0:
                    new, why = be, "безубыток"
            if gain >= TRAIL_START:
                tr = p["best"] - s * TRAIL_GAP * unit
                if (tr - new) * s > 0:
                    new, why = tr, "скользящий за прибылью"
            if new != p.get("bstop"):
                p["bstop"], p["bstop_why"], changed = new, why, True
            if (c - p["bstop"]) * s <= 0 and not p.get("ordered"):
                p["ordered"], changed = _iso(now), True
                orders.append({"bot": p["bot"], "symbol": p["symbol"],
                               "why": f"мозг: {p['bstop_why']} ${p['bstop']:,.2f}"})
        if changed:
            self._persist()
        return orders

    # ---------- 3. разбор ----------
    def close(self, bot: str, sym: str, fills: list, pnl: float, exit_px: float, now: float, sleeve_eq: float,
              account_eq: float, extra_ctx: dict | None = None) -> str:
        p = self.plans.pop(self.key(bot, sym), None) or {}
        self._persist()
        ins = [f for f in fills if f.get("action") in ("открыта", "добор")]
        usd_in = sum(float(f.get("usd") or 0) for f in ins)
        qty_in = sum(float(f.get("usd") or 0) / float(f.get("price") or 1) for f in ins) or 1.0
        avg = usd_in / qty_in if usd_in else float(p.get("entry") or exit_px)
        side = p.get("side") or (1 if pnl == 0 or (exit_px - avg) * pnl >= 0 else -1)
        best, worst = float(p.get("best") or avg), float(p.get("worst") or avg)
        best, worst = (max(best, exit_px), min(worst, exit_px)) if side > 0 else (min(best, exit_px), max(worst, exit_px))
        pct = (exit_px / avg - 1) * side if avg else 0.0
        mfe, mae = (best / avg - 1) * side, (worst / avg - 1) * side
        ctx = dict(p.get("ctx") or {}, **(extra_ctx or {}))
        self.seq += 1
        tid = f"{self.prefix}-{self.seq}"
        t_in = p.get("opened") or (ins[0]["time_utc"] if ins else _iso(now))
        try:
            hold = (now - datetime.fromisoformat(t_in).timestamp()) / 3600
        except ValueError:
            hold = 0.0
        rec = {"id": tid, "book": self.book, "bot": bot, "base": bot, "coin": sym, "side": "лонг" if side > 0 else "шорт",
               "open_utc": t_in, "close_utc": _iso(now), "hold_h": round(hold, 2), "entries": len(ins),
               "usd_max": round(usd_in, 2), "pnl": round(pnl, 2), "fees": 0.0, "pnl_pct": round(pct, 5),
               "fills": fills, "decision_id": p.get("decision", ""), "brain_in": " | ".join(p.get("reasons", [])),
               "inside": {"mfe_pct": round(mfe, 5), "mae_pct": round(mae, 5), "giveback_pct": round(mfe - pct, 5)},
               "context": {"atr_pct": p.get("unit_pct") or ctx.get("atr_pct"), "regime": ctx.get("trend", 0),
                           "coin_24h": ctx.get("sym_day"), "btc_24h": ctx.get("bench_day"), "bench": self.bench},
               "plan": {k: p.get(k) for k in ("entry", "stop", "target", "be_at", "armed", "be_hit", "critic")},
               "reason_in": ins[0].get("reason", "") if ins else "", "reason_out": fills[-1].get("reason", "") if fills else ""}
        les = postmortem.instant(rec)
        les["market"] = les["market"].replace("монета", "бумага").replace("BTC", self.bench).replace("% в час", "% (единица хода)")
        acc_pct = pnl / account_eq if account_eq else 0.0
        bot_pct = pnl / sleeve_eq if sleeve_eq else 0.0
        rec["lesson"], rec["cost"] = les, {"bot_pct": round(bot_pct, 5), "account_pct": round(acc_pct, 5),
                                            "level": cost_level(bot_pct)}
        shadow = ""
        if p.get("be_hit"):
            better = 0.0 - pnl
            shadow = (f"\n   👥 тень безубытка: сделка была в плюсе на {BE_UNITS:g} ед. хода и вернулась к входу — "
                      f"закрыла бы в ноль, это {better:+,.2f}$ к факту")
            self._shadow(rec, p, pnl, 0.0, better)
        elif p.get("armed"):
            shadow = "\n   👥 тень безубытка: стоп в безубыток не понадобился бы"
            self._shadow(rec, p, pnl, pnl, 0.0)
        self._save(rec, les)
        return (f"\n🔎 Разбор {tid} (решение {rec['decision_id'] or '—'}): процесс — {les['process']}, итог — {les['outcome']}"
                f"; {les['entry']}; {les['exit']}"
                f"\n   💸 цена: {bot_pct:+.2%} счёта бота, {acc_pct:+.2%} всего счёта — {rec['cost']['level']}"
                f"\n   🎓 урок: {les['lesson']}" + shadow)

    def _shadow(self, rec, p, actual, shadow_pnl, better) -> None:
        if not self.dir:
            return
        f = self.dir / "shadows.csv"
        new = not f.exists()
        with f.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(SHADOW_HEAD)
            w.writerow([rec["close_utc"], rec["id"], rec["bot"], rec["coin"], rec["side"], "безубыток", p.get("armed"),
                        p.get("entry") if p.get("be_hit") else "", f"{actual:.2f}", f"{shadow_pnl:.2f}", f"{better:.2f}"])

    def _save(self, rec: dict, les: dict) -> None:
        if not self.dir:
            return
        try:
            tdir = self.dir / "tradedb"
            month = rec["close_utc"][:7]
            (tdir / month).mkdir(parents=True, exist_ok=True)
            (tdir / month / f"{rec['id']}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1))
            idx = tdir / "index.csv"
            new = not idx.exists()
            ctx, ins = rec["context"], rec["inside"]
            row = {"id": rec["id"], "close_utc": rec["close_utc"], "bot": rec["bot"], "base": rec["base"],
                   "coin": rec["coin"], "side": rec["side"], "entries": rec["entries"], "hold_h": rec["hold_h"],
                   "usd_max": rec["usd_max"], "pnl": rec["pnl"], "fees": 0, "pnl_pct": rec["pnl_pct"],
                   "mfe_pct": ins["mfe_pct"], "mae_pct": ins["mae_pct"], "giveback_pct": ins["giveback_pct"],
                   "coin_24h": ctx.get("coin_24h"), "btc_24h": ctx.get("btc_24h"), "atr_pct": ctx.get("atr_pct"),
                   "regime": ctx.get("regime"), "reason_in": rec["reason_in"], "reason_out": rec["reason_out"],
                   "brain_in": rec["brain_in"]}
            with idx.open("a", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=INDEX_HEADER, restval="", extrasaction="ignore")
                if new:
                    w.writeheader()
                w.writerow(row)
            postmortem.save(tdir, rec, les)
        except OSError as e:
            print(f"stock tradedb write failed: {e}", flush=True)

    def text_open(self) -> str:
        if not self.plans:
            return "открытых планов нет"
        out = []
        for p in self.plans.values():
            s = p["side"]
            mfe = (p["best"] / p["entry"] - 1) * s
            out.append(f"{p['symbol']} ({p['bot']}, {p['decision'] or '—'}): лучший ход {mfe:+.1%}, "
                       f"стоп мозга ${p.get('bstop') or p['stop']:,.2f} ({p.get('bstop_why', 'стоп плана')})"
                       + (", тень безубытка взведена" if p["armed"] else "") + (" и сработала бы" if p["be_hit"] else ""))
        return "\n".join(out)
