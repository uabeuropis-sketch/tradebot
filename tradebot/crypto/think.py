"""Мозг думает через Claude (Станислав 01.12.2026 нажал «Да, до $4 в день»).

На сложных случаях основного счёта мозг спрашивает Claude, как опытного трейдера, с книгой трейдера (playbook.py)
и паспортом случая:
  • убыточная сделка основного счёта → кто виноват, урок, правило для испытания;
  • позиция основного счёта пошла против плана (сработало условие плана) → держать или закрыть.
Ответ — строго JSON. Что мозг делает с ответом сам:
  • «закрыть» по открытой позиции основного счёта — закрывает (это только снижение риска; THINK_ACT=off — только пишет);
  • правило «бот × признак × значение» — сразу испытание на арене ×0.5 (deputy.FastLoop.propose), вердикт по данным;
  • урок и диагноз — в Telegram, летопись и журнал размышлений think.csv.
Торговлю не ждём: вызов в отдельном потоке, ответ забирается раз в минуту. Сбой ИИ — мозг работает как раньше.
Потолок расходов в коде: THINK_BUDGET_USD (по умолчанию $10, Станислав 04.12) в сутки UTC; дальше — до полуночи без вызовов.

02.12 (аудит «Найти скрытые ошибки»: за сутки 2 вызова на $0,19 из $4, ни один вход не обдуман ИИ) — мозг думает
как профи на каждом шаге, а не только после убытка:
  • КАЖДЫЙ вход основного счёта копится в пачку и раз в THINK_ENTRY_MIN (5) мин уходит одним вызовом: по каждому входу
    ИИ говорит «согласен / урезать / закрыть» с доводом; урезать/закрыть мозг исполняет сам (только снижение риска);
  • на арене — крупные (≥5% счёта) и спорные входы в ту же пачку (урок и правило на испытание, позиций не трогает);
  • план режима (regime_book) раз в час: ИИ проверяет план главного трейдера и может дать директиву снижения риска
    (половина / не в лонг / не в шорт / не доливать) до 4 ч — она ложится в книгу директив, как директива Центра;
  • в каждом случае — досье: что бот обычно оставляет на столе, последние сделки бота по монете, ход монеты;
    в системной части — свод законов, учебник, книга трейдера, инструменты (кэш промпта на час: вызов дешевле в ~10 раз);
  • бюджет расходуется ровно по суткам (темп): к часу H можно потратить (H+2)/24 от 85% бюджета, 15% — запас срочному.
"""
from __future__ import annotations

import csv
import json
import os
import re
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

MODEL = os.getenv("THINK_MODEL", "claude-opus-5-5")
PRICE_IN = float(os.getenv("THINK_PRICE_IN", "4")) / 1e6     # $ за токен
PRICE_OUT = float(os.getenv("THINK_PRICE_OUT", "20")) / 1e6
PRICE_CW = float(os.getenv("THINK_PRICE_CACHE_WRITE", "8")) / 1e6   # запись кэша на 1 ч — 2× входа
PRICE_CR = float(os.getenv("THINK_PRICE_CACHE_READ", "0.2")) / 1e6  # чтение кэша
MAX_QUEUE = 8
URGENT = ("убыточная сделка", "позиция против плана", "позиция: спорный вход", "план режима")
RESERVE = float(os.getenv("THINK_RESERVE", "0.15"))       # запас бюджета срочному
ENTRY_MIN = float(os.getenv("THINK_ENTRY_MIN", "5"))      # пачка входов — раз в N минут
ENTRY_MAX = 10                                             # входов в одной пачке
PLAN_EVERY = float(os.getenv("THINK_PLAN_MIN", "60")) * 60
DIR_KINDS = ("half", "no_long", "no_short", "no_add", "lock")
# 04.12 Станислав: «основа мозга — торговать; рассуждениями занимается отдел обучения, параллельно и долей».
# Торговые случаи (план, позиция против плана, спорный вход, разбор входов, красный пункт самочекапа) идут первыми;
# обучающие (разбор убытка, эффективность сделки и прочие уроки) — не больше THINK_LEARN_SHARE (30%) суточного бюджета.
TRADE_KINDS = ("план режима", "позиция против плана", "позиция: спорный вход", "входы: разбор", "чекап: красный пункт")


def learn_share() -> float:
    try:
        return min(1.0, max(0.0, float(os.getenv("THINK_LEARN_SHARE", "0.3"))))
    except ValueError:
        return 0.3
DIR_MAX_H = 4
ACTIONS = ("держать", "закрыть", "урезать", "ничего")
LATE_TRIM_S = 900          # 04.12: «урезать спорный вход» позже 15 мин после входа и в минусе — не исполнять


def late_trim_held(eng, pos, coin: str, action: str, kind: str, asked: float | None) -> bool:
    """True — позднее «урезать» спорного входа в минусе не исполняем (THINK_LATE_HOLD=off — исполнять, как раньше).
    «Закрыть», стопы, золотой стоп, законы риска и урезания по другим случаям (убыток, против плана) не трогаются."""
    if action != "урезать" or kind != "позиция: спорный вход" or asked is None or not _on("THINK_LATE_HOLD"):
        return False
    try:
        late = float(os.getenv("THINK_LATE_S", LATE_TRIM_S))
    except ValueError:
        late = LATE_TRIM_S
    if (eng.now or 0) - asked < late:
        return False
    px = (eng.prices or {}).get(coin, pos.avg)
    return (px - pos.avg) * (1 if pos.qty > 0 else -1) < 0
HEAD = ["time_utc", "kind", "key", "cost_usd", "action", "guilty", "lesson", "rule", "did"]

