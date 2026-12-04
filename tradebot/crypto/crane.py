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

HALF = 0.05        # −5% от пика капсулы → размер вдвое
CLOSE = 0.075      # −7,5% → закрыть и выключить
RECOVER = 0.025    # вернулась выше −2,5% от пика → снова полный размер
DUST_USD = float(os.getenv("CRANE_DUST_USD", "50"))   # капсула меньше $50 без позиций — не капсула, кран молчит
COOL_D = 7         # дней выключения
# 04.12 Станислав («мерить в R», карточка): рукав учебного кошелька меряется в R — риске одной своей сделки, как
# у подов Millennium/Citadel (лимит −5%/−7,5% при риске сделки 0,25–0,5% = 10–20 стопов до урезания) и проп-фирм
# (лимит дня 3–5R). Наша скорость: пересчёт после каждой сделки, ранний отсев по статистике вместо ожидания лимита,
# возврат размера через двойника полного размера за минуты, без таймерных пауз. Выключения нет: снимает конвейер.
ARM_HALF_R = 5.0   # −5R от пика → вдвое
ARM_CLOSE_R = 8.0  # −8R → закрыть позиции, дальше четверть размера (данные идут, деньги не горят)
ARM_BACK_R = 2.0   # двойник полного размера заработал +2R → шаг размера вверх (¼ → ½ → полный)
ARM_RISK = 0.005   # риск сделки рукава по умолчанию — 0,5% кошелька
EARLY_N = 8        # ранний отсев: не меньше 8 закрытых сделок…
EARLY_T = -2.0     # …и средний R статистически ниже нуля (t ≤ −2)
SHADOWS = ("1/8 кошелька", "весь кошелёк")   # тени спорных баз: считаются рядом, торговлю не трогают
MODES = ("on", "half", "watch", "off")
EXEMPT_ROLES = ("контроль v2", "тень v1")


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
        # рукава кошелька (мерка в R): двойник, итоги сделок в R, тени спорных баз
        self.tw: dict[str, float] = {}       # прибыль двойника полного размера с момента урезания, в R
        self.lastp: dict[str, float] = {}    # итог рукава (счёт − выданный капитал) на прошлом срезе
        self.rs: dict[str, list] = {}        # итоги последних закрытых сделок в R (полного размера)
        self.ncl: dict[str, int] = {}        # сколько сделок рукав закрыл к прошлому срезу
        self.creal: dict[str, float] = {}    # закрытый итог рукава к прошлому срезу
        self.shadow: dict[str, dict] = {k: {} for k in SHADOWS}   # уровень тени: 0 норма, 1 вдвое, 2 закрыть
        self.speak: dict[str, dict] = {k: {} for k in SHADOWS}    # пик тени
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
        self.tw = {k: float(v) for k, v in d.get("tw", {}).items()}
        self.lastp = {k: float(v) for k, v in d.get("lastp", {}).items()}
        self.rs = {k: [float(x) for x in v] for k, v in d.get("rs", {}).items()}
        self.ncl = {k: int(v) for k, v in d.get("ncl", {}).items()}
        self.creal = {k: float(v) for k, v in d.get("creal", {}).items()}
        for k in SHADOWS:
            self.shadow[k] = {b: int(v) for b, v in (d.get("shadow", {}).get(k) or {}).items()}
            self.speak[k] = {b: float(v) for b, v in (d.get("speak", {}).get(k) or {}).items()}
        self.migrated = "cap" in d

    def save(self) -> None:
        if not self.folder:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "crane.json").write_text(json.dumps(
            {"peak": self.peak, "level": self.level, "until": self.until, "warned": self.warned,
             "need": self.need, "cap": self.cap, "tw": self.tw, "lastp": self.lastp, "rs": self.rs,
             "ncl": self.ncl, "creal": self.creal, "shadow": self.shadow, "speak": self.speak}, ensure_ascii=False))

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
                return max(peak, toolkit.wallet(eng.account, eng.prices) * share)
        except Exception:  # noqa: BLE001 — без кошелька база прежняя
            pass
        return peak

    def arm_r(self, eng, bot) -> float | None:
        """R рукава учебного кошелька в $: риск одной его сделки (доля кошелька × множитель школы). None — не рукав."""
        b = getattr(bot, "name", bot)
        try:
            from . import toolkit
            if self.book != "основной" or not (toolkit.is_school(b) and toolkit.on()):
                return None
            base = toolkit.base(b, eng.account, eng.prices) or 0.0
        except Exception:  # noqa: BLE001
            return None
        obj = bot if hasattr(bot, "name") else next((x for x in eng.bots if x.name == b), None)
        risk = float(getattr(obj, "risk", 0) or ARM_RISK)
        if not 0 < risk <= 0.05:
            risk = ARM_RISK
        r = base * risk * float(getattr(obj, "risk_mult", 1) or 1)
        return r if r >= 1.0 else None

    def _early(self, b: str) -> tuple[bool, str]:
        rs = self.rs.get(b) or []
        n = len(rs)
        if n < EARLY_N:
            return False, ""
        mean = sum(rs) / n
        var = sum((x - mean) ** 2 for x in rs) / (n - 1)
        if var <= 0:
            return mean < 0, f"{n} сделок подряд в минус"
        t = mean / (var ** 0.5 / n ** 0.5)
        return (mean < 0 and t <= EARLY_T), f"{n} сделок, средний {mean:+.2f}R, t={t:.1f}"

    def _arm_tick(self, eng, bot, sl, eq: float, r: float, m: str, now: float, tag: str) -> tuple[list, bool]:
        """Рукав учебного кошелька: просадка в R от пика, ранний отсев, возврат через двойника полного размера."""
        b, ev = bot.name, []
        lvl = self.level.get(b, 0)
        if lvl == 2:                          # старое состояние «выключена» — у рукавов выключения нет
            lvl = self.level[b] = 3
            if str(eng.bot_paused.get(b, "")).startswith("стоп-кран"):
                eng.bot_paused.pop(b, None)
        # итоги закрытых сделок в R полного размера (для раннего отсева)
        n = sl.wins + sl.losses
        closed = sl.realized - sl.fees - sl.funding
        mlt = {1: 0.5, 3: 0.25}.get(lvl, 1.0)
        if b in self.ncl and n > self.ncl[b]:
            self.rs.setdefault(b, []).append(round((closed - self.creal.get(b, closed)) / r / mlt, 3))
            self.rs[b] = self.rs[b][-30:]
        self.ncl[b], self.creal[b] = n, closed
        # двойник полного размера: прибыль урезанного рукава, пересчитанная на полный размер
        pnl = eq - sl.capital
        if lvl:
            self.tw[b] = self.tw.get(b, 0.0) + (pnl - self.lastp.get(b, pnl)) / r / mlt
        self.lastp[b] = pnl
        self.peak[b] = max(self.peak.get(b, eq), eq)
        dd = (eq - self.peak[b]) / r
        act = m in ("on", "half")
        early, why = self._early(b) if lvl == 0 else (False, "")
        if dd <= -ARM_CLOSE_R:
            if act:
                bot.close_all(eng._ctx(), f"стоп-кран риск-офиса: рукав −{ARM_CLOSE_R:g}R от пика")
                self.peak[b], self.level[b], self.tw[b] = eq, 3, 0.0
                ev.append(f"{tag}🛡 Риск-офис · стоп-кран: рукав «{b}» {dd:+.1f}R от пика (лимит −{ARM_CLOSE_R:g}R, "
                          f"R ≈ ${r:.0f}). Позиции закрыты, дальше четверть размера; двойник полного размера +"
                          f"{ARM_BACK_R:g}R — шаг вверх. Снять рукав совсем — дело конвейера.")
                self._log(now, b, dd, "рукав: закрыт, четверть размера")
                return ev, True
            if self.warned.get(b, 0) < 2:
                self.warned[b] = 2
                ev.append(f"{tag}🛡 Риск-офис · стоп-кран: рукав «{b}» {dd:+.1f}R — пора закрыть (режим «{m}»)")
                return ev, True
            return ev, False
        if lvl == 0 and (dd <= -ARM_HALF_R or early):
            reason = f"{dd:+.1f}R от пика (лимит −{ARM_HALF_R:g}R)" if dd <= -ARM_HALF_R else f"ранний отсев: {why}"
            if act:
                self.level[b], self.tw[b] = 1, 0.0
                ev.append(f"{tag}🛡 Риск-офис · стоп-кран: рукав «{b}» {reason} — новые сделки вдвое; двойник "
                          f"полного размера +{ARM_BACK_R:g}R — снова полный")
                self._log(now, b, dd, "рукав: вдвое — " + reason)
                return ev, True
            if self.warned.get(b, 0) < 1:
                self.warned[b] = 1
                ev.append(f"{tag}🛡 Риск-офис · стоп-кран: рукав «{b}» {reason} (режим «{m}»: только тревога)")
                return ev, True
            return ev, False
        if lvl in (1, 3) and self.tw.get(b, 0.0) >= ARM_BACK_R:
            new = 1 if lvl == 3 else 0
            self.level[b], self.tw[b], self.peak[b] = new, 0.0, eq
            if new == 0:
                self.rs.pop(b, None)          # оценка заново: старые сделки уже отыграны
                self.warned.pop(b, None)
            ev.append(f"{tag}✅ Риск-офис · стоп-кран: рукав «{b}» — двойник полного размера заработал +"
                      f"{ARM_BACK_R:g}R, размер {'вдвое' if new else 'снова полный'}")
            self._log(now, b, dd, "рукав: " + ("вдвое" if new else "полный размер"))
            return ev, True
        return ev, False

    def _shadow_tick(self, eng, b: str, eq: float, now: float) -> bool:
        """Тени спорных баз крана рукава: что сделал бы кран с базой 1/8 кошелька и со всем кошельком (−5%/−7,5%).
        Торговлю не трогают; переходы — в crane.csv, сравнение — в /risk и на комитете."""
        try:
            from . import toolkit
            w = toolkit.base(b, eng.account, eng.prices) or 0.0
        except Exception:  # noqa: BLE001
            return False
        changed = False
        for k in SHADOWS:
            pk = self.speak[k][b] = max(self.speak[k].get(b, eq), eq)
            den = max(pk, w * 0.125) if k == SHADOWS[0] else max(pk, w)
            dd = (eq - pk) / den if den > 0 else 0.0
            old = self.shadow[k].get(b, 0)
            new = 2 if dd <= -CLOSE else 1 if dd <= -HALF else 0 if dd > -RECOVER else min(old, 1)
            if new == 2 and old != 2:
                self.speak[k][b] = eq                        # тень «закрыла» — пик заново, как у настоящего крана
            if new != old:
                self.shadow[k][b] = new
                self._log(now, b, dd, f"тень «{k}»: " + ("норма", "вдвое", "закрыть")[new])
                changed = True
        return changed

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
                for k in SHADOWS:
                    if b in self.speak[k]:
                        self.speak[k][b] += delta
                self.cap[b] = sl.capital
                changed = True
            r = self.arm_r(eng, bot)
            if r is not None:
                if b in eng.bot_paused and not str(eng.bot_paused.get(b, "")).startswith("стоп-кран"):
                    continue                              # на паузе по другой причине — мерки не трогаем
                e2, c2 = self._arm_tick(eng, bot, sl, eq, r, m, now, tag)
                ev += e2
                changed = self._shadow_tick(eng, b, eq, now) or c2 or changed
                continue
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
            if b not in self.peak:
                self.peak[b] = eq
                changed = True
            self.peak[b] = max(self.peak[b], eq)
            den = self._den(eng, b, self.peak[b])
            dd = (eq - self.peak[b]) / den
            if dd <= -CLOSE:
                if m == "on" and self.book == "арена" and lvl != 3:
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
            r = self.arm_r(eng, bot) if lvl else None
            if lvl and r:
                sl = eng.account.sleeves.get(b)
                dd = (sl.equity(eng.prices) - self.peak.get(b, 0)) / r if sl and self.peak.get(b) else 0.0
                rows.append(f"  {b}: {({1: 'размер вдвое', 3: 'четверть размера'}).get(lvl, 'урезан')} ({dd:+.1f}R от "
                            f"пика, двойник {self.tw.get(b, 0):+.1f}R из +{ARM_BACK_R:g}R)")
            elif lvl:
                sl = eng.account.sleeves.get(b)
                dd = ((sl.equity(eng.prices) - self.peak[b]) / self._den(eng, b, self.peak[b])
                      if sl and self.peak.get(b) else 0.0)
                rows.append(f"  {b}: {({1: 'размер вдвое', 2: 'выключена', 3: 'четверть размера'})[lvl]} ({dd:+.1%} от пика)")
        head = (f"🛡 Стоп-кран риск-офиса ({self.book}, режим «{m}»): −{HALF:.0%} от пика капсулы → вдвое, "
                f"−{CLOSE:.1%} → закрыть (основной: выключить до человека; арена: четверть, второй удар — выключить на {COOL_D} дней)")
        head += (f"\nРукава кошелька — в R (риск своей сделки): −{ARM_HALF_R:g}R вдвое, −{ARM_CLOSE_R:g}R закрыть → "
                 f"четверть, ранний отсев от {EARLY_N} сделок при t ≤ {EARLY_T:g}, двойник +{ARM_BACK_R:g}R — шаг вверх")
        sh = [f"{k}: " + (", ".join(f"{b} {('вдвое', 'закрыть')[v - 1]}" for b, v in self.shadow[k].items() if v) or "норма")
              for k in SHADOWS]
        head += "\nТени баз рукавов: " + "; ".join(sh)
        return head + ("\n" + "\n".join(rows) if rows else "\n  все капсулы в норме")
