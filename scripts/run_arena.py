"""Служба арены: исследования отдельно от боевого счёта (03.12, разбор «фонды против Mercury», tradebot/crypto/arenaproc.py).

    python scripts/run_arena.py          # служба deploy/tradebot-arena.service, работает при ARENA_PROC=on

Раз в LOOP_S секунд: закрытые минутные свечи монет арены → боты арены → привратник мозга арены → стоп-кран →
сохранение arena/state.json, пульс arena/arena_proc.json, цены arena/arena_feed.json, события — в
arena/arena_events.jsonl (их отправляет торговля). Рамки и команды Центра для арены торговля пересылает в
arena/brain_inbox/ — здесь они применяются. Режим рынка основного — из его state.json (копии v2 слушают тот же
отдел режима). Основной счёт эта служба не трогает никогда.

Новая версия кода или настроек — сохраняемся и выходим, systemd поднимает службу на новой версии.
"""
import os
import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradebot.crypto import arenaproc, brainproc, sentinel  # noqa: E402
from tradebot.crypto.config import CryptoConfig  # noqa: E402
from tradebot.crypto.engine import HIST_HOURS  # noqa: E402
from tradebot.crypto.lock import acquire, holder  # noqa: E402
from tradebot.crypto.market import CoinbaseMarket, PriceLate, closed_minutes_many  # noqa: E402
from tradebot.crypto import tradfi  # noqa: E402

LOOP_S = float(os.getenv("ARENA_LOOP_S", os.getenv("LOOP_S", "5")))


def code_version() -> float:
    newest = 0.0
    for p in [*(ROOT / "tradebot").rglob("*.py"), *(ROOT / "scripts").rglob("*.py"), ROOT / "config" / "settings.env"]:
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def save_exit(arena, why: str) -> None:
    with arena.lock:
        arena.save()
    print(f"арена: {why} — состояние сохранено, выход", flush=True)
    os._exit(0)


def apply_frames(arena, adir: Path, ov) -> None:
    """Рамки мозга и команды Центра для арены, пересланные торговлей."""
    from tradebot.crypto.oversight import apply_actions
    for text in arenaproc.take(adir):
        try:
            out = apply_actions(ov, {"арена": arena}, text, time.time())
            for ln in text.splitlines():
                m = brainproc.RETIRE_RE.match(ln.strip())
                if m:
                    out.append(brainproc.retire(arena, m.group(2), m.group(3)))
            for m in out:
                print(f"арена, рамка: {m[:300]}", flush=True)
        except Exception as e:  # noqa: BLE001 — кривая рамка не роняет арену
            print(f"арена, рамка упала: {type(e).__name__}: {e}", flush=True)


