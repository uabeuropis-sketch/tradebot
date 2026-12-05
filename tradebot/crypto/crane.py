"""Стоп-кран риск-офиса: лимиты просадки капсулы как в мультистратегийных фондах (01.12.2026, регламент Mercury).

Станислав, 01.12: «как это устроено в фондах… кто что должен делать». В Millennium и Citadel у каждой команды
(капсулы) свой лимит просадки от пика, и снимает её не сам трейдер и не распределитель, а независимый риск:
  * −5% от пика капсулы  → новые сделки вполовину (капитал капсулы урезан вдвое);
  * −7,5% от пика        → все позиции капсулы закрыты, капсула выключена.
У нас на основном счёте выключение до решения человека (/resume_bot, недельный комитет). Арена — лаборатория:
после −7,5% позиции закрываются, но капсула торгует четвертью размера, пока не заработает +2,5% (потом вдвое,
ещё +2,5% — полный); второй удар −7,5% на четверти — выключение на COOL_D дней. Так данные идут, а деньги не горят.
У нас раньше тормоза были −20%/−35% (арена) и −30%/−50% (основной) — в разы мягче фондовых.

Кто решает: только риск-офис. Мозг и бот стоп-кран не отменяют; выключенную капсулу на основном включает
человек (/resume_bot), на арене — сама по сроку (после второго удара), с половинным размером.
Пик (точка отсчёта) — с момента, когда стоп-кран начал смотреть на капсулу: старые просадки не наказываем
задним числом. После выключения и включения пик ставится заново от текущего счёта капсулы.

Режимы (config/settings.env): CRANE_ARENA и CRANE_MAIN = on (урезает и закрывает) | half (только урезает
вдвое, о закрытии — тревога) | watch (только тревога) | off. По умолчанию: арена on; основной half до итога v2
8.12 (закрытие боевого бота основного по новому лимиту — решение недельного комитета 6.12).
На арене стоп-кран не трогает контрольные копии v2 и тени v1: они обязаны жить по правилам основного,
иначе сравнение «как сейчас против варианта» перестанет быть честным.
Журнал: <state_dir>/crane.csv, состояние crane.json. Мозг урезает размер в Brain._check_open («стоп-кран риск-офиса»).
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import ddbasis

HALF = 0.05        # −5% от пика капсулы → размер вдвое
CLOSE = 0.075      # −7,5% → закрыть и выключить
RECOVER = 0.025    # вернулась выше −2,5% от пика → снова полный размер
DUST_USD = float(os.getenv("CRANE_DUST_USD", "50"))   # капсула меньше $50 без позиций — не капсула, кран молчит
COOL_D = 7         # дней выключения
MODES = ("on", "half", "watch", "off")
EXEMPT_ROLES = ("контроль v2", "тень v1")


def _no_pause() -> bool:
    """05.12 правило 8: после −7,5% капсула не выключается (ни на 7 дней, ни до человека), а торгует четвертью."""
    return os.getenv("CRANE_NO_PAUSE", "on").strip().lower() not in ("off", "no", "0")


def mode(book: str) -> str:
    key, default = ("CRANE_ARENA", "on") if book == "арена" else ("CRANE_MAIN", "half")
    m = os.getenv(key, default).strip().lower()
    return m if m in MODES else default


class Crane:
    def __init__(self, eng):
        self.book = "арена" if hasattr(eng, "arena_names") else "основной"
        self.folder = Path(eng.cfg.state_dir) if getattr(eng, "persist", False) else None
        self.peak: dict[str, float] = {}
        self.level: dict[str, int] = {}      # 0 норма, 1 вдвое, 2 выключена
        self.until: dict[str, float] = {}    # капсула выключена до (сек)
        self.warned: dict[str, int] = {}     # для режимов half/watch: о каком уровне уже сказали
        self.need: dict[str, float] = {}     # при каком счёте капсулы вернуть полный размер
        # 02.12 ошибка: книга режимов и «доля пробоя у сетки» перекладывают капитал между капсулами, а стоп-кран мерил
        # счёт капсулы от пика — перевод денег ИЗ сетки выглядел как просадка −5%, и сетка основного весь день
        # торговала вдвое меньшим размером при плюсе за сутки. Теперь пик и порог возврата двигаются вместе с переводом.
        self.cap: dict[str, float] = {}      # выданный капсуле капитал на прошлом срезе
        self.migrated = True
        self.load()

    # ---------- состояние ----------
    def load(self) -> None:
        if not self.folder:
            return
        try:
            d = json.loads((self.folder / "crane.json").read_text())
        except (OSError, ValueError):
            return
        self.peak = {k: float(v) for k, v in d.get("peak", {}).items()}
        self.level = {k: int(v) for k, v in d.get("level", {}).items()}
        self.until = {k: float(v) for k, v in d.get("until", {}).items()}
        self.warned = {k: int(v) for k, v in d.get("warned", {}).items()}
        self.need = {k: float(v) for k, v in d.get("need", {}).items()}
        self.cap = {k: float(v) for k, v in d.get("cap", {}).items()}
        self.migrated = "cap" in d

    def save(self) -> None:
        if not self.folder:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "crane.json").write_text(json.dumps(
            {"peak": self.peak, "level": self.level, "until": self.until, "warned": self.warned,
             "need": self.need, "cap": self.cap}, ensure_ascii=False))

    def _log(self, now: float, bot: str, dd: float, action: str) -> None:
        if not self.folder:
            return
        p = self.folder / "crane.csv"
        new = not p.exists()
        with p.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time_utc", "book", "bot", "dd", "action"])
            w.writerow([datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"), self.book, bot,
                        round(dd, 4), action])

    # ---------- для мозга ----------
    def _den(self, eng, b: str, peak: float) -> float:
        """База просадки. 04.12 выбор Станислава (карточка, Т-850): рукав учебного кошелька торгует от кошелька, а его
        бухгалтерский капитал — $16, поэтому −$1,4 давали «−8,6%» и ложный С1. Как у фондов (лимит пода от денег, которыми
        он торгует): база рукава — доля кошелька SCHOOL_CRANE_SHARE (1/8 ≈ $250 при кошельке $2 000), не меньше пика.
        Предохранитель всего кошелька −10% (toolkit) не меняется; у остальных капсул база — свой пик, как было."""
        try:
            from . import toolkit
            if self.book == "основной" and toolkit.is_school(b) and toolkit.on():
                share = float(os.getenv("SCHOOL_CRANE_SHARE", "0.125") or 0.125)
                return max(peak, (toolkit.base(b, eng.account, eng.prices) or 0.0) * share)
        except Exception:  # noqa: BLE001 — без кошелька база прежняя
            pass
        return peak

    def mult(self, bot: str) -> float:
        if mode(self.book) not in ("on", "half"):
            return 1.0
        return {1: 0.5, 3: 0.25}.get(self.level.get(bot, 0), 1.0)

    def exempt(self, eng, bot) -> bool:
        if self.book != "арена":
            return False
        from . import roster
        try:
            return roster.role(eng, bot, "арена") in EXEMPT_ROLES
        except Exception:  # noqa: BLE001
            return False

    # ---------- раз в срез ----------
    def tick(self, eng) -> list[str]:
        m = mode(self.book)
        if m == "off":
            return []
        now = float(eng.now or 0)
        p = eng.prices
        ev, changed = [], False
        tag = "🏟 " if self.book == "арена" else ""
        for bot in eng.bots:
            b = bot.name
            sl = eng.account.sleeves.get(b)
            if sl is None or self.exempt(eng, bot):
                continue
            eq = sl.equity(p)
            if eq <= 0:
                continue
            if sl.capital < DUST_USD and not any(getattr(x, "qty", 0) for x in sl.positions.values()):
                # 04.12 (Т-808, Т-811 С1): капсула без денег ($0,2 капитала) — «−100% от пика» на копейках, ложный С1.
                # Пик забываем: когда капсуле дадут капитал, просадка считается от него.
                if self.peak.pop(b, None) is not None:
                    changed = True
                self.cap.pop(b, None)
                continue
            prev = self.cap.get(b)
            if prev is None:
                self.cap[b] = sl.capital
                changed = True
                if (not self.migrated and self.book == "основной" and self.level.get(b, 0) == 1
                        and eq - sl.capital >= 0):
                    # первый запуск с учётом переводов: капсула в плюсе к выданному капиталу, а «просадка» была от
                    # перевода денег — снимаем ложное «вдвое»
                    self.peak[b], self.level[b] = eq, 0
                    self.need.pop(b, None)
                    self.warned.pop(b, None)
                    ev.append(f"{tag}✅ Риск-офис · стоп-кран: «{b}» — «вдвое» было от перевода капитала книгой "
                              "режимов, а не от убытка; размер снова полный")
                    self._log(now, b, 0.0, "снято: просадка от перевода капитала")
            elif abs(sl.capital - prev) > 0.01:
                delta = sl.capital - prev
                if b in self.peak:
                    self.peak[b] += delta
                if b in self.need:
                    self.need[b] += delta
                self.cap[b] = sl.capital
                changed = True
            lvl = self.level.get(b, 0)
            if lvl == 2:
                paused = b in eng.bot_paused
                if paused and self.book == "арена" and now >= self.until.get(b, 0) \
                        and str(eng.bot_paused.get(b, "")).startswith("стоп-кран"):
                    del eng.bot_paused[b]
                    paused = False
                    ev.append(f"{tag}🛡 Риск-офис · стоп-кран: «{b}» отсидела {COOL_D} дней — снова в работе, "
                              f"размер вдвое, пока не заработает +{RECOVER:.1%}")
                if paused:
                    continue
                # включили (сами по сроку или человек) — пик заново, размер вдвое, пока не заработает +2,5%
                self.peak[b], self.level[b], self.need[b] = eq, 1, eq * (1 + RECOVER)
                self._log(now, b, 0.0, "включена, размер вдвое")
                changed = True
                continue
            if b in eng.bot_paused:                       # на паузе по другой причине — пик не трогаем
                continue
            pv = ddbasis.peak_value(b, sl, p, bot)    # 05.12: у трендовых пик — закрытый капитал (ddbasis)
            if b not in self.peak:
                self.peak[b] = pv
                changed = True
            self.peak[b] = max(self.peak[b], pv)
            den = self._den(eng, b, self.peak[b])
            dd = (eq - self.peak[b]) / den
            if dd <= -CLOSE:
                if m == "on" and (_no_pause() or (self.book == "арена" and lvl != 3)):
                    # 05.12 правило 8 единой модели («пауз нет»): позиции закрыты (закон −7,5%), дальше четверть
                    # размера до +2,5% — на основном тоже, и второй удар не выключает капсулу, а снова закрывает
                    # арена — лаборатория: позиции закрыты, но капсула торгует четвертью размера, чтобы данные шли
                    bot.close_all(eng._ctx(), f"стоп-кран риск-офиса: −{CLOSE:.1%} от пика капсулы")
                    self.peak[b], self.level[b], self.need[b] = eq, 3, eq * (1 + RECOVER)
                    ev.append(f"{tag}🛡 Риск-офис · стоп-кран: «{b}» {dd:.1%} от своего пика (лимит −{CLOSE:.1%}). "
                              f"Позиции закрыты, дальше четверть размера до +{RECOVER:.1%}; второй удар — выключение "
                              f"на {COOL_D} дней. Разбор — в книгу инцидентов.")
                    self._log(now, b, dd, "закрыта, четверть размера")
                    changed = True
                elif m == "on":
                    bot.close_all(eng._ctx(), f"стоп-кран риск-офиса: −{CLOSE:.1%} от пика капсулы")
                    eng.bot_paused[b] = f"стоп-кран риск-офиса: {dd:.1%} от пика капсулы"
                    self.level[b], self.until[b] = 2, now + COOL_D * 86400
                    again = f"сама через {COOL_D} дней" if self.book == "арена" else "только человек: /resume_bot " + b
                    ev.append(f"{tag}🛡 Риск-офис · стоп-кран: «{b}» {dd:.1%} от своего пика (лимит −{CLOSE:.1%}). "
                              f"Позиции закрыты, капсула выключена. Включение — {again}. Разбор — в книгу инцидентов.")
                    self._log(now, b, dd, "закрыта и выключена")
                    changed = True
                elif self.warned.get(b, 0) < 2:
                    self.warned[b] = 2
                    self.level[b] = 1
                    ev.append(f"{tag}🛡 Риск-офис · стоп-кран: «{b}» {dd:.1%} от пика — по фондовому лимиту −{CLOSE:.1%} "
                              f"её пора закрыть. Сейчас режим «{m}»: закрытие только советую, решение за комитетом.")
                    self._log(now, b, dd, f"закрыть (режим {m}: только тревога)")
                    changed = True
            elif dd <= -HALF and lvl == 0:
                self.level[b], self.need[b] = 1, self.peak[b] - den * RECOVER
                act = "новые сделки вдвое" if m in ("on", "half") else "режим «watch»: только тревога"
                ev.append(f"{tag}🛡 Риск-офис · стоп-кран: «{b}» {dd:.1%} от своего пика (лимит −{HALF:.0%}) — {act}")
                self._log(now, b, dd, act)
                changed = True
            elif lvl == 3 and eq >= self.need.get(b, eq * 2):
                self.level[b], self.need[b] = 1, eq * (1 + RECOVER)
                ev.append(f"{tag}🛡 Риск-офис · стоп-кран: «{b}» заработала +{RECOVER:.1%} на четверти — теперь размер вдвое")
                self._log(now, b, dd, "размер вдвое")
                changed = True
            elif lvl == 1 and eq >= self.need.get(b, self.peak[b] - den * RECOVER):
                self.level[b] = 0
                self.warned.pop(b, None)
                ev.append(f"{tag}✅ Риск-офис · стоп-кран: «{b}» вернулась к пику ({dd:+.1%}) — размер снова полный")
                self._log(now, b, dd, "полный размер")
                changed = True
        if changed:
            self.save()
        return ev

    def text(self, eng) -> str:
        m = mode(self.book)
        rows = []
        for bot in eng.bots:
            b, lvl = bot.name, self.level.get(bot.name, 0)
            if lvl:
                sl = eng.account.sleeves.get(b)
                dd = ((sl.equity(eng.prices) - self.peak[b]) / self._den(eng, b, self.peak[b])
                      if sl and self.peak.get(b) else 0.0)
                rows.append(f"  {b}: {({1: 'размер вдвое', 2: 'выключена', 3: 'четверть размера'})[lvl]} ({dd:+.1%} от пика)")
        head = (f"🛡 Стоп-кран риск-офиса ({self.book}, режим «{m}»): −{HALF:.0%} от пика капсулы → вдвое, "
                f"−{CLOSE:.1%} → закрыть (основной: выключить до человека; арена: четверть, второй удар — выключить на {COOL_D} дней)")
        return head + ("\n" + "\n".join(rows) if rows else "\n  все капсулы в норме")