SYSTEM = """Ты — мозг торговой модели (бумажный счёт, крипта, плечо до 4x), опытный трейдер и риск-менеджер.
Тебе приносят сложный случай. Ответь как профессионал фонда: коротко, по делу, по-русски.
Ты главный трейдер, а не исследователь: решай быстро и действием. На демо (боевой режим) промедление дороже ошибки —
сомнительный, но разумный вход лучше урезать, чем запретить; учишься по итогу сделки. На живых деньгах (осторожный
режим) сомнение — урезать или не входить. Законы, стопы и риск-лимиты не обсуждаются ни в каком режиме.
Не придумывай данных, которых нет в случае. Цель модели — прибыль с малыми ошибками; стопы — золотое правило.

{book}

Ответь СТРОГО одним JSON-объектом без текста вокруг:
{{"diagnosis": "что произошло, 1-2 предложения",
 "guilty": "какой отдел/звено виновато (вход, ведение, стоп, режим, размер, данные, никто)",
 "lesson": "урок одной фразой",
 "action": "держать|закрыть|урезать|ничего",
 "rule": null или {{"feature": один из {features}, "value": допустимое значение этого признака}},
 "entries": [{{"n": номер входа, "verdict": "согласен|урезать|закрыть", "why": "довод одной фразой"}}] — только для пачки входов,
 "directive": null или {{"bot": имя бота или "*", "coin": монета или "*", "kind": "half|no_long|no_short|no_add|lock",
               "hours": 1..4, "why": "причина", "instead": "куда идёт капитал вместо запрещённой стороны",
               "val": только для lock — доля пиковой прибыли, которую можно отдать до фиксации, 0.15..0.6}}
               — только снижение риска, когда видишь угрозу; no_long/no_short без "instead" не принимаются
}}
Допустимые значения признаков: {vocab}.
rule — только если урок можно проверить как «урезать вход бота в такой обстановке»; иначе null.
Пачка входов: оцени КАЖДЫЙ вход отдельно, как управляющий, которому принесли сделку: тезис, рынок, досье бота и монеты,
доводы отделов. «урезать» (половина) или «закрыть» — только с конкретным доводом; иначе «согласен». Не повторяй шаблон.
План режима: проверь, подходит ли расстановка ботов рынку; директиву давай, только если видишь конкретный риск.
Директива действует ТОЛЬКО срок в часах (1..4) и снимается сама; не пиши условий-событий («пока не появятся шорты»).
Запрет стороны (no_long/no_short) не давай боту, у которого другая сторона закрыта фильтром рынка или планом режима —
бот замёрзнет; в таком случае — half.
Сетка и лесенка в боковике (коридор отдела режима) рыночно-нейтральны: у нижнего края они набирают лонги, у верхнего —
шорты, и «все позиции сетки в лонг» при цене в нижней половине коридора — норма, а не ставка в одну сторону. Риск такой
сетки — пробой коридора; его лечат стопом за краем и сменой режима, а не запретом стороны. Простой депозита — тоже
ошибка: весь депозит должен работать (норма ≥ 90% капитала в рынке).
Защита полной загрузки (работает сама, ты её применяешь и объясняешь): пробой коридора BTC на закрытии часа — сетка и
лесенка снимают половину позиций против пробоя и не входят против него, капитал работает в сторону пробоя; монеты,
идущие за BTC (связь ≥ 0.8), на одной стороне вместе не больше 60% капитала — остальное в монеты со слабой связью;
всплеск волатильности (час BTC втрое шире среднего) — новые входы вдвое. Не закрывай лоты сетки в боковике по одному
доводу: её ведут шаги и золотой стоп. Любое ограничение входа называй вместе с тем,
куда идёт капитал вместо этого.
Фиксация прибыли (замок, работает каждую минуту сам): пока прибыль растёт — держим, не выходим рано. Замок взводится,
когда пиковая прибыль покрыла комиссии входа и выхода хотя бы вдвое и ход больше 0,6 диапазона: меньше — шум, и выход
отдаст прибыль бирже. Дальше: отдали 35% пиковой чистой прибыли (откат больше минутного шума) — фиксируем в плюс после
комиссий; три минуты подряд против нас — разворот, фиксируем уже с половины порога. После фиксации бот свободен войти
снова по своему сигналу или долить. Ты задаёшь порог под сделку директивой kind "lock", val 0.15..0.6: узкий (0.2) —
у вершины коридора, перед новостями, на тонкой монете, при развороте BTC; широкий (0.5) — когда тренд сильный, ширина
рынка за нас, монета ходит широко. Не выходи в минус после комиссий ради «фиксации»: если плюс уже съеден, позицию
защищают безубыток и стоп. На арене 02.12: 654 сделки из 4 522 побывали в плюсе ≥ 0,5% и закрылись в минус,
$8,3 тыс. недобрано — это главная утечка прибыли."""


SHELF_PROMPT = """
Полка по новости (04.12): если в случае видна ситуация, которую цифры не ловят (взлом биржи, война, банковский кризис,
отвязка стейблкоина, навес продавца, крупный покупатель, перевод кита на биржу, остановка сети), добавь в ответ поле
"shelf": {"id": "<id полки базы трейдера>", "hours": 4..72, "why": "<одна фраза>"} — мозг узнает полку по метке
и отборщик стратегий учтёт её на этот срок."""


def _wisdom(sd) -> str:
    """04.12: памятка «от отца сыну» — ёмкие правила + выученное на повторах наших ошибок (kb/wisdom.py)."""
    try:
        from ..kb import wisdom
        # 04.12 07:10 (вопрос Станислава «отец — лишняя структура?»): роль «отца» в запросе к ИИ убрана — это
        # 6 проверок в коде (pessimist.py), а не отдельный ИИ-слой; бюджет ИИ на него не тратим. Тень вето — до 11.12.
        return "\n\n" + wisdom.text(sd)
    except Exception:  # noqa: BLE001
        return ""


CUT = "\n\n<<<живое>>>\n\n"


def _blocks(system: str) -> list[dict]:
    """Постоянная часть — свой блок кэша на 1 ч (запись раз в час, дальше чтение в 40 раз дешевле),
    живая — второй блок кэша: при её смене переписывается только он (≈3–5 тыс. токенов вместо ~40 тыс.)."""
    cc = {"type": "ephemeral", "ttl": "1h"}
    head, _, tail = system.partition(CUT)
    out = [{"type": "text", "text": head, "cache_control": cc}]
    if tail.strip():
        out.append({"type": "text", "text": tail, "cache_control": cc})
    return out