def main(loops: int | None = None) -> None:
    """loops — для проверки: столько проходов, потом сохранить и вернуться (служба крутится бесконечно)."""
    if not arenaproc.enabled():
        print("ARENA_PROC=off: арена работает в процессе ботов, служба не нужна", flush=True)
        time.sleep(600)                       # не крутить systemd перезапусками; включат настройкой — поднимемся
        return
    cfg = CryptoConfig()
    if cfg.live:
        sys.exit("арена — только бумага")
    adir = arenaproc.arena_dir(cfg.state_dir)
    lock = acquire(adir)
    if lock is None:
        sys.exit(f"арену уже ведёт процесс {holder(adir)} — вторая копия запрещена")
    from tradebot.crypto.arena import ArenaEngine
    arena = ArenaEngine(cfg)
    resumed = arena.load()
    if resumed:
        arena.fix_duty_0112()                      # 04.12: разовая поправка учёта (дежурство 01.12 у нейтральных и др.)
    mview = arenaproc.MainView(cfg)
    arena.main = mview.get()
    mkt = CoinbaseMarket()
    now = int(time.time())
    hour = now - now % 3600
    feed, dead = [], []
    for c in arena.all_coins:
        try:
            bars = tradfi.history_market(c, mkt).candles(c, 3600, hour - HIST_HOURS * 3600, hour)   # TradFi — с Bybit
        except Exception as ex:  # noqa: BLE001
            print(f"арена: монета {c} недоступна ({type(ex).__name__}), пропускаю", flush=True)
            dead.append(c)
            continue
        if not bars:
            dead.append(c)
            continue
        with arena.lock:
            arena.hist[c] = bars[-HIST_HOURS:]
            arena.prices[c] = bars[-1].close
        if not resumed:
            arena.seed_history(c, bars)
        feed.append(c)
    with arena.lock:
        arena.now = max(arena.now, hour)
    sys.path.insert(0, str(ROOT / "scripts"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("run_crypto", ROOT / "scripts" / "run_crypto.py")
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    threading.Thread(target=rc.seed_fast_history, args=(arena, mkt, hour, feed), daemon=True).start()
    from tradebot.crypto.deputy import FastLoop
    arena.fast_rules = FastLoop(adir).lookup()
    from tradebot.crypto.oversight import Oversight
    ov = Oversight(adir)                      # память команд Центра для арены (паузы, остывание)
    reloader = brainproc.Reloader()
    holder_eng = SimpleNamespace(fast_loop=None)
    reloader.tick(holder_eng, arena)
    pcheck = None
    if os.getenv("PRICE_CHECK", "on").lower() not in ("off", "no", "0"):
        from tradebot.crypto.pricecheck import Checker
        pcheck = Checker()
        for c, h in arena.hist.items():
            if h:
                pcheck.prev.setdefault(c, h[-1].close)
    stop: dict = {}
    try:                                      # 04.12 разведка трендов и охотники лонг/шорт — свой поток (hunt.py)
        from tradebot.crypto import hunt
        hunt.start(adir)
    except Exception as e:  # noqa: BLE001 — охотники не роняют арену
        print(f"hunt start error: {type(e).__name__}: {e}", flush=True)
    signal.signal(signal.SIGTERM, lambda s, f: stop.update(sig=s))
    done = arena.now                          # минуты до сохранения уже исполнены — второй раз не исполнять
    last = {c: done - 60 for c in feed}
    ver = code_version()
    print(f"🏟 служба арены запущена (pid {os.getpid()}), монет {len(feed)}, ботов {len(arena.bots)}"
          + (f", без свечей: {', '.join(dead)}" if dead else ""), flush=True)
    while True:
        t0 = time.time()
        if stop:
            save_exit(arena, f"сигнал {stop['sig']}")
        try:
            fresh = 0
            got = closed_minutes_many(list(feed), last)
            for c in feed:
                new_bars = got.get(c, [])
                if isinstance(new_bars, (PriceLate, Exception)):
                    continue
                for bar in new_bars:
                    if pcheck is not None:
                        t_bar = bar.t
                        bar, pnote = pcheck.check(c, bar)
                        if pnote:
                            print(f"арена pricecheck: {pnote}", flush=True)
                        if bar is None:
                            last[c] = t_bar
                            continue
                    if bar.t + 60 > done:
                        arena.on_bar(c, bar, 60)
                    last[c] = bar.t
                    fresh += 1
            nowt = time.time()
            arena.update_staleness({c: nowt - (last[c] + 60) for c in feed}, nowt)
            if fresh:
                arena.main = mview.get()       # режим рынка основного — свежий, раз в ARENA_VIEW_S
                arena.end_of_slice(1 / 60)
        except Exception as e:  # noqa: BLE001 — сеть/биржа: не падаем
            print(f"арена cycle error: {type(e).__name__}: {e}", flush=True)
        try:
            apply_frames(arena, adir, ov)
            reloader.tick(holder_eng, arena)
            with arena.lock:
                ev, arena.events = arena.events, []
                jobs, arena.charts = arena.charts, []
                cards, arena.cards = getattr(arena, "cards", []), []
                sentinel.write_snapshot(arena)
            ev += [c["text"] for c in cards]          # отчёты-карточки арены — текстом через торговлю
            if jobs:
                from tradebot.crypto import charts
                for j in jobs:                        # картинки сделок арены — только в базу сделок, как раньше
                    if j.get("db"):
                        try:
                            rc._save_chart(j, charts)
                        except Exception as e:  # noqa: BLE001
                            print(f"арена chart: {type(e).__name__}: {e}", flush=True)
            arenaproc.push_events(adir, ev)
            arenaproc.write_feed(adir, arena)
            arenaproc.beat(adir, "цикл")
        except Exception as e:  # noqa: BLE001
            print(f"арена exchange error: {type(e).__name__}: {e}", flush=True)
        if stop:
            save_exit(arena, f"сигнал {stop['sig']}")
        if code_version() != ver:
            save_exit(arena, "код или настройки обновлены — перезапуск на новой версии")
        if loops is not None:
            loops -= 1
            if loops <= 0:
                with arena.lock:
                    arena.save()
                lock.close()
                return
        time.sleep(max(0.5, LOOP_S - (time.time() - t0)))


if __name__ == "__main__":
    main()
