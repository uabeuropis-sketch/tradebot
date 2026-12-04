"""Быстрый канал Центр → мозг: директивы (Станислав 01.12: «твои мысли, идеи и опыт должны отрабатываться на модели
быстрее»). Раньше вывод Центра из ежечасного обхода доходил до мозга только через PR → тесты → установку (10–30 мин и
больше) или одной из пяти операционных команд. Теперь Центр кладёт директиву строкой в outbox/…-act.md ветки journal;
сервер забирает её за ≤5 мин (JOURNAL_EVERY_MIN) и мозг читает действующие директивы ПЕРЕД КАЖДЫМ решением.

Строка: !directive <книга> <бот|*> <монета|*> <вид> <часы> <причина>
  книга — основной / арена; бот и монета — имя или * (все);
  вид   — no_long (не входить в лонг), no_short (не входить в шорт), half (размер вдвое), no_add (не доливать в позицию),
          trail=<1.0…2.5> (скользящий стоп ведущего, диапазонов), note (учесть в рассуждении, без действия);
  часы  — срок, не больше 72; причина — обязательна, её мозг пишет в каждом решении, где директива сработала.
Отмена: !undirective <книга> Ц-N. Директивы только снижают риск (как и пять операционных команд), правила ботов не
меняют; на живых деньгах не исполняются. Мозг подтверждает приём в группе («принял Ц-N…») и считает применения;
список — в /status и /deputy.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

KINDS = {"no_long": "не входить в лонг", "no_short": "не входить в шорт", "half": "размер вдвое",
         "no_add": "не доливать в позицию", "trail": "скользящий стоп", "note": "учесть",
         "lock": "замок прибыли: отдача от пика"}
MAX_H = 72
SAVE_EVERY_S = 30          # 03.12: счётчики применений — в файл не чаще раза в 30 с
ENTRY_KINDS = ("no_long", "no_short", "half")   # правила входа бота: «вдвое» заменяет запреты, тот же вид — освежает
DIR_RE = re.compile(r"^!directive\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+([\d.]+)\s+(.+)$", re.I)
UNDIR_RE = re.compile(r"^!undirective\s+(\S+)\s+(Ц-\d+)\s*$", re.I)


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t or 0, timezone.utc).strftime("%d.%m %H:%M UTC")


def parse(text: str) -> tuple[list[tuple], list[tuple]]:
    adds, dels = [], []
    for ln in (text or "").splitlines():
        m = DIR_RE.match(ln.strip())
        if m:
            adds.append(m.groups())
            continue
        m = UNDIR_RE.match(ln.strip())
        if m:
            dels.append(m.groups())
    return adds, dels


class Book:
    def __init__(self, state_dir: Path | None):
        self.path = Path(state_dir) / "directives.json" if state_dir else None
        self.items: list[dict] = []
        self.n = 0
        if self.path:
            try:
                d = json.loads(self.path.read_text())
                self.items, self.n = d.get("items", []), d.get("n", 0)
            except (OSError, ValueError):
                pass

    def save(self) -> None:
        if not self.path:
            return
        import time as _t
        self._saved_at = _t.time()
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"items": self.items[-200:], "n": self.n}, ensure_ascii=False))
            tmp.replace(self.path)
        except OSError as e:
            print(f"directives.json write failed: {e}", flush=True)

    def add(self, book: str, bot: str, coin: str, kind: str, hours: str, why: str, now: float,
            regime: int | None = None) -> str:
        k, _, val = kind.lower().partition("=")
        if k not in KINDS:
            return f"❌ директива: вид «{kind}» не из списка ({', '.join(KINDS)})"
        if k == "trail":
            try:
                v = float(val)
            except ValueError:
                return "❌ директива trail: нужна ширина, например trail=1.0"
            if not 1.0 <= v <= 2.5:
                return "❌ директива trail: ширина от 1.0 до 2.5 диапазона"
        if k == "lock":
            try:
                v = float(val)
            except ValueError:
                return "❌ директива lock: нужен порог отдачи, например lock=0.25"
            if not 0.15 <= v <= 0.6:
                return "❌ директива lock: порог отдачи от 0.15 до 0.6 пиковой прибыли"
        try:
            h = min(MAX_H, max(0.25, float(hours)))
        except ValueError:
            return f"❌ директива: срок «{hours}» не число часов"
        if len(why.strip()) < 10:
            return "❌ директива без причины не принимается: мозг должен знать, зачем"
        gone = []                          # 02.12: новое слово по входам бота заменяет старое (Ц-12 не сняла Ц-2 — 229 отказов)
        if k in ENTRY_KINDS:
            for o in self.items:
                if (not o["off"] and o["until"] > now and o["kind"] in ENTRY_KINDS and o["book"] == book
                        and (k == "half" or o["kind"] == k)   # «вдвое» = снова в работе; запрет лонга и шорта — пара
                        and o["bot"] == bot and o["coin"] == (coin.upper() if coin != "*" else "*")):
                    o["off"] = True
                    gone.append(o["id"])
        self.n += 1
        d = {"id": f"Ц-{self.n}", "book": book, "bot": bot, "coin": coin.upper() if coin != "*" else "*", "kind": k,
             "val": val, "t": now, "until": now + h * 3600, "why": why.strip()[:200], "used": 0, "off": False,
             "reg": regime}
        self.items.append(d)
        self.save()
        return (f"🧭 Мозг принял директиву {d['id']} ({book}, {bot if bot != '*' else 'все боты'}, "
                f"{d['coin'] if d['coin'] != '*' else 'все монеты'}): {self.label(d)} до {_iso(d['until'])}. "
                f"Причина: {d['why']}. Читаю её перед каждым решением."
                + (f" Заменяет {', '.join(gone)}." if gone else ""))

    def cancel(self, did: str) -> str:
        for d in self.items:
            if d["id"] == did and not d["off"]:
                d["off"] = True
                self.save()
                return f"🧭 Директива {did} снята (применялась {d['used']} раз)."
        return f"ℹ️ Директивы {did} нет среди действующих."

    @staticmethod
    def label(d: dict) -> str:
        return KINDS[d["kind"]] + (f" {d['val']} диап." if d["kind"] == "trail" else
                                   f" {float(d['val']):.0%}" if d["kind"] == "lock" else "")

    def active(self, now: float, bot: str | None = None, coin: str | None = None) -> list[dict]:
        return [d for d in self.items if not d["off"] and d["until"] > now
                and (bot is None or d["bot"] in ("*", bot)) and (coin is None or d["coin"] in ("*", coin))]

    def expire_on_regime(self, regime: int | None) -> list[str]:
        """04.12 дебюрократизация: запрет стороны (no_long / no_short) живёт, пока держится режим рынка, в котором его
        дали. Режим сменился — запрет снимается сам, не дожидаясь срока и ответа Центра (Ц-2/Ц-55: 99 отказов за ночь).
        Режим на момент выдачи — поле reg; у старых директив без него — режим первой проверки."""
        if regime is None:
            return []
        gone = []
        for d in self.items:
            if d["off"] or d["kind"] not in ("no_long", "no_short"):
                continue
            if d.get("reg") is None:
                d["reg"] = regime
            elif d["reg"] != regime:
                d["off"] = True
                d["why_off"] = f"режим рынка сменился ({d['reg']:+d} → {regime:+d})"
                gone.append(d["id"])
        if gone:
            self.save()
        return gone

    def apply(self, now: float, bot: str, coin: str, q: float, adding: bool,
              advise_ai: bool = False, regime: int | None = None) -> tuple[float, list[str], str]:
        """Перед решением о входе: (новый размер, строки для рассуждения, причина отказа или '').
        advise_ai (03.12, MAIN_HARD_ONLY): директивы ИИ-мозга только пишутся советом, вход не меняют.
        regime (04.12): текущий режим отдела режима; запреты стороны из прошлого режима снимаются сами."""
        notes, refuse = [], ""
        for gid in self.expire_on_regime(regime):
            notes.append(f"{gid} снята: режим рынка сменился")
        for d in self.active(now, bot, coin):
            k = d["kind"]
            hit = ((k == "no_long" and q > 0) or (k == "no_short" and q < 0) or k == "half"
                   or (k == "no_add" and adding) or k == "note")
            if not hit:
                continue
            d["used"] += 1
            if advise_ai and str(d.get("why", "")).startswith("ИИ-мозг"):
                notes.append(f"{d['id']} «{self.label(d)}» — совет (не применён, MAIN_HARD_ONLY): {d['why']}")
                continue
            notes.append(f"{d['id']} «{self.label(d)}» — {d['why']}")
            if k in ("no_long", "no_short", "no_add") and not refuse:
                refuse = f"директива Центра {d['id']}: {self.label(d)} — {d['why']}"
            elif k == "half":
                q *= 0.5
        if notes:                          # 03.12 скорость: счётчик «применена N раз» — в файл не чаще раза в 30 с
            import time as _t               # (раньше файл переписывался на каждую заявку: сотни раз в минуту)
            if _t.time() - self.__dict__.get("_saved_at", 0.0) >= SAVE_EVERY_S:
                self.save()
        return (0.0 if refuse else q), notes, refuse

    def trail(self, now: float, bot: str, coin: str) -> float | None:
        for d in reversed(self.active(now, bot, coin)):
            if d["kind"] == "trail":
                return float(d["val"])
        return None

    def lock(self, now: float, bot: str, coin: str) -> float | None:
        for d in reversed(self.active(now, bot, coin)):
            if d["kind"] == "lock":
                return float(d["val"])
        return None

    def text(self, now: float, label: str = "") -> str:
        act = self.active(now)
        if not act:
            return f"🧭 Директивы Центра{label}: действующих нет."
        return f"🧭 Директивы Центра{label} ({len(act)}):\n" + "\n".join(
            f"   {d['id']} {d['bot']}/{d['coin']}: {self.label(d)} до {_iso(d['until'])}, применена {d['used']} раз — {d['why']}"
            for d in act)


def get(eng) -> Book:
    b = getattr(eng, "directives", None)
    if b is None:
        b = eng.directives = Book(eng.cfg.state_dir if getattr(eng, "persist", False) else None)
    return b


def regime_of(eng) -> int | None:
    """Режим отдела режима (+1 рост, −1 падение, 0 боковик); None — отдела нет (арена, старый движок)."""
    desk = getattr(eng, "desk", None)
    st = getattr(desk, "state", None)
    return int(st) if isinstance(st, (int, float)) else None


def apply_text(engines: dict, text: str, now: float) -> list[str]:
    """Строки !directive / !undirective из act-файла Центра → книги директив движков."""
    from .oversight import BOOKS
    adds, dels = parse(text)
    out = []
    for book, bot, coin, kind, hours, why in adds:
        bk = BOOKS.get(book.lower())
        eng = engines.get(bk) if bk else None
        if eng is None:
            out.append(f"❌ директива: нет такого счёта «{book}» (арена/основной)")
            continue
        if getattr(eng.cfg, "live", False):
            out.append("❌ директива: живые деньги — только по «да» Станислава")
            continue
        if bot != "*" and bot not in eng.account.sleeves:
            out.append(f"❌ директива: бота «{bot}» нет в счёте «{bk}»")
            continue
        with eng.lock:
            out.append(get(eng).add(bk, bot, coin, kind, hours, why, now, regime_of(eng)))
    for book, did in dels:
        eng = engines.get(BOOKS.get(book.lower(), ""))
        if eng is not None:
            with eng.lock:
                out.append(get(eng).cancel(did))
    return out
