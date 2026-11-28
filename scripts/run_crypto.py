"""Крипто-боты на бумаге с живыми ценами Coinbase:  python scripts/run_crypto.py

Цикл: раз в минуту берём закрытые минутные свечи по всем монетам → боты → «мозг» → события в Telegram.
Состояние сохраняется в state/crypto/state.json, после перезапуска продолжаем с того же места.
"""
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tradebot.crypto.config import CryptoConfig  # noqa: E402
from tradebot.crypto.arena import ArenaEngine  # noqa: E402
from tradebot.crypto.engine import HIST_HOURS, Engine  # noqa: E402
from tradebot.crypto.lock import acquire, holder  # noqa: E402
from tradebot.crypto.market import CoinbaseMarket  # noqa: E402
from tradebot.crypto.panel import CryptoPanel  # noqa: E402
from tradebot.crypto.review import ai_review, digest  # noqa: E402
from datetime import datetime, timezone  # noqa: E402


def daily_review(eng, panel) -> None:
    since = datetime.fromtimestamp(eng.now - 86400, timezone.utc).isoformat(timespec="seconds")
    text = digest(eng.cfg.state_dir, since)
    ai = ai_review(text)
    panel.send("🔎 Ежедневный разбор журнала\n" + (ai if ai else text))


def main() -> None:
    cfg = CryptoConfig()
    if cfg.live:
        sys.exit("CRYPTO_MODE=live: живая торговля ещё не подключена. Сначала 4–8 недель на бумаге "
                 "и явное «да» владельца. Оставь CRYPTO_MODE=paper.")
    lock = acquire(cfg.state_dir)
    if lock is None:
        sys.exit(f"Боты уже работают (процесс {holder(cfg.state_dir)}). Вторая копия на том же счёте запрещена: "
                 "она перезаписывает состояние. Останови первую или используй systemctl restart tradebot-crypto.")
    eng = Engine(cfg)
    # Арена агрессивных ботов: свои счета $10 000 на каждого, тот же мозг, те же цены. ARENA=off выключает.
    arena = ArenaEngine(cfg) if os.getenv("ARENA", "on").lower() not in ("off", "no", "0") else None
    eng.arena = arena
    mkt = CoinbaseMarket()
    panel = CryptoPanel(eng)
    now = int(time.time())
    hour = now - now % 3600
    resumed = eng.load()
    a_resumed = arena.load() if arena else False
    for c in eng.all_coins:                        # история для индикаторов: последние ~54 дня часовых свечей
        bars = mkt.candles(c, 3600, hour - HIST_HOURS * 3600, hour)
        for e, res in ((eng, resumed), (arena, a_resumed)):
            if e is None or c not in e.all_coins:
                continue
            with e.lock:
                e.hist[c] = bars[-HIST_HOURS:]
                e.prices[c] = bars[-1].close
            if not res:
                e.seed_history(c, bars)
    with eng.lock:
        eng.now = max(eng.now, hour)
    if arena:
        with arena.lock:
            arena.now = max(arena.now, hour)
    last = {c: eng.now - 60 for c in eng.all_coins}
    threading.Thread(target=panel.poll_forever, daemon=True).start()
    panel.send(f"🤖 Крипто-боты запущены ({'продолжение' if resumed else 'новый счёт'}), режим БУМАГА, "
               f"плечо {eng.mult:g}x. /help — команды.")
    fails = 0
    while True:
        t0 = time.time()
        try:
            fresh = 0
            for c in eng.all_coins:
                for bar in mkt.closed_minutes(c, last[c]):
                    eng.on_bar(c, bar, 60)
                    if arena and c in arena.all_coins:
                        arena.on_bar(c, bar, 60)
                    last[c] = bar.t
                    fresh += 1
            behind = max(time.time() - (last[c] + 60) for c in eng.all_coins)
            if arena:
                arena.stale = behind > cfg.stale_minutes * 60
            with eng.lock:
                was = eng.stale
                eng.stale = behind > cfg.stale_minutes * 60
                if eng.stale and not was:
                    eng.events.append("⚠️ Нет свежих цен больше 5 минут: новые входы остановлены, жду данные.")
                elif was and not eng.stale:
                    eng.events.append("✅ Цены снова идут, боты работают.")
            if fresh:
                eng.end_of_slice(1 / 60)
                if arena:
                    arena.end_of_slice(1 / 60)
            fails = 0
        except Exception as e:  # сеть/биржа: не падаем, но сообщаем
            fails += 1
            print(f"cycle error: {type(e).__name__}: {e}", flush=True)
            if fails == 5:
                eng.events.append(f"⚠️ 5 ошибок подряд при получении цен ({type(e).__name__}). Продолжаю пытаться.")
        if arena:
            with arena.lock:
                eng.events += arena.events
                arena.events = []
        with eng.lock:
            ev, eng.events = eng.events, []
            due, eng.review_due = eng.review_due, False
        if due:
            threading.Thread(target=daily_review, args=(eng, panel), daemon=True).start()
        for m in ev:
            panel.send(m)
        time.sleep(max(5.0, 60 - (time.time() - t0)))


if __name__ == "__main__":
    main()
