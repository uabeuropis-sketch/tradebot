"""Минутный сторож запуска модели (04.12, Станислав: «первый час после запуска не отходи от модели, проверяй её
каждую минуту, пока готовность не дойдёт хотя бы до 75%»).

Как у фондов: новый портфель первые часы ведут «на коротком поводке» — риск-менеджер смотрит каждую минуту, любое
отклонение сразу к людям. У нас человек — Центр (Claude): сторож не звонит в группу, он ставит вызов Центра.

Окно: с LAUNCH_WATCH_FROM (ISO UTC, по умолчанию 04.12 06:00 UTC = 01:00 NY) минимум LAUNCH_WATCH_MIN_H (3 ч: 01:00–04:00 NY, уточнение Станислава 04.12),
дальше — пока балл готовности (scripts/readiness.py по папке состояния, раз в 10 мин) ниже LAUNCH_WATCH_SCORE (75),
но не дольше LAUNCH_WATCH_MAX_H (24 ч). LAUNCH_WATCH=off — выключить.

Каждую минуту по основному счёту:
  * загрузка двумя цифрами — доллары в сделках (gross1) и доля риск-бюджета (risk_use); после разгона
    (LAUNCH_WATCH_RAMP_MIN, 15 мин) доллары ниже LAUNCH_WATCH_UTIL (0,65) — отклонение;
  * итог за 30 мин хуже −LAUNCH_WATCH_PNL30 (0,75%) капитала — отклонение;
  * позиция без стопа (пункт самочекапа «без стоп») — отклонение сразу;
  * мозг отклонил ≥ LAUNCH_WATCH_REJ (80%) заявок за последние 30 мин (не меньше 5 заявок), а риск-бюджет
    свободен (< LAUNCH_WATCH_RISK_FULL, 80%) — отклонение; при полном бюджете отказы «нет места» законны;
  * ошибки служб (дежурный: открытые проблемы) — отклонение.
Отклонение → строка вызова надзора «🚀 сторож запуска: …» (красный уровень oversight.severity: будит Центра сразу).
Та же беда, пока держится, — один вызов (надзор не перезванивает). Снимок каждую минуту — launch_watch.json.
Торговлю сторож не меняет.
После первых ANNOUNCE_AFTER (10) минутных проверок окна — одно сообщение в Telegram «версия запущена» с итогом
этих проверок (просьба Станислава 04.12 00:55 NY); отметка в launch_watch.json (announced), повтора нет.
"""
from __future__ import annotations

import importlib.util
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

PREFIX = "🚀 сторож запуска"
FILE = "launch_watch.json"
ANNOUNCE_AFTER = 10


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _ts(s: str) -> float | None:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def start_ts() -> float | None:
    return _ts(os.getenv("LAUNCH_WATCH_FROM", "2026-12-04T06:00:00+00:00"))


def active(now: float, score: float | None) -> bool:
    """Окно сторожа: ≥ MIN_H от старта, дальше пока балл < SCORE, но не дольше MAX_H."""
    if os.getenv("LAUNCH_WATCH", "on").strip().lower() in ("off", "no", "0"):
        return False
    t0 = start_ts()
    if t0 is None or now < t0:
        return False
    age_h = (now - t0) / 3600
    if age_h < _f("LAUNCH_WATCH_MIN_H", 3):
        return True
    if age_h >= _f("LAUNCH_WATCH_MAX_H", 24):
        return False
    return score is None or score < _f("LAUNCH_WATCH_SCORE", 75)


def _main_use(g1, ru):
    """Главная цифра загрузки: доля риск-бюджета (UTIL_MEASURE=risk), иначе доллары в сделках."""
    from .utilization import measure
    if measure() == "risk" and ru is not None:
        return ru                         # 05.12 карточка Станислава: одна норма — риск-бюджет, доллары справочно
    return g1


def _two(g1, ru) -> str:
    parts = []
    if ru is not None:
        parts.append(f"риск-бюджет занят на {ru:.0%}")
    if g1 is not None:
        parts.append(f"в сделках {g1:.0%} денег")
    return ", ".join(parts) or "нет данных"