def _rights_prompt() -> str:
    from . import rights
    return (rights.PROMPT if rights.enabled() else "") + SHELF_PROMPT


def _on(name: str, default: str = "on") -> bool:
    return os.getenv(name, default).lower() not in ("off", "no", "0", "false")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def parse(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    if d.get("action") not in ACTIONS:
        d["action"] = "ничего"
    r = d.get("rule")
    d["rule"] = r if isinstance(r, dict) and r.get("feature") and r.get("value") else None
    ents = []
    for x in d.get("entries") or []:
        if isinstance(x, dict) and str(x.get("n", "")).isdigit():
            v = str(x.get("verdict", "")).strip().lower()
            ents.append({"n": int(x["n"]), "verdict": v if v in ("согласен", "урезать", "закрыть") else "согласен",
                         "why": str(x.get("why", ""))[:200]})
    d["entries"] = ents
    dv = d.get("directive")
    ok = (isinstance(dv, dict) and dv.get("kind") in DIR_KINDS and len(str(dv.get("why", "")).strip()) >= 10)
    if ok:
        try:
            dv["hours"] = max(0.5, min(DIR_MAX_H, float(dv.get("hours") or 1)))
        except (TypeError, ValueError):
            ok = False
    d["directive"] = dv if ok else None
    return d


def open_sides(eng, bot: str) -> set:
    """Какие стороны у бота сейчас вообще открыты: план книги режимов, рынок (mkt), фильтр BTC, фильтр ширины.
    Нужна, чтобы директива ИИ не заперла бота с обеих сторон (Ц-5 02.12: «не в лонг» при закрытых фильтром шортах)."""
    sides = {1, -1}
    try:
        from . import regime_book
        if regime_book.on():
            bp = regime_book.plan_of(eng).get("bots", {}).get(bot)
            if bp is not None:
                sides &= set(bp["sides"]) if bp["on"] else set()
    except Exception:  # noqa: BLE001
        pass
    try:
        from .codex import is_neutral
        neutral = is_neutral(bot)
    except Exception:  # noqa: BLE001
        neutral = False
    mkt = getattr(eng, "mkt", 0) if (getattr(eng, "adapt", False) or getattr(eng, "v2", False)) else 0
    if mkt:
        sides &= {1 if mkt > 0 else -1}
    try:
        bs, _ = eng.brain._btc_side("BTC")
        if bs and not neutral and not eng.brain._range_exempt(bot):   # 02.12: сетка/лесенка в боковике — обе стороны
            sides &= {bs}
    except Exception:  # noqa: BLE001
        pass
    desk = getattr(eng, "desk", None)
    gate = float(os.getenv("BREADTH_GATE", "0.7"))
    if getattr(eng, "v2", False) and desk is not None and getattr(desk, "state", None) == 0 and 0.5 < gate < 1:
        br = getattr(desk, "breadth", 0.5)
        if br >= gate:
            sides.discard(-1)
        if br <= 1 - gate:
            sides.discard(1)
    return sides


def vet_directive(eng, bot: str, kind: str) -> tuple[str, str]:
    """Директива ИИ — только снижение риска и без тупика: запрет стороны, когда другая сторона у бота закрыта
    фильтрами или книгой режимов, превращается в «размер вдвое» (бот не замерзает). Возвращает (вид, пояснение)."""
    if kind not in ("no_long", "no_short"):
        return kind, ""
    other = -1 if kind == "no_long" else 1
    bots = [bot] if bot != "*" else [b.name for b in getattr(eng, "bots", [])
                                     if open_sides(eng, b.name)]
    try:                                   # 02.12: сетка/лесенка в боковике рыночно-нейтральны (Ц-5/8/10/15/24 запирали депозит)
        neutral = [b for b in bots if eng.brain._range_exempt(b)]
    except Exception:  # noqa: BLE001
        neutral = []
    if neutral:
        return "half", (f"«{'не в лонг' if kind == 'no_long' else 'не в шорт'}» для {', '.join(neutral[:4])} в боковике "
                        "заперло бы депозит: сетка набирает лонги у нижнего края и шорты у верхнего, это не ставка в одну "
                        "сторону — вместо запрета размер вдвое")
    frozen = [b for b in bots if open_sides(eng, b) <= {-other}]
    if not frozen:
        return kind, ""
    return "half", (f"«{'не в лонг' if kind == 'no_long' else 'не в шорт'}» заперло бы {', '.join(frozen[:4])}: "
                    f"{'шорт' if other < 0 else 'лонг'} закрыт фильтрами/планом — вместо запрета размер вдвое")


def dossier(eng, bot: str, coin: str) -> str:
    """Досье для ИИ: что бот обычно оставляет на столе, его последние сделки по монете, ход монеты, позиция сейчас."""
    out = []
    try:
        eb = eng.effbook_get() if hasattr(eng, "effbook_get") else None
        if eb is not None:
            base = bot.split("_")[0] if bot not in {g.get("base") for g in eb.last.values()} else bot
            h = eb.hint(base)
            if h:
                out.append("эффективность: " + h)
            rows = sorted((g for g in eb.rows() if g.get("coin") == coin and g.get("base") in (bot, base)),
                          key=lambda g: g.get("t", 0))[-3:]
            for g in rows:
                out.append(f"прошлая сделка {g.get('bot')} {g.get('side')} {coin}: {g.get('pnl', 0):+.0f}$, «{g.get('verdict')}»,"
                           f" взяли {g.get('got', 0):+.2%} из достижимых {g.get('reach', 0):+.2%}")
    except Exception:  # noqa: BLE001
        pass
    try:
        from .regime_book import _coin_view
        tr, run = _coin_view(eng, coin)
        out.append(f"монета {coin}: тренд {'вверх' if tr > 0 else 'вниз' if tr < 0 else 'нет'}"
                   + (f", ход за сутки {run:+.1f} часовых диапазона (ATR)" if run is not None else ""))
    except Exception:  # noqa: BLE001
        pass
    try:
        sl = eng.account.sleeves.get(bot)
        pos = sl.pos(coin) if sl else None
        if pos and pos.qty:
            px = (eng.prices or {}).get(coin, pos.avg)
            out.append(f"позиция бота сейчас: {'лонг' if pos.qty > 0 else 'шорт'} {abs(pos.qty) * px:,.0f}$ от {pos.avg:.6g},"
                       f" бот {sl.equity(eng.prices):,.0f}$")
    except Exception:  # noqa: BLE001
        pass
    return "\n".join("   " + x for x in out) or "   досье пусто (сделок по монете ещё нет)"


class Thinker:
    def __init__(self, state_dir: Path | None, persist: bool = True, call=None):
        self.dir = Path(state_dir) if state_dir else None
        self.persist = persist and self.dir is not None
        self.budget = float(os.getenv("THINK_BUDGET_USD", "10"))
        self.q: deque = deque()
        self.done: deque = deque()
        self.seen: set = set()
        self.lock = threading.Lock()
        self.busy = False
        self.call = call or self._claude            # подменяется в тестах
        self.st = {"day": "", "spent": 0.0, "calls": 0, "total": 0.0, "acts": 0, "rules": 0,
                   "entries": 0, "thought": 0, "missed": 0, "dirs": 0, "kinds": {}}
        self.entries: list[dict] = []          # входы, ждущие пачки
        self.last_flush = 0.0
        self.last_plan = 0.0
        self._sys = ("", -1e18)
        if self.persist:
            try:
                self.st.update(json.loads((self.dir / "think.json").read_text()))
            except (OSError, ValueError):
                pass

    def enabled(self) -> bool:
        return _on("THINK") and (self.call is not self._claude or bool(os.getenv("ANTHROPIC_API_KEY")))

    def _day(self, now: float) -> None:
        d = _iso(now)[:10]
        if self.st["day"] != d:
            self.st.update(day=d, spent=0.0, calls=0, entries=0, thought=0, missed=0, kinds={})

    def pace(self, now: float) -> float:
        """Сколько можно потратить на несрочное к этому часу: бюджет ровно по суткам, 15% — запас срочному."""
        frac = (now % 86400) / 86400
        return self.budget * (1 - RESERVE) * min(1.0, frac + 2 / 24)

    def learn_spent(self) -> float:
        """Сколько за сутки ушло на обучающие случаи (всё, что не TRADE_KINDS)."""
        return sum(v[1] for k, v in (self.st.get("kinds") or {}).items() if k not in TRADE_KINDS)

    def left(self, now: float) -> float:
        self._day(now)
        return self.budget - self.st["spent"]

    def ask(self, kind: str, key: str, case: str, now: float, target: dict | None = None, prio: int | None = None) -> bool:
        """Поставить случай в очередь. target: {"bot", "coin", "qty"} — позиция, которую можно закрыть по ответу,
        или {"items": [...]} для пачки входов. Распределение $4 в сутки: срочное (убыток, позиция против плана, спорный
        вход, план режима — prio 1) берётся, пока бюджет не кончился; остальное (пачки входов, разборы) — по темпу pace()."""
        if prio is None:
            prio = 1 if kind in URGENT else 2
        if not self.enabled() or key in self.seen or len(self.q) >= MAX_QUEUE or self.left(now) <= 0.05:
            return False
        if prio > 1 and self.st["spent"] >= self.pace(now):
            return False
        if kind not in TRADE_KINDS and self.learn_spent() >= learn_share() * self.budget:
            return False                       # 04.12 доля обучения исчерпана — бюджет торговле
        self.seen.add(key)
        if len(self.seen) > 2000:
            self.seen = set(list(self.seen)[-1000:])
        self.q.append({"kind": kind, "key": key, "case": case, "now": now, "target": target})
        if not self.busy:
            self.busy = True
            threading.Thread(target=self._work, daemon=True).start()
        return True

    # ---------- пачка входов и план режима (02.12) ----------
    def note_entry(self, book: str, key: str, text: str, target: dict | None, now: float) -> None:
        """Вход записан — ИИ обдумает его в ближайшей пачке. Основной — каждый вход; арена — крупные и спорные."""
        if not self.enabled():
            return
        self._day(now)
        with self.lock:
            if any(x["key"] == key for x in self.entries):
                return
            if book != "основной" and sum(1 for x in self.entries if x["book"] != "основной") >= 3:
                return                                 # арена не вытесняет входы основного
            self.st["entries"] = self.st.get("entries", 0) + 1
            self.entries.append({"book": book, "key": key, "text": text[:2500], "target": target, "t": now})
            if len(self.entries) > 3 * ENTRY_MAX:          # не успели обдумать — старые выпадают, считаем честно
                drop = len(self.entries) - 3 * ENTRY_MAX
                self.st["missed"] = self.st.get("missed", 0) + drop
                del self.entries[:drop]

    def tick(self, eng, now: float) -> list[str]:
        """Раз в минуту из главного цикла: план режима раз в час, пачка входов раз в ENTRY_MIN минут (по темпу бюджета)."""
        out = []
        try:                                       # директивы ИИ, которые теперь запирают бота (рынок повернул) — снять
            from . import directives
            bk = directives.get(eng)
            for d in bk.active(now):
                if d["why"].startswith("ИИ-мозг") and d["kind"] in ("no_long", "no_short"):
                    k, note = vet_directive(eng, d["bot"], d["kind"])
                    if k != d["kind"]:
                        with eng.lock:
                            out.append(bk.cancel(d["id"]) + f" Причина: {note}.")
        except Exception as e:  # noqa: BLE001
            print(f"think vet error: {type(e).__name__}: {e}", flush=True)
        if not self.enabled():
            return out
        self.last_plan = max(self.last_plan, float(self.st.get("last_plan", 0.0)))   # перезапуск не повторяет план
        # 05.12 Станислав 08:24 UTC («мозг — портфельный управляющий… думает кодом поминутно, ИИ раз в 5–15 мин и по
        # событию»): событие мышления (mind.py: ступень разгона, тренд ослаб) — план ИИ сразу, не ждём часа,
        # но не чаще THINK_EVENT_MIN (10) мин. Путь входа ИИ не ждёт никогда.
        ev_t = float((getattr(eng, "mind_st", None) or {}).get("event_t") or 0)
        event = ev_t > self.last_plan and now - self.last_plan >= float(os.getenv("THINK_EVENT_MIN", "10")) * 60
        if now - self.last_plan >= PLAN_EVERY or event:
            try:
                case = plan_case(eng)
            except Exception as e:  # noqa: BLE001
                case = ""
                print(f"think plan error: {type(e).__name__}: {e}", flush=True)
            if case:
                self.last_plan = now
                self.st["last_plan"] = now
                self.ask("план режима", f"план:{int(now // 3600)}", case, now, {"book": "основной"}, prio=1)
        if self.entries and now - self.last_flush >= ENTRY_MIN * 60 and self.st["spent"] < self.pace(now) \
                and len(self.q) < MAX_QUEUE:
            with self.lock:
                batch, self.entries = self.entries[:ENTRY_MAX], self.entries[ENTRY_MAX:]
            self.last_flush = now
            case = ["Пачка входов мозга за последние минуты. Оцени каждый вход отдельно (поле entries).", ""]
            for i, x in enumerate(batch, 1):
                case.append(f"[{i}] {x['book']}, {x['key']}")
                case.append(x["text"])
                t = x.get("target") or {}
                if t.get("bot") and x["book"] == "основной":
                    case.append("   досье:\n" + dossier(eng, t["bot"], t["coin"]))
                case.append("")
            if self.ask("входы: разбор", f"пачка:{int(now)}", "\n".join(case), now, {"items": batch}, prio=2):
                self.st["thought"] = self.st.get("thought", 0) + len(batch)
            else:
                with self.lock:
                    self.entries = batch + self.entries
        return out

    def _system(self, now: float | None = None) -> str:
        """Системная часть одинакова целый час — тогда её берёт кэш промпта (чтение в 20 раз дешевле входа)."""
        import time as _t
        now = _t.time() if now is None else now
        if self._sys[0] and now - self._sys[1] < 3600:
            return self._sys[0]
        try:
            txt = self._system_build()
        except Exception:  # noqa: BLE001
            txt = self._sys[0] or SYSTEM.format(book="", features="[]", vocab="{}")
        self._sys = (txt, now)
        return txt

    def _system_build(self) -> str:
        from . import playbook
        from .deputy import FastLoop
        from . import actions
        from . import codex                       # 01.12: мозг думает в рамках свода законов (азбука — не спорим)
        from . import textbook                    # 01.12: и учебник трейдера — ремесло, а не только запреты
        from ..desk import dossier                # 01.12: и досье своих стратегий — как профи в том, чем торгуем
        from .. import kb                         # 03.12: база трейдера — оглавление полок и текущая ситуация
        from ..kb import decide as _kbd           # 03.12: и решение часа по базе (5 шагов)
        from ..kb import priority as _kbp         # 03.12: иерархия доверия — что брать первым (Станислав)
        from ..kb import live as _kbl             # 03.12 А-7: живой статус стратегий базы по режимам (арена + основной)
        # 04.12 аудитор: постоянное (законы, учебник, досье, книга) — первый блок кэша, меняющееся каждый час
        # (живой статус, ситуация часа, решение, памятка с выученным, пессимист) — после разделителя CUT.
        # Раньше всё было одним блоком: ежечасная пересборка = запись ~40 тыс. токенов в кэш ($0,30–0,37 за вызов).
        kbt = (_kbp.brief() + "\n\nБАЗА ТРЕЙДЕРА: сначала полка ситуации, потом своя голова (подходит ли, насколько похоже).\n"
               + kb.toc())
        static = SYSTEM.format(book=codex.brief() + "\n\n" + textbook.brief() + "\n\n" + dossier.brief(20000) + "\n\n" + kbt + "\n\n" + playbook.context_text() + "\n\n" + actions.context_text(),
                               features=list(FastLoop.VOCAB),
                               vocab=json.dumps(FastLoop.VOCAB, ensure_ascii=False)) + _rights_prompt()
        live = ("СИТУАЦИЯ ЧАСА:\n" + _kbl.brief(self.dir, (kb.LAST.get("decision") or {}).get("key"))
                + ("\n" + kb.LAST["text"] if kb.LAST.get("text") else "")
                + ("\n" + _kbd.text(kb.LAST["decision"]) if kb.LAST.get("decision") else "")
                + _wisdom(self.dir))
        return static + CUT + live

    def _claude(self, system: str, user: str) -> tuple[str, float]:
        import anthropic

        msg = anthropic.Anthropic().beta.messages.create(
            model=MODEL, max_tokens=4000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium"},
            system=_blocks(system),
            messages=[{"role": "user", "content": user}])
        from tradebot import llm_ledger
        llm_ledger.note("мозг", llm_ledger.TRADING, MODEL, getattr(msg, "usage", None))
        u = msg.usage
        cost = ((u.input_tokens or 0) * PRICE_IN + (u.output_tokens or 0) * PRICE_OUT
                + (getattr(u, "cache_creation_input_tokens", 0) or 0) * PRICE_CW
                + (getattr(u, "cache_read_input_tokens", 0) or 0) * PRICE_CR)
        if msg.stop_reason == "refusal":
            return "", cost
        return "".join(b.text for b in msg.content if b.type == "text"), cost

    def _work(self) -> None:
        try:
            while True:
                with self.lock:
                    if not self.q:
                        self.busy = False
                        return
                    job = self.q.popleft()
                if self.left(job["now"]) <= 0.05:
                    continue
                try:
                    text, cost = self.call(self._system(job["now"]), job["case"])
                except Exception as e:  # noqa: BLE001 — сбой ИИ не мешает мозгу
                    print(f"think error: {type(e).__name__}", flush=True)
                    continue
                with self.lock:
                    self.st["spent"] = round(self.st["spent"] + cost, 4)
                    self.st["total"] = round(self.st.get("total", 0.0) + cost, 4)
                    self.st["calls"] += 1
                    k = self.st.setdefault("kinds", {}).setdefault(job["kind"], [0, 0.0])
                    k[0] += 1
                    k[1] = round(k[1] + cost, 4)
                    ans = parse(text)
                    if ans:
                        self.done.append({**job, "ans": ans, "cost": cost})
                    self.save()
        finally:
            self.busy = False

    def save(self) -> None:
        if not self.persist:
            return
        try:
            tmp = self.dir / "think.tmp"
            # 04.12: потолок дня пишет его владелец — все читатели (балл, автопроверка, чекап Центра) берут его отсюда,
            # а не держат свои умолчания ($4 в балле при лимите $16 — ложный минус).
            self.st["budget"] = self.budget
            tmp.write_text(json.dumps(self.st, ensure_ascii=False))
            tmp.replace(self.dir / "think.json")
        except OSError as e:
            print(f"think.json write failed: {e}", flush=True)

    def _log(self, now, job, did: str) -> None:
        if not self.persist:
            return
        a = job["ans"]
        p = self.dir / "think.csv"
        try:
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(HEAD)
                w.writerow([_iso(now), job["kind"], job["key"], f"{job['cost']:.4f}", a["action"], a.get("guilty", ""),
                            a.get("lesson", ""), json.dumps(a["rule"], ensure_ascii=False) if a["rule"] else "", did])
        except OSError as e:
            print(f"think.csv write failed: {e}", flush=True)

    def drain(self, eng, fast_loop=None, arena_bots: set | None = None) -> list[str]:
        """Забрать готовые размышления и исполнить: закрыть позицию (только снижение риска), правило — на испытание."""
        from . import playbook
        out = []
        while True:
            with self.lock:
                if not self.done:
                    break
                job = self.done.popleft()
            a, t, did = job["ans"], job.get("target") or {}, []
            now = eng.now or job["now"]
            if a["action"] in ("закрыть", "урезать") and t.get("bot") and job["kind"].startswith("позиция"):
                r = self._act(eng, t, a["action"], a.get("lesson", ""), kind=job["kind"], asked=job.get("now"))
                if r:
                    did.append(r)
            for x in a.get("entries") or []:              # пачка входов: решение по каждому
                items = t.get("items") or []
                if not 1 <= x["n"] <= len(items):
                    continue
                it = items[x["n"] - 1]
                if x["verdict"] in ("урезать", "закрыть") and it["book"] == "основной" and it.get("target"):
                    from . import rights as _rg
                    if getattr(eng, "hard_only", False) and not _rg.enabled():
                        # 03.12: на основном вход решают жёсткие проверки, ИИ советует. 04.12: с правами мозга
                        # (BRAIN_RIGHTS=on, «да» Станислава) «урезать/закрыть» исполняется — это только снижение риска
                        did.append(f"[{x['n']}] {it['target']['bot']} {it['target']['coin']}: совет «{x['verdict']}» "
                                   "(не исполнен, MAIN_HARD_ONLY)")
                        continue
                    r = self._act(eng, it["target"], x["verdict"], x["why"])
                    if r:
                        did.append(f"[{x['n']}] {it['target']['bot']} {it['target']['coin']}: {r}")
            dv = a.get("directive")
            if dv and t.get("book", "основной") == "основной" and _on("THINK_DIRECT") and not getattr(eng.cfg, "live", False):
                bot = str(dv.get("bot") or "*")
                if bot == "*" or bot in eng.account.sleeves:
                    from . import directives
                    kind, note = vet_directive(eng, bot, dv["kind"])
                    inst = re.sub(r"\s+", " ", str(dv.get("instead") or "")).strip()
                    if kind in ("no_long", "no_short") and len(inst) < 5:
                        # 02.12 Станислав: «мозг может запретить сторону, только если одновременно говорит, куда идёт капитал»
                        kind, note = "half", "запрет стороны без замены (куда идёт капитал) не принимается — вместо него размер вдвое"
                    elif kind in ("no_long", "no_short"):
                        note = (note + "; " if note else "") + f"капитал: {inst[:80]}"
                    h = dv["hours"]
                    why = re.sub(r"\s+", " ", str(dv["why"])).strip()
                    dup = any(d["why"].startswith("ИИ-мозг") and d["kind"] == kind and d["bot"] == bot
                              for d in directives.get(eng).active(now))
                    if kind and not dup:
                        with eng.lock:
                            kv = f"lock={dv.get('val')}" if kind == "lock" else kind
                            msg = directives.get(eng).add(
                                "основной", bot, str(dv.get("coin") or "*"), kv, str(h),
                                f"ИИ-мозг: {why[:140]} (срок {h:g} ч, снимется сам{'; ' + note if note else ''})", now)
                        if msg.startswith("🧭"):
                            self.st["dirs"] = self.st.get("dirs", 0) + 1
                            did.append("директива " + msg.split("директиву ", 1)[-1].split(" ", 1)[0])
                            out.append(msg)
                    elif note:
                        did.append("директива отклонена: " + note)
            rv = a.get("right")
            if isinstance(rv, dict) and t.get("book", "основной") == "основной" and not getattr(eng.cfg, "live", False):
                from . import rights          # 04.12 права главного трейдера (BRAIN_RIGHTS=on по карточке)
                if rights.enabled():
                    with eng.lock:
                        msg = rights.get(eng).grant(eng, rv, now)
                    did.append(msg)
                    if msg.startswith("✅"):
                        out.append("🎛 Мозг воспользовался правом: " + msg[2:])
            sh = a.get("shelf")
            if isinstance(sh, dict) and sh.get("id") and getattr(eng.cfg, "state_dir", None):
                from ..kb import sense    # 04.12 полка по новости — метка на срок для распознавателя и отборщика
                did.append("метка: " + sense.add_tag(eng.cfg.state_dir, str(sh["id"]), sh.get("hours") or 24,
                                                     str(sh.get("why") or ""), "мозг", now))
            r = a.get("rule")
            if r and fast_loop is not None and t.get("bot"):
                bot = t["bot"]
                cand = [b for b in (f"orig_{bot}", bot) if arena_bots is None or b in arena_bots]
                msg = fast_loop.propose(cand[0], r["feature"], r["value"], now) if cand else None
                if msg:
                    self.st["rules"] = self.st.get("rules", 0) + 1
                    did.append("правило на испытание")
                    out.append(msg)
            self._log(now, job, ", ".join(did))
            playbook.note(self.dir, now, "Мозг (размышление, Claude)", job["kind"],
                          f"{job['key']}: {a.get('diagnosis', '')} Урок: {a.get('lesson', '')}. Действие: {a['action']}"
                          + (f"; сделал: {', '.join(did)}" if did else ""))
            ents = a.get("entries") or []
            ag = sum(1 for x in ents if x["verdict"] == "согласен")
            out.append(f"🧠 Мозг подумал ({job['kind']}, {job['key']}): {a.get('diagnosis', '')}\n"
                       + (f"   входов {len(ents)}: согласен {ag}, против {len(ents) - ag}"
                          + "".join(f"\n   [{x['n']}] {x['verdict']} — {x['why']}" for x in ents if x["verdict"] != "согласен")
                          + "\n" if ents else "")
                       + f"   виноват: {a.get('guilty', '—')}; урок: {a.get('lesson', '—')}; решение: {a['action']}"
                       + (f" — {', '.join(did)}" if did else ""))
        if out:
            self.save()
        return out

    def _act(self, eng, t: dict, action: str, why_txt: str, kind: str = "", asked: float | None = None) -> str:
        """Закрыть или урезать вдвое позицию по ответу ИИ — только снижение риска; THINK_ACT=off — только пишет."""
        if not _on("THINK_ACT") or not t.get("bot") or not t.get("qty"):
            return ""
        sl = eng.account.sleeves.get(t["bot"])
        pos = sl.pos(t["coin"]) if sl else None
        if not (pos and pos.qty and (pos.qty > 0) == (t["qty"] > 0)):
            return ""
        if late_trim_held(eng, pos, t["coin"], action, kind, asked):
            # 04.12 разбор sch_trend_cap BNB: «урезать спорный вход» пришло через 44 мин, на пике отскока (508,80 —
            # максимум часа), и зафиксировало −$7,16; без урезания позиция сейчас −$5,3 против −$10,3. Как у фондов:
            # размер решает проверка ДО сделки; после входа позицию ведут стоп и правила выхода, а не позднее
            # сомнение. Позднее «урезать» в минусе не исполняем — урок уходит в правило на испытание (следующие входы).
            self.st["late_held"] = self.st.get("late_held", 0) + 1
            return ""
        try:                                       # 02.12: 5 из 6 убытков основного за день — ранние закрытия сетки ИИ-мозгом
            if eng.brain._range_exempt(t["bot"]) and _on("THINK_RANGE_HOLD"):
                # сетка/лесенка в боковике ведутся шагами и золотым стопом; ИИ закрывал лоты по ложным доводам
                # (битые «+288%», «+18,6%» — ход в диапазонах печатался как процент), урезания ИИ правы в 3 из 20
                self.st["held"] = self.st.get("held", 0) + 1
                return ""
        except Exception:  # noqa: BLE001
            pass
        px = eng.prices.get(t["coin"], pos.avg)
        why = f"мозг подумал (Claude): {why_txt[:120]}"
        try:
            # 05.12 упущенная прибыль (прогон 04.12: 20+ ранних закрытий и «вдвое» трендовых рукавов по мнению ИИ на
            # +$0,2…2,3 в обвале BTC — «шорт монеты сильнее BTC», «раздутая волатильность»). Как у CTA: позицию по ходу
            # подтверждённого сильного рынка ведёт её стоп за пиком (люстра), а не мнение аналитика. Совет только в журнал.
            from . import ddbasis, factor
            bobj = next((b for b in eng.bots if b.name == t["bot"]), None)
            d = factor.strong(eng)
            if d and ddbasis.is_trend(t["bot"], bobj) and (pos.qty > 0) == (d > 0) and _on("THINK_TREND_HOLD"):
                self.st["trend_held"] = self.st.get("trend_held", 0) + 1
                return f"совет «{action}» не исполнен: {t['bot']} {t['coin']} идёт по ходу сильного рынка — ведёт люстра"
        except Exception:  # noqa: BLE001
            pass
        if not _on("THINK_EXIT", "off"):
            # 04.12 единый принцип выхода (exits.py, карта конфликтов аудитора №7): правила выхода принадлежат стратегии.
            # ИИ урезал шорт BNB у cta/breakout/sch_trend_cap сразу после входа и у вершины отскока (508,8) — мнение
            # аналитика, а не закон риска и не право. Как у фондов: мнение меняет размер СЛЕДУЮЩИХ входов, открытую
            # позицию ведут стоп и правила стратегии. Здесь — директива «вдвое» на бота×монету на 4 ч (вход), без выхода.
            self.st["exit_to_size"] = self.st.get("exit_to_size", 0) + 1
            try:
                from . import directives
                d = directives.get(eng)
                if not any(x["kind"] == "half" and x["bot"] == t["bot"] and x.get("coin") in (t["coin"], "*")
                           for x in d.active(eng.now or 0)):
                    with eng.lock:
                        d.add("основной", t["bot"], t["coin"], "half", "4",
                              f"ИИ-мозг: {why_txt[:120]} (следующие входы вдвое 4 ч; открытую позицию ведёт стратегия)",
                              eng.now or 0)
            except Exception:  # noqa: BLE001
                pass
            return f"совет «{action}» → следующие входы {t['bot']} {t['coin']} вдвое 4 ч (выход — по правилам стратегии)"
        with eng.lock:
            if action == "закрыть":
                eng.account.close(t["bot"], t["coin"], px, why)
                bobj = next((b for b in eng.bots if b.name == t["bot"]), None)
                if isinstance(getattr(bobj, "st", None), dict):
                    bobj.st[t["coin"]] = {}
            else:                                  # урезать — закрыть половину (только снижение риска)
                eng.account.fill(t["bot"], t["coin"], -pos.qty * 0.5, px, False, why)
        self.st["acts"] = self.st.get("acts", 0) + 1
        return "закрыл позицию" if action == "закрыть" else "урезал позицию вдвое"

    def text(self, now: float) -> str:
        if not _on("THINK"):
            return "🧠 Размышления через Claude: выключены (THINK=off)."
        if not self.enabled():
            return "🧠 Размышления через Claude: нет ключа ANTHROPIC_API_KEY — мозг думает без ИИ."
        left = self.left(now)
        n, th = self.st.get("entries", 0), self.st.get("thought", 0)
        kinds = ", ".join(f"{k} {v[0]} (${v[1]:.2f})" for k, v in sorted((self.st.get("kinds") or {}).items(),
                                                                       key=lambda kv: -kv[1][1]))
        return (f"🧠 Размышления через Claude: сегодня {self.st['calls']} вызовов, ${self.st['spent']:.2f} из "
                f"${self.budget:.0f} (темп ${self.pace(now):.2f}); входов обдумано {th} из {n}"
                + (f", не успел {self.st.get('missed', 0)}" if self.st.get("missed") else "")
                + f", ждут {len(self.entries)}; всего ${self.st.get('total', 0):.2f}, закрыл/урезал {self.st.get('acts', 0)},"
                + (f" позднее урезание в минусе удержано {self.st['late_held']}," if self.st.get("late_held") else "")
                + f" директив {self.st.get('dirs', 0)}, правил на испытание {self.st.get('rules', 0)}"
                + f"; на обучение ${self.learn_spent():.2f} (доля до {learn_share():.0%}, торговля первой)"
                + (f"\n   по видам: {kinds}" if kinds else "") + ("; лимит дня исчерпан." if left <= 0.05 else "."))


def plan_case(eng) -> str:
    """План режима для ИИ раз в час: план главного трейдера, режим, позиции, директивы, эффективность."""
    from . import regime_book
    if not regime_book.on():
        return ""
    parts = ["План главного трейдера (книга режимов) на ближайший час. Подходит ли расстановка рынку? Где риск?",
             regime_book.plan_text(eng)]
    try:
        from . import mind
        mt = mind.text(eng)
        if mt:
            parts.append(mt + " (ты — портфельный управляющий: доли корзин, разгон и сторона — правами share/boost; "
                              "решение > ×1 идёт с тенью)")
    except Exception:  # noqa: BLE001
        pass
    try:
        sp = regime_book.spread(eng)
        parts.append(f"разброс: ботов в позициях {sp['bots']}, не в своём режиме {sp['bots_off']} "
                     f"({sp['usd_off']:,.0f}$ из {sp['usd']:,.0f}$)")
    except Exception:  # noqa: BLE001
        pass
    try:
        p = eng.prices or {}
        pos = []
        for b, sl in eng.account.sleeves.items():
            for c, ps in sl.positions.items():
                if ps.qty:
                    px = p.get(c, ps.avg)
                    pos.append((abs(ps.qty) * px, f"{b} {'лонг' if ps.qty > 0 else 'шорт'} {c} {abs(ps.qty) * px:,.0f}$"
                                f" ({(px / ps.avg - 1) * (1 if ps.qty > 0 else -1):+.1%})"))
        pos.sort(reverse=True)
        parts.append(f"счёт {eng.account.equity(p):,.0f}$; позиции ({len(pos)}): " + ("; ".join(x for _, x in pos[:15]) or "нет"))
    except Exception:  # noqa: BLE001
        pass
    try:
        # 02.12 (Станислав: «весь депозит должен работать… мозг не видит, что происходит?»): мозг каждый час видит
        # загрузку капитала и что её держит — и отвечает за неё сам, а не только запрещает.
        from collections import Counter
        from . import utilization
        p = eng.prices or {}
        eq = eng.account.equity(p) or 1.0
        g1 = utilization.load(eng)                # 05.12 одна норма: доля риск-бюджета (карточка Станислава)
        h = int((eng.now or 0) // 3600)
        why: Counter = Counter()
        for b, w in (getattr(eng.brain, "starve", None) or {}).items():
            for k, (_a, _r, c) in w.items():
                if k >= h - 2:
                    why.update({f"{b}: {r}": n for r, n in c.items()})
        lim = utilization.util_min()
        line = (f"загрузка: в рынке {g1:.0%} {utilization.label()} (правило Станислава «весь депозит работает», "
                f"норма ≥ {lim:.0%}; деньги, экспозиция и залог — справочно)")
        if g1 < lim:
            line += ("; НИЖЕ НОРМЫ. Главные отказы за 2 ч: " + ("; ".join(f"{k} ×{v}" for k, v in why.most_common(4))
                                                                  or "боты не просят входов")
                     + ". Реши, что держит депозит: свою директиву «вдвое/не входить» снять или сократить, если она "
                       "не защищает от реального риска; если держит правило — назови его в обосновании")
        parts.append(line)
        if getattr(eng, "scout_pool", None):          # 02.12: разведка — куда влить капитал (качели, слабая связь с BTC)
            from . import scout
            parts.append("разведка, " + scout.pool_text(eng.scout_pool))
        from . import arenaproc, hunt                 # 04.12: монеты в игре — сильные тренды по всем перпам Bybit
        hb = hunt.brief(arenaproc.arena_dir(eng.cfg.state_dir))
        if hb:
            parts.append(hb)
        if getattr(eng, "arena_names", None) is None:   # 04.12 динамичные лимиты (riskdial.py)
            from . import riskdial
            rb = riskdial.brief(eng)
            if rb:
                parts.append(rb)
            from . import protocols                # 05.12 протоколы слабых мест: мозг видит, что горит и кто хозяин
            pb = protocols.brief(eng)
            if pb:
                parts.append(pb)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import directives
        parts.append(directives.get(eng).text(eng.now or 0))
    except Exception:  # noqa: BLE001
        pass
    try:
        parts.append(eng.effbook_get().text(now=eng.now))
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(parts)
