"""Цикл исправления вместо наказания (05.12, Станислав 22:41–22:47 NY: «не наказывать бота, а разобрать корень и
исправить; если сомневаешься — посмотри, как сыграли лучшие; исправления проверять, без бюрократии»).

Как у фондов: убыток пода разбирают (post-mortem), последствие получает виновный слой, а не трейдер «по умолчанию»;
пока причина не ясна — риск по ЭТОЙ идее меньше (неуверенность), остальная книга торгует как обычно; исправили —
риск возвращается сразу. Наша скорость: разбор каждой сделки готов за минуты (inquest), правка проверяется двойником
и историей за часы, возврат размера — в ту же минуту, когда правка на сервере.

Шаги цикла (1–2 — inquest.series_culprit и brain._series_skip, голова модели; 3, 5, 6 — здесь):
  3. Ситуация, а не бот: ×0,5 только для входов, похожих на проигравшие (та же монета и сторона, или та же сторона,
     если серия почти вся в ней). Остальные входы бота — полным размером.
  5. Спорный случай (разборов ≥3, но большинства нет): довод — позиции лучших кошельков Hyperliquid по монете
     (altdata.json → wallets.by_coin.bias). Лучшие на нашей стороне — не режем; против — ×0,5. Это довод, не судья:
     судья — тень полного размера (правило 8).
  6. Правка влита: строка в config/errors.csv, где назван бот или его семья, с fixed_utc позже начала серии →
     серия обнуляется, размер полный сразу; журнал fixes.csv «ошибка → правка → результат» (итог — в вечернем разборе).
Выключатель: REMEDY=off — как в 496 без этих шагов.
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone
from pathlib import Path

FIXES = "fixes.csv"
FIX_HEADER = ["time_utc", "bot", "fixed_utc", "pr", "error"]
SIDE_MAJORITY = 0.8       # серия «почти вся» в одной стороне → режем эту сторону целиком
WALLET_BIAS = 0.3         # |bias| лучших кошельков, с которого это довод
_ERR_CACHE: dict = {}


def on() -> bool:
    return os.getenv("REMEDY", "on").lower() not in ("off", "0", "no")


def _side(q: float) -> str:
    return "лонг" if q > 0 else "шорт"


def _losses(e, bot: str, n: int) -> list[dict]:
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    if not sd:
        return []
    from . import inquest
    try:
        rows = inquest.cached_rows(Path(sd) / "tradedb")
    except Exception:  # noqa: BLE001
        return []
    return [r for r in rows if r.get("bot") == bot and inquest._f(r.get("pnl")) < 0][-max(1, n):]


def situation_hit(losses: list[dict], coin: str, q: float) -> bool:
    """Шаг 3: вход похож на проигравшие — та же монета и сторона, или серия почти вся в этой стороне."""
    if not losses:
        return True                       # не знаем, на чём проиграли, — режем как раньше (пессимист)
    side = _side(q)
    if any(r.get("coin") == coin and r.get("side") == side for r in losses):
        return True
    same = sum(1 for r in losses if r.get("side") == side)
    return same / len(losses) >= SIDE_MAJORITY


def wallets_vote(state_dir, coin: str, q: float) -> int:
    """Шаг 5: +1 — лучшие кошельки на нашей стороне, −1 — против, 0 — нет данных или нет перевеса."""
    try:
        d = json.loads((Path(state_dir) / "altdata.json").read_text())
        b = float(((d.get("wallets") or {}).get("by_coin") or {}).get(coin, {}).get("bias"))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0
    if abs(b) < WALLET_BIAS:
        return 0
    return 1 if (b > 0) == (q > 0) else -1


def _errors() -> list[dict]:
    p = Path(__file__).resolve().parents[2] / "config" / "errors.csv"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return []
    c = _ERR_CACHE.get("e")
    if not c or c[0] != mt:
        try:
            with p.open(newline="") as fh:
                c = (mt, list(csv.DictReader(fh)))
        except OSError:
            c = (mt, [])
        _ERR_CACHE["e"] = c
    return c[1]


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat((s or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def fix_for(bot: str, since: float, rows: list[dict] | None = None) -> dict | None:
    """Шаг 6: правка, влитая после начала серии, где бот назван по имени (целым словом). Семью не берём: «сетка» есть
    в десятках строк реестра — серия обнулялась бы чужой правкой (пессимист)."""
    import re
    if since <= 0:
        return None
    name = re.escape(bot.split("·")[0])
    pat = re.compile(rf"(?<![\w]){name}(?![\w])")
    for r in reversed(rows if rows is not None else _errors()):
        t = _ts(r.get("fixed_utc", ""))
        if t <= since:
            continue
        if pat.search(r.get("text", "") or ""):
            return r
    return None


def fix_reset(e, bot: str, since: float) -> bool:
    """Правка корня на сервере — серия обнуляется и размер полный сразу; строка в fixes.csv. True — сброшено."""
    if not on():
        return False
    r = fix_for(bot, since)
    if not r:
        return False
    seen = e.__dict__.setdefault("remedy_seen", {})
    key = f"{bot}|{r.get('fixed_utc', '')}"
    if key in seen:
        return True
    seen[key] = int(getattr(e, "now", 0) or 0)
    lr = getattr(e, "loss_run", None)
    if isinstance(lr, dict):
        lr[bot] = 0
    cd = getattr(e, "cooldown", None)
    if isinstance(cd, dict):
        cd.pop(bot, None)
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    if sd and getattr(e, "persist", False):
        p = Path(sd) / FIXES
        try:
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(FIX_HEADER)
                w.writerow([datetime.fromtimestamp(int(e.now or 0), timezone.utc).isoformat(timespec="seconds"),
                            bot, r.get("fixed_utc", ""), r.get("pr", ""), (r.get("text", "") or "")[:300]])
        except OSError:
            pass
    print(f"правка корня для {bot} на сервере ({r.get('pr', '')}) — серия обнулена, размер полный", flush=True)
    return True


def text(state_dir) -> str:
    """Вечерний разбор: «ошибка → правка → результат» по сделкам бота после правки (journal.csv)."""
    try:
        with (Path(state_dir) / FIXES).open(newline="") as fh:
            fixes = list(csv.DictReader(fh))
    except OSError:
        return ""
    if not fixes:
        return ""
    try:
        with (Path(state_dir) / "journal.csv").open(newline="") as fh:
            jr = list(csv.DictReader(fh))
    except OSError:
        jr = []
    out = []
    for f in fixes[-10:]:
        t0 = f.get("time_utc", "")
        pn = [float(r.get("realized_pnl") or 0) for r in jr if r.get("bot") == f["bot"] and r.get("time_utc", "") >= t0
              and (r.get("realized_pnl") or "") not in ("", "0", "0.0")]
        res = f"{len(pn)} закрытий, {sum(pn):+,.0f}$" if pn else "сделок после правки пока нет"
        out.append(f"{f['bot']}: правка {f.get('pr') or '—'} → {res}")
    return "🔧 Ошибка → правка → результат: " + "; ".join(out)