def deviations(s: dict, now: float) -> list[str]:
    """Чистая проверка снимка → список отклонений (пусто — всё в норме)."""
    out = []
    t0 = start_ts() or now
    g1, ru = s.get("gross1"), s.get("risk_use")
    # 04.12 06:26 UTC решение Станислава: загрузка = доля ИСПОЛЬЗОВАННОГО риск-бюджета (как у фондов); доллары — вторая цифра
    main = _main_use(g1, ru)
    if main is not None and now - t0 >= _f("LAUNCH_WATCH_RAMP_MIN", 15) * 60 and main < _f("LAUNCH_WATCH_UTIL", 0.65):
        out.append(f"загрузка: {_two(g1, ru)} (норма запуска ≥ {_f('LAUNCH_WATCH_UTIL', 0.65):.0%} риск-бюджета)"
                   # 04.12 (вызовы №578–580 каждую минуту): причины — после «. Главные причины отказов:», их надзор
                   # не берёт в ключ беды (oversight._key), иначе каждая новая причина — новый вызов
                   + (f". Главные причины отказов: {s['why']}" if s.get("why") else ""))
    p30, eq = s.get("pnl_30m"), s.get("equity")
    if p30 is not None and eq and p30 < -_f("LAUNCH_WATCH_PNL30", 0.0075) * eq:
        out.append(f"итог за 30 мин ${p30:+,.0f} ({p30 / eq:+.2%} капитала)")
    if s.get("no_stop"):
        out.append(f"позиция без стопа: {s['no_stop']}")
    asked, rej = s.get("asked_30m", 0), s.get("rejected_30m", 0)
    # 04.12 (вызов №574: 164 из 194 при риск-бюджете 95%): риск-бюджет полон — отказы «нет места» законны, не отклонение
    if asked >= 5 and rej / asked >= _f("LAUNCH_WATCH_REJ", 0.8) and (ru is None or ru < _f("LAUNCH_WATCH_RISK_FULL", 0.8)):
        out.append(f"мозг отклонил {rej} из {asked} заявок за 30 мин")
    if s.get("errors"):
        out.append("сбои служб: " + "; ".join(s["errors"][:3]))
    return out


