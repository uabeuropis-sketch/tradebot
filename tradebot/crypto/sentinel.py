"""Сторож и стоп-дублёр (просьба Станислава 30.11.2026, пункты 1 и 2).

Зачем. Стопы живут в коде ботов: если процесс бота завис или упал, позиции остаются без защиты.
На настоящей бирже стоп стоит у самой биржи. На бумаге его роль играет отдельный процесс-сторож
(scripts/sentinel.py, таймер systemd раз в минуту), который не зависит от процесса ботов.

Как работает:
1. Движок при каждом сохранении пишет guard.json: время, открытые позиции и уровень стопа каждой.
   Уровень берётся у самого бота (Bot.guard_stop): сторож ничего не придумывает, он только дублирует.
2. Сторож раз в минуту смотрит, свеж ли guard.json. Свежий — всё в порядке.
3. Если файл не обновлялся дольше STALE_S (3 минуты), бот считается зависшим: в группу уходит тревога,
   сторож сам берёт минутные свечи Coinbase и проверяет, не пробила ли цена стоп. Пробила — пишет
   «исполнение» в guard_fills.json по цене стопа (или хуже, если свеча открылась за ним) и сообщает в группу.
4. Когда движок оживает (после перезапуска или сам), он закрывает эти позиции по цене сторожа, если позиция
   та же самая. Если бот успел закрыть её сам, запись сторожа просто отбрасывается.
5. Раз в 5 минут сторож отправляет «пульс» в ветку heartbeat репозитория. Если пульса нет 15+ минут,
   GitHub Action (.github/workflows/heartbeat.yml) открывает задачу «сервер не отвечает» — это внешний сторож
   на случай, когда выключен весь сервер и сказать об этом изнутри некому.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

STALE_S = int(os.getenv("SENTINEL_STALE_S", "180"))   # 02.12 (В-11): было 300
GUARD = "guard.json"
FILLS = "guard_fills.json"


# ---------- сторона движка ----------
def snapshot(eng) -> dict:
    pos = []
    for b in eng.bots:
        sl = eng.account.sleeves.get(b.name)
        if not sl:
            continue
        for c, p in sl.positions.items():
            if not p.qty:
                continue
            try:                                   # 01.12: ближайший из стопа бота и золотого стопа мозга —
                from .pilot import protective_stop     # у сторожа нет позиций без стопа
                stop = protective_stop(eng, b, c, p.qty, p.avg)[0]
            except Exception:  # noqa: BLE001 — сбой одного бота не мешает остальным
                stop = None
            pos.append({"bot": b.name, "coin": c, "qty": p.qty, "avg": p.avg,
                        "stop": round(float(stop), 10) if stop else None})
    return {"wall": time.time(), "now": int(eng.now or 0), "positions": pos}


PROGRESS = "progress.json"
PROGRESS_FRESH_S = 120                     # файл хода старше — поток записи мёртв, значит и процесс


def write_progress(state_dir, engines) -> None:
    """03.12: ход цикла отдельно от пульса. Поток пишет раз в 20 с время свечи каждого счёта: при догоне после простоя
    проход длится минуты, пульс стоит, а время свечи идёт вперёд — это не зависание, перезапуск начал бы догон заново."""
    try:
        vals = [int(getattr(e, "now", 0) or 0) for e in engines if e is not None]
        (Path(state_dir) / PROGRESS).write_text(json.dumps({"wall": time.time(), "bar": sum(vals)}))
    except (OSError, TypeError, ValueError):
        pass


def progressing(state_dir: Path, now: float, memo: dict) -> bool:
    """True — время свечи сдвигалось за последние RESTART_AFTER_S секунд (цикл догоняет, а не висит)."""
    try:
        p = json.loads((Path(state_dir) / PROGRESS).read_text())
    except (OSError, ValueError):
        return False
    if now - float(p.get("wall", 0)) > PROGRESS_FRESH_S:
        return False
    bar = int(p.get("bar", 0))
    last = memo.get("prog")
    if not last:                                  # первое наблюдение — сравнить не с чем
        memo["prog"] = [bar, now]
        return False
    if last[0] != bar:
        last = [bar, now]
    memo["prog"] = last
    return now - last[1] < RESTART_AFTER_S


def write_snapshot(eng) -> None:
    d = Path(eng.cfg.state_dir)
    try:
        tmp = d / (GUARD + ".tmp")
        tmp.write_text(json.dumps(snapshot(eng)))
        tmp.replace(d / GUARD)
    except OSError as e:
        print(f"guard write failed: {e}", flush=True)


def apply_fills(eng) -> list[str]:
    """Закрыть позиции, по которым сторож отработал стоп, пока бот не отвечал. Возвращает сообщения."""
    f = Path(eng.cfg.state_dir) / FILLS
    if not f.exists():
        return []
    try:
        fills = json.loads(f.read_text())
    except (OSError, ValueError):
        fills = []
    out = []
    for x in fills:
        sl = eng.account.sleeves.get(x["bot"])
        p = sl.pos(x["coin"]) if sl else None
        if not p or not p.qty or abs(p.qty - x["qty"]) > 1e-9 * max(1.0, abs(x["qty"])):
            out.append(f"🛡 Стоп-дублёр: {x['bot']} {x['coin']} — бот закрыл позицию сам, запись сторожа отброшена")
            continue
        eng.account.close(x["bot"], x["coin"], float(x["price"]),
                          f"стоп-дублёр: бот не отвечал, стоп {float(x['stop']):.6g} сработал в {x['time_utc']}")
        bot = next((b for b in eng.bots if b.name == x["bot"]), None)
        if bot is not None and isinstance(getattr(bot, "st", None), dict):
            keep = {k: v for k, v in bot.st.get(x["coin"], {}).items() if k in ("cool_until", "day", "losses")}
            bot.st[x["coin"]] = keep
        out.append(f"🛡 Стоп-дублёр: {eng.names.get(x['bot'], x['bot'])} {x['coin']} закрыт по {float(x['price']):.6g} "
                   f"(стоп сработал, пока бот не отвечал)")
    try:
        f.rename(f.with_suffix(f".done-{int(time.time())}.json"))
    except OSError:
        f.unlink(missing_ok=True)
    return out


# ---------- сторона сторожа ----------
def crossed(stop: float, qty: float, bars) -> tuple[float, int] | None:
    """Первая минутная свеча, пробившая стоп: (цена исполнения, время). Как у ботов: по стопу или хуже по открытию."""
    for b in bars:
        if qty > 0 and b.low <= stop:
            return min(stop, b.open), b.t
        if qty < 0 and b.high >= stop:
            return max(stop, b.open), b.t
    return None


def check(state_dir: Path, mkt, now: float | None = None) -> dict:
    """Одна проверка одной папки состояния. {'age': сек, 'stale': bool, 'fills': [новые], 'naked': [без стопа]}."""
    from datetime import datetime, timezone
    now = now or time.time()
    d = Path(state_dir)
    try:
        g = json.loads((d / GUARD).read_text())
    except (OSError, ValueError):
        return {"age": None, "stale": False, "fills": [], "naked": []}
    age = now - g.get("wall", now)
    res = {"age": age, "stale": age > STALE_S, "fills": [], "naked": []}
    if not res["stale"]:
        return res
    try:
        done = json.loads((d / FILLS).read_text())
    except (OSError, ValueError):
        done = []
    seen = {(x["bot"], x["coin"]) for x in done}
    since = max(int(g["wall"]), int(now) - 86400)  # не больше суток назад: лимит запросов к бирже
    since -= since % 60
    cache: dict[str, list] = {}
    for p in g.get("positions", []):
        if (p["bot"], p["coin"]) in seen:
            continue
        if not p.get("stop"):
            res["naked"].append(f"{p['bot']} {p['coin']}")
            continue
        c = p["coin"]
        if c not in cache:
            try:
                cache[c] = mkt.candles(c, 60, since, int(now) - int(now) % 60)
            except Exception:  # noqa: BLE001 — нет сети: проверим на следующей минуте
                cache[c] = []
        hit = crossed(float(p["stop"]), float(p["qty"]), cache[c])
        if hit:
            px, t = hit
            x = {**p, "price": px, "time_utc": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
            done.append(x)
            res["fills"].append(x)
    if res["fills"]:
        tmp = d / (FILLS + ".tmp")
        tmp.write_text(json.dumps(done, ensure_ascii=False))
        tmp.replace(d / FILLS)
    return res


def service_alive(name: str = "tradebot-crypto") -> bool | None:
    import subprocess
    try:
        r = subprocess.run(["/usr/bin/systemctl", "is-active", name], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return None


RESTART_AFTER_S = int(os.getenv("SENTINEL_RESTART_S", "240"))   # завис дольше — перезапустить службу (03.12: было 600)
START_GRACE_S = int(os.getenv("SENTINEL_START_GRACE_S", "900"))  # 02.12: первые 15 мин после старта не трогаем:
#   на 1 ГБ запуск (история свечей арены) идёт долго, и перезапуск по «тишине» уходил в петлю 13:26–13:58


def service_uptime(name: str = "tradebot-crypto") -> float | None:
    """Сколько секунд работает текущий процесс службы (None — не узнать)."""
    import subprocess
    try:
        r = subprocess.run(["/usr/bin/systemctl", "show", "-p", "ExecMainStartTimestampMonotonic", "--value", name],
                           capture_output=True, text=True, timeout=10)
        us = int(r.stdout.strip() or 0)
        return time.monotonic() - us / 1e6 if us > 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
RESTART_EVERY_S = 600                                           # не чаще раза в 10 минут (02.12: было 30)


def restart_service(name: str = "tradebot-crypto") -> bool:
    import subprocess
    try:
        r = subprocess.run(["sudo", "-n", "/usr/bin/systemctl", "restart", name], capture_output=True, text=True,
                           timeout=120)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def dump_stacks(name: str = "tradebot-crypto") -> bool:
    """03.12: снимок «где стоит каждый поток» зависшего процесса ботов в журнал службы (faulthandler по SIGUSR1,
    его включает scripts/run_crypto.py). Без этого зависания 02.12 (22:00, 23:20 UTC) нечем было разобрать."""
    import signal
    import subprocess
    try:
        r = subprocess.run(["/usr/bin/systemctl", "show", "-p", "MainPID", "--value", name],
                           capture_output=True, text=True, timeout=10)
        pid = int(r.stdout.strip() or 0)
        if pid > 0:
            os.kill(pid, signal.SIGUSR1)
            return True
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return False


CRASH_N = int(os.getenv("SENTINEL_CRASH_N", "3"))         # перезапусков службы за CRASH_WIN_S — уже «падает по кругу»
CRASH_WIN_S = int(os.getenv("SENTINEL_CRASH_WIN_S", "900"))


def service_restarts(name: str = "tradebot-crypto") -> tuple[int | None, str]:
    """Сколько раз systemd перезапускал службу (NRestarts) и почему она упала последний раз (Result)."""
    try:
        r = subprocess.run(["/usr/bin/systemctl", "show", name, "-p", "NRestarts", "-p", "Result"],
                           capture_output=True, text=True, timeout=10)
        kv = dict(x.split("=", 1) for x in r.stdout.splitlines() if "=" in x)
        return int(kv.get("NRestarts", "")), kv.get("Result", "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, ""


def crashloop(state_dir: Path, now: float, probe=service_restarts) -> str | None:
    """03.12 (ошибка): служба 45 мин падала по памяти каждые 90 с, а сторож молчал — между падениями пульс свежий.
    Теперь: CRASH_N и больше перезапусков за CRASH_WIN_S → тревога С1 (не чаще раза в час), с причиной от systemd."""
    n, why = probe()
    if n is None:
        return None
    f = state_dir / "sentinel_restarts.json"
    try:
        mem = json.loads(f.read_text())
    except (OSError, ValueError):
        mem = {}
    pts = [p for p in mem.get("pts", []) if now - p[0] <= CRASH_WIN_S] + [[now, n]]
    mem["pts"] = pts
    grew = n - min(p[1] for p in pts) if pts else 0
    out = None
    if grew >= CRASH_N and now - mem.get("alert_at", 0) >= 3600:
        mem["alert_at"] = now
        reason = {"oom-kill": "не хватает памяти (OOM)", "exit-code": "падает с ошибкой",
                  "signal": "убита сигналом"}.get(why, why or "причина неизвестна")
        out = (f"🚨 Сторож: сбой — служба ботов падает по кругу: {grew} перезапусков за {CRASH_WIN_S // 60} мин, "
               f"причина: {reason}. Торговля фактически стоит, стопы держу сам. Нужен Центр.")
    try:
        f.write_text(json.dumps(mem))
    except OSError:
        pass
    return out


INCIDENTS = "incidents.jsonl"      # 03.12: события сторожа с диагнозом — мозгу (run_brain читает) и Центру
BRAIN_QUIET_S = 600                # мозг-процесс молчит дольше — он тоже не видит аварию, тревога Центру

PLAYBOOK = {   # диагноз → что делает сторож (готовый сценарий, без самодеятельности)
    "oom": "памяти не хватает: не перезапускаю (systemd поднимает сам, мой перезапуск ничего не даст), "
           "стопы держу сам; нужна починка причины — Центр",
    "crash": "служба падает с ошибкой: не перезапускаю поверх systemd, стопы держу сам; нужен Центр",
    "down": "служба остановлена: поднимаю сразу",
    "starting": "служба только что запущена и грузит историю: жду до 15 мин, не трогаю",
    "catchup": "цикл догоняет пропущенные минуты (время свечи идёт): жду, не перезапускаю",
    "hung": "цикл стоит, время свечи не двигается: снимок потоков в журнал и перезапуск",
}


def diagnose(age: float, alive, prog: bool, uptime, why: str = "") -> str:
    """03.12 (Станислав: «дать сторожу больше ума»): сначала диагноз, потом действие по PLAYBOOK.
    why — последняя причина падения от systemd (Result)."""
    if why == "oom-kill":
        return "oom"
    if alive is False:
        return "crash" if why in ("exit-code", "signal", "core-dump") else "down"
    if prog:
        return "catchup"
    if uptime is not None and uptime < START_GRACE_S:
        return "starting"
    return "hung"


def brain_quiet(state_dir: Path, now: float) -> float | None:
    """Сколько секунд молчит мозг-процесс (None — его нет или не узнать)."""
    try:
        from . import brainproc
        if not brainproc.enabled():
            return None
        ls = brainproc.lease(state_dir)
        return now - float(ls["t"]) if ls.get("t") else None
    except Exception:  # noqa: BLE001
        return None


def record_incident(state_dir: Path, now: float, code: str, age: float, text: str) -> None:
    """Событие с диагнозом — в incidents.jsonl (мозг читает раз в 30 с, пишет в книгу опыта)."""
    try:
        f = Path(state_dir) / INCIDENTS
        old = f.read_text().splitlines()[-199:] if f.exists() else []
        row = json.dumps({"t": now, "diag": code, "age": round(age), "action": PLAYBOOK.get(code, ""),
                          "text": text}, ensure_ascii=False)
        f.write_text("\n".join(old + [row]) + "\n")
    except OSError:
        pass


def read_incidents(state_dir: Path, since: float) -> list[dict]:
    try:
        rows = [json.loads(x) for x in (Path(state_dir) / INCIDENTS).read_text().splitlines() if x.strip()]
    except (OSError, ValueError):
        return []
    return [r for r in rows if float(r.get("t", 0)) > since]


def run_once(state_dir: Path, mkt, send, now: float | None = None, restart=restart_service,
             dump=dump_stacks, restarts_probe=service_restarts) -> list[str]:
    """Проверка основного портфеля и арены, тревоги один раз на случай простоя. Возвращает отправленное.
    Основной портфель и арена живут в одном процессе, поэтому «завис» решаем по основному: если он свежий,
    а файл арены старый, значит арену выключили, и тревоги нет."""
    now = now or time.time()
    memo_f = Path(state_dir) / "sentinel.json"
    try:
        memo = json.loads(memo_f.read_text())
    except (OSError, ValueError):
        memo = {}
    msgs = []
    moving = progressing(Path(state_dir), now, memo)      # память хода ведём всегда, чтобы при простое было с чем сравнить
    main = check(Path(state_dir), mkt, now)
    results = [("основной", main)]
    from . import arenaproc
    if main["stale"] or arenaproc.enabled():     # 03.12: арена отдельной службой может встать сама по себе
        results.append(("арена", check(Path(state_dir) / "arena", mkt, now)))
    for label, r in results:
        for x in r["fills"]:
            msgs.append(f"🛡 Стоп-дублёр ({label}): {x['bot']} {x['coin']} — цена пробила стоп {float(x['stop']):.6g}, "
                        f"позиция будет закрыта по {float(x['price']):.6g}, как только бот оживёт")
        if r["stale"] and r["naked"] and not memo.get(f"naked_{label}"):
            memo[f"naked_{label}"] = True
            msgs.append(f"⚠️ Сторож ({label}): у этих позиций своего стопа нет (так устроены лесенка и сетка), "
                        f"их сторож не закроет: {', '.join(r['naked'][:10])}")
    age = main["age"] or 0.0
    if main["stale"]:
        if not memo.get("down_since"):
            memo["down_since"] = now - age
            alive = service_alive()
            memo["svc_down"] = alive is False
            if alive:
                dump()                                   # 03.12: где именно стоит цикл — в журнал службы
            msgs.insert(0, f"🚨 Сторож: боты не отвечают {age / 60:.0f} мин"
                           + (" (служба остановлена)" if alive is False else " (служба работает, цикл завис)" if alive else "")
                           + ". Стопы открытых позиций держу сам по ценам Coinbase.")
        else:
            memo["svc_down"] = service_alive() is False
        # 03.12: сначала диагноз, потом действие по PLAYBOOK (раньше догон и OOM принимали за зависание)
        prog = not memo.get("svc_down") and moving
        up = None if memo.get("svc_down") or prog else service_uptime()
        try:
            why = restarts_probe()[1]
        except Exception:  # noqa: BLE001
            why = ""
        code = diagnose(age, False if memo.get("svc_down") else True, prog, up, why)
        if memo.get("diag") != code:
            memo["diag"] = code
            bq = brain_quiet(Path(state_dir), now)
            line = f"🩺 Сторож: диагноз — {code}: {PLAYBOOK[code]}."
            if bq is not None and bq >= BRAIN_QUIET_S:
                line += f" Мозг-процесс тоже молчит {bq / 60:.0f} мин — аварию видит только Центр."
            msgs.append(line)
            record_incident(Path(state_dir), now, code, age, line)
        act = code == "down" or (code == "hung" and age >= RESTART_AFTER_S)
        if act and now - memo.get("restart_at", 0) >= RESTART_EVERY_S:
            memo["restart_at"] = now
            if code == "hung":
                dump()                                   # второй снимок перед перезапуском: стоит ли там же
            ok = restart()
            msgs.append("🔄 Сторож: перезапускаю службу ботов" + ("" if ok else " — не получилось, нужен человек"))
            record_incident(Path(state_dir), now, "restart", age, msgs[-1])
    elif memo.get("down_since"):
        msgs.append(f"✅ Сторож: боты снова работают, простой {(now - memo['down_since']) / 60:.0f} мин"
                    + (f" (диагноз был: {memo['diag']})" if memo.get("diag") else "") + ".")
        record_incident(Path(state_dir), now, "ok", 0.0, msgs[-1])
        memo = {"prog": memo.get("prog")}
    try:
        memo_f.write_text(json.dumps(memo))
    except OSError:
        pass
    try:
        cl = crashloop(Path(state_dir), now)
    except Exception as e:  # noqa: BLE001 — проверка перезапусков не должна мешать стоп-дублёру
        cl = None
        print(f"crashloop check error: {type(e).__name__}: {e}", flush=True)
    if cl:
        msgs.append(cl)
    for m in msgs:
        send(m)
    return msgs


BRAIN_HANG_S = int(os.getenv("SENTINEL_BRAIN_HANG_S", "900"))   # 03.12: мозг-процесс молчит дольше — убить, systemd поднимет


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:                     # чужой процесс с тем же номером — не наш мозг
        return False
    except OSError:
        return False


def brain_check(state_dir: Path, now: float | None = None, kill=None) -> list[str]:
    """03.12 (brainproc.py): мозг-процесс завис — убить SIGKILL (та же учётная запись bot), Restart=always поднимет
    его заново. Боты в это время торгуют в прежних рамках. Пульса нет вовсе (служба не поставлена) — молчим."""
    import signal

    from . import brainproc
    now = now or time.time()
    if not brainproc.enabled():
        return []
    ls = brainproc.lease(state_dir)
    if not ls.get("t") or not ls.get("pid"):
        return []
    age = now - float(ls["t"])
    memo_f = Path(state_dir) / "sentinel_brain.json"
    try:
        memo = json.loads(memo_f.read_text())
    except (OSError, ValueError):
        memo = {}
    msgs = []
    pid = int(ls["pid"])
    if age >= BRAIN_HANG_S and memo.get("killed") != [pid, ls["t"]] and _pid_alive(pid):
        try:
            (kill or os.kill)(pid, signal.SIGKILL)
            ok = True
        except OSError:
            ok = False
        memo["killed"] = [pid, ls["t"]]
        msgs.append(f"🧠 Сторож: мозг-процесс завис на шаге «{ls.get('step', '?')}» ({age / 60:.0f} мин) — "
                    + ("перезапускаю его. " if ok else "убить не получилось, нужен человек. ")
                    + "Боты торгуют в прежних рамках, стопы на месте.")
    elif age < BRAIN_HANG_S and memo.get("killed"):
        memo = {}
        msgs.append("✅ Сторож: мозг-процесс снова работает.")
    try:
        memo_f.write_text(json.dumps(memo))
    except OSError:
        pass
    return msgs


HEARTBEAT_BRANCH = "heartbeat"


def _deployed() -> str:
    """Какой выпуск стоит на сервере (самообновление, ~/.tradebot_update_state.json)."""
    try:
        return json.loads((Path.home() / ".tradebot_update_state.json").read_text()).get("deployed", "")[:8]
    except (OSError, ValueError, AttributeError):
        return ""


def _speed(state_dir: Path) -> dict:
    """03.12: скорость цикла цен (speed.json, #202) — в пульс без списка циклов: видно каждые 5 мин,
    даже когда выгрузка отчётов в ветку reports отстаёт."""
    try:
        d = json.loads((Path(state_dir) / "speed.json").read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if k != "rows"} if isinstance(d, dict) else {}


def _util(state_dir: Path) -> dict:
    """Снимок загрузки капитала основного (utilization.py, раз в 5 мин) и главные причины отказов."""
    try:
        u = json.loads((Path(state_dir) / "utilization.json").read_text())
    except (OSError, ValueError):
        return {}
    return u if isinstance(u, dict) else {}


def _prices(state_dir: Path) -> dict:
    """03.12: источник цен в пульсе — основной (Bybit), сколько раз выручал запасной, расхождение двух источников."""
    try:
        d = json.loads((Path(state_dir) / "price_source.json").read_text())
    except Exception:  # noqa: BLE001
        return {}
    cmp_ = [v for v in (d.get("compare") or {}).values() if v.get("avg_bp") is not None]
    return {"source": d.get("source"), "primary": d.get("primary"), "backup": d.get("backup"),
            "no_symbol": d.get("no_symbol"), "errors": d.get("errors"), "last_error": d.get("last_error"),
            "coins_cmp": len(cmp_), "avg_bp": round(sum(v["avg_bp"] for v in cmp_) / len(cmp_), 2) if cmp_ else None,
            "max_bp": max((v["max_bp"] for v in cmp_), default=None), "t": d.get("t")}


def _desk(state_dir: Path) -> dict:
    """03.12: режим рынка основного (отдел режима) в пульс — смену режима Центр видит за 5 мин, а не через час."""
    try:
        d = json.loads((Path(state_dir) / "state.json").read_text()).get("desk") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    keep = ("t", "state", "cand", "cand_n", "score", "breadth", "since")
    return {k: d[k] for k in keep if k in d} if isinstance(d, dict) else {}


MIRROR_KEYS = ("connected", "positions", "stops", "unprotected", "stops_t", "errors", "last_error", "stops_error",
               "maker_sent", "maker_market", "equity", "scale", "t", "track")
# 04.12 (дежурство Центра): сверка «биржа ↔ бумага» (stat["track"], PR 464) жила только в часовой выгрузке — Центр
# видел разрыв через час. Любое поле зеркала с тревогой (alarm) обязано быть в пульсе: сторож tests/test_pulse_mirror_keys.py.


def _mirrors(state_dir: Path) -> dict:
    """Короткая сводка зеркал бирж (mirror_<имя>.json): позиции, стопы, ошибки, лимитки — чтобы Claude сверял
    демо-счета по пульсу раз в 5 мин, а не ждал часового отчёта (правило «СРАЗУ», 03.12)."""
    out = {}
    for f in sorted(Path(state_dir).glob("mirror_*.json")):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict):
            continue
        row = {k: d[k] for k in MIRROR_KEYS if k in d}
        for k in ("positions", "stops"):              # в файле — число, но на всякий случай список → длина
            if isinstance(row.get(k), (list, dict)):
                row[k] = len(row[k])
        out[f.stem[len("mirror_"):]] = row
    return out


def push_heartbeat(work: Path, remote: str, key: Path | None, state_dir: Path, now: float | None = None) -> str:
    """Пульс сервера в ветку heartbeat: один коммит, который каждый раз перезаписывается (ветка не растёт)."""
    import subprocess
    from datetime import datetime, timezone

    from .export import _git, git_env
    now = now or time.time()
    env = git_env(key)
    work.mkdir(parents=True, exist_ok=True)
    if not (work / ".git").exists():
        _git(work, "init", "-q", "-b", HEARTBEAT_BRANCH)
        _git(work, "config", "user.name", "tradebot-server")
        _git(work, "config", "user.email", "tradebot@localhost")
        _git(work, "remote", "add", "origin", remote)
    _git(work, "remote", "set-url", "origin", remote)
    ages = {}
    for label, d in (("main", Path(state_dir)), ("arena", Path(state_dir) / "arena")):
        try:
            ages[label] = round(now - json.loads((d / GUARD).read_text())["wall"])
        except (OSError, ValueError, KeyError):
            ages[label] = None
    (work / "heartbeat.json").write_text(json.dumps({
        "time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"), "epoch": int(now),
        "bots_age_s": ages, "service_active": service_alive(), "speed": _speed(state_dir),
        "version": _deployed(), "utilization": _util(state_dir),
        "mirrors": _mirrors(state_dir), "desk": _desk(state_dir),
        "prices": _prices(state_dir)}, ensure_ascii=False, indent=1) + "\n")
    for name in ("oversight.json", "center_pack.md"):   # сводка надзора и пакет мозга для обхода Центра — их читает Claude
        ov = Path(state_dir) / name
        try:
            if ov.exists():
                (work / name).write_text(ov.read_text())
        except OSError:
            pass
    _git(work, "add", "-A")
    # каждый раз новый корневой коммит: история ветки не копится
    tree = _git(work, "write-tree").stdout.strip()
    c = subprocess.run(["git", "-C", str(work), "commit-tree", tree, "-m", "пульс"], capture_output=True, text=True,
                       timeout=60, env=dict(env, GIT_AUTHOR_NAME="tradebot-server", GIT_AUTHOR_EMAIL="tradebot@localhost",
                                            GIT_COMMITTER_NAME="tradebot-server", GIT_COMMITTER_EMAIL="tradebot@localhost"))
    sha = c.stdout.strip()
    if not sha:
        return "пульс: коммит не создан"
    r = _git(work, "push", "-q", "--force", "origin", f"{sha}:refs/heads/{HEARTBEAT_BRANCH}", env=env)
    return "пульс отправлен" if r.returncode == 0 else "пульс: push не удался"


CALLS_BRANCH = "center-calls"
CALL_WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "center-call.yml"


def push_call(work: Path, remote: str, key: Path | None, state_dir: Path) -> str:
    """Новый вызов Центра → коммит в ветку center-calls. Расписание GitHub срабатывает редко (раз в несколько
    часов), а пуш запускает center-call.yml сразу: он пишет вызов в линию связи, и это будит Claude за минуты.
    Пушим только когда номер вызова вырос, поэтому GitHub Actions запускается лишь при новом вызове."""
    import subprocess

    from .export import _git, git_env
    try:
        ov = json.loads((Path(state_dir) / "oversight.json").read_text())
    except (OSError, ValueError):
        return "вызовов нет"
    no = int(ov.get("call_no") or 0)
    work.mkdir(parents=True, exist_ok=True)
    memo = work.parent / (work.name + ".last")
    try:
        last = int(memo.read_text().strip() or 0)
    except (OSError, ValueError):
        last = -1
    if last == -1:                    # первый запуск: старые вызовы не звоним
        memo.write_text(str(no))
        return "линия связи: начало отсчёта"
    if no <= last:
        return "новых вызовов нет"
    env = git_env(key)
    if not (work / ".git").exists():
        _git(work, "init", "-q", "-b", CALLS_BRANCH)
        _git(work, "remote", "add", "origin", remote)
    _git(work, "remote", "set-url", "origin", remote)
    wf = work / ".github" / "workflows"
    wf.mkdir(parents=True, exist_ok=True)
    (wf / "center-call.yml").write_text(CALL_WORKFLOW.read_text())
    (work / "oversight.json").write_text(json.dumps(ov, ensure_ascii=False, indent=1))
    _git(work, "add", "-A")
    tree = _git(work, "write-tree").stdout.strip()
    ident = dict(GIT_AUTHOR_NAME="tradebot-server", GIT_AUTHOR_EMAIL="tradebot@localhost",
                 GIT_COMMITTER_NAME="tradebot-server", GIT_COMMITTER_EMAIL="tradebot@localhost")
    c = subprocess.run(["git", "-C", str(work), "commit-tree", tree, "-m", f"вызов Центра №{no}"], capture_output=True,
                       text=True, timeout=60, env=dict(env, **ident))
    sha = c.stdout.strip()
    if not sha:
        return "вызов: коммит не создан"
    r = _git(work, "push", "-q", "--force", "origin", f"{sha}:refs/heads/{CALLS_BRANCH}", env=env)
    if r.returncode != 0:
        return "вызов: push не удался"
    memo.write_text(str(no))
    return f"вызов №{no} отправлен в линию связи"