def _readiness(state_dir: Path) -> float | None:
    p = Path(__file__).resolve().parents[2] / "scripts" / "readiness.py"
    try:
        spec = importlib.util.spec_from_file_location("_readiness_lw", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return float(mod.score(mod.read_dir(Path(state_dir)))["total"])
    except Exception:  # noqa: BLE001 — нет балла, сторож работает по окну
        return None


class LaunchWatch:
    def __init__(self, state_dir: Path | None):
        self.dir = Path(state_dir) if state_dir else None
        self.last = 0.0
        self.score: float | None = None
        self.score_t = 0.0
        self.calls: list[tuple] = []
        self.born = time.time()             # 04.12 (вызов №593): первые минуты после перезапуска загрузка = 0%
        self.checks: list[dict] = []        # проверки окна до объявления о запуске
        self.announced = self._announced()
        self.announce: str | None = None    # текст для Telegram; забирает pop_announce()

    def _announced(self) -> bool:
        if self.dir is None:
            return False
        try:
            return bool(json.loads((self.dir / FILE).read_text()).get("announced"))
        except (OSError, ValueError):
            return False

    def pop_announce(self) -> str | None:
        t, self.announce = self.announce, None
        return t

    def _launch_text(self, s: dict) -> str:
        try:
            from .ops import MARK
            ver = "Версия " + (MARK.read_text().strip()[:8] if MARK.exists() else "поставлена вручную") + "."
        except Exception:  # noqa: BLE001
            ver = "Версия: нет данных."
        bad = [c for c in self.checks if c["devs"]]
        eq = s.get("equity")
        g = s.get("gross1")
        rows = [f"🚀 Новая версия модели запущена. {ver}",
                f"Проверок сторожа: {len(self.checks)}, без отклонений {len(self.checks) - len(bad)}.",
                f"Счёт ${eq:,.0f}" if isinstance(eq, (int, float)) else "Счёт: нет данных",
                (f"Загрузка: {_two(g, s.get('risk_use'))} (цель — 100% риск-бюджета)"
                 if isinstance(g, (int, float)) else "Загрузка: нет данных"),
                f"Заявок за 30 мин {s.get('asked_30m', 0)}, отклонено {s.get('rejected_30m', 0)}."]
        if bad:
            rows.append("Отклонения (Центр уже вызван и чинит): " + "; ".join(sorted({d for c in bad for d in c['devs']}))[:400])
        else:
            rows.append("Отклонений нет, сторож дальше смотрит каждую минуту.")
        return "\n".join(rows)

    def _score(self) -> None:
        sc = _readiness(self.dir)
        if sc is not None:
            self.score = sc

    def snapshot(self, eng, now: float, pulse=None) -> dict:
        s: dict = {"t": now}
        try:
            from . import utilization
            u = utilization.snapshot(eng, None)
            s.update(gross1=u.get("gross1"), risk_use=u.get("risk_use"), why="; ".join(u.get("why", [])[:3]))
        except Exception:  # noqa: BLE001
            pass
        try:
            s["equity"] = float(eng.account.equity(eng.prices or {}))
        except Exception:  # noqa: BLE001
            pass
        if pulse is not None:
            s["pnl_30m"] = pulse.pnl(now, 30)
        try:                                           # золотое правило: стоп у каждой позиции (свой или золотой)
            from . import center_pack
            bad = [f"{p['name']} {p['coin']} {p['side']} ${p['usd']:,.0f}" for p in center_pack.positions(eng)
                   if p.get("stop") is None]
            if bad:
                s["no_stop"] = ", ".join(bad[:3])
        except Exception:  # noqa: BLE001
            pass
        asked = rej = lawful = 0
        from .oversight import starve_level      # 05.12 методичка тревог: один список законных отказов на весь надзор
        for d in list(getattr(getattr(eng, "brain", None), "recent", []) or [])[-400:]:
            try:
                t = _ts(d[0]) if isinstance(d, (list, tuple)) else _ts(d.get("time_utc", ""))
                v = d[6] if isinstance(d, (list, tuple)) else d.get("verdict")
                why = str(d[7] if isinstance(d, (list, tuple)) else d.get("why", ""))
            except (IndexError, AttributeError):
                continue
            if t is None or now - t > 1800 or v == "выход":
                continue
            asked += 1
            if v == "отклонено":
                rej += 1
                lawful += starve_level(why) == "watch"
        # 05.12 (вызов №625 «отклонил 200 из 200» — все «шок у BTC»/«кошелёк не дублирует ядро»): законный отказ —
        # справка, а не отклонение запуска; сторож судит только незаконные отказы, как Т5 пульса и надзор.
        s.update(asked_30m=asked, rejected_30m=rej - lawful, lawful_30m=lawful)
        wd = getattr(eng, "watchdog", None)
        # 04.12 (вызов №575): «скачок больше 30% за час» у монет разведки (BLESS, EVAA…) — проверка свечи, не сбой службы
        s["errors"] = [str(x)[:120] for x in (getattr(wd, "open", {}) or {}).values() if "скачок" not in str(x)]
        return s

    def step(self, eng, now: float | None = None, pulse=None) -> list[tuple]:
        """Раз в минуту. Возвращает пункты надзора [(уровень, книга, текст)] — их же держит в self.calls."""
        now = now or time.time()
        if now - self.last < 55:
            return self.calls
        self.last = now
        if self.dir is not None and now - self.score_t >= 600:
            self.score_t = now                   # балл — отдельным потоком: торговый цикл не ждёт чтения файлов
            threading.Thread(target=self._score, daemon=True).start()
        if not active(now, self.score):
            self.calls = []
            return []
        s = self.snapshot(eng, now, pulse)
        devs = deviations(s, now)
        if time.time() - self.born < _f("LAUNCH_WATCH_WARM_S", 300):
            # 04.12 (вызов №593 «риск-бюджет 0%, в сделках 0%» в 06:56 UTC): процесс только что перезапущен установкой,
            # счёт ещё не поднял позиции и цены — загрузку не судим первые 5 мин
            devs = [d for d in devs if not d.startswith("загрузка")]
        # повтор той же беды надзор сам не перезванивает (ключ без чисел, oversight._update)
        calls = [("call", "основной", f"{PREFIX}: {d}") for d in devs]
        self.calls = calls
        if not self.announced:
            self.checks.append({"t": now, "devs": devs})
            if len(self.checks) >= ANNOUNCE_AFTER:
                self.announce = self._launch_text(s)
                self.announced = True
        if self.dir is not None:
            try:
                (self.dir / FILE).write_text(json.dumps(
                    {"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                     "score": self.score, "snapshot": s, "deviations": devs, "announced": self.announced}, ensure_ascii=False, default=str))
            except OSError:
                pass
        return calls
