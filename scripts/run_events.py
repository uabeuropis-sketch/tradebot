"""Служба капсулы прогнозных рынков (04.12.2026): контракты на события Kalshi на бумажном счёте Alpaca.

    python scripts/run_events.py          # служба: шаг раз в EVENTS_LOOP_S (300 с)
    python scripts/run_events.py --once   # один шаг и выход

Отдельный процесс (deploy/tradebot-events.service, MemoryMax): ядро её не ждёт и не вызывает, её падение ядро не
задевает. Итог — events.json (вечерний разбор читает файл). Выключить: EVENTS=off. Живые деньги этим кодом не открываются.
"""
import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradebot.crypto.config import STATE_DIR, CryptoConfig  # noqa: E402  (грузит .env и settings.env)
from tradebot.predict.desk import EventsDesk  # noqa: E402
from tradebot.predict.feeds import Kalshi, alpaca_from_env  # noqa: E402

LOOP_S = float(os.getenv("EVENTS_LOOP_S", "300"))


def code_version() -> float:
    newest = 0.0
    for p in [*(ROOT / "tradebot").rglob("*.py"), *(ROOT / "scripts").rglob("*.py"), ROOT / "config" / "settings.env"]:
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def spot_closes(coin: str) -> list[float]:
    """Часовые закрытия за 7 дней: Bybit, запасной — Coinbase."""
    from tradebot.crypto.market import SourceMarket
    end = int(time.time()) // 3600 * 3600
    return [b.close for b in SourceMarket().candles(coin, 3600, end - 7 * 24 * 3600, end + 3600)]


def main() -> None:
    if CryptoConfig().live or os.getenv("ALPACA_PAPER", "true").lower() != "true":
        sys.exit("капсула событий — только бумага")
    if os.getenv("EVENTS", "off").lower() not in ("on", "yes", "1"):
        print("EVENTS=off: капсула событий выключена", flush=True)
        time.sleep(600)
        return
    a = alpaca_from_env()
    if a is None:
        print("капсула событий: нет ключей Alpaca — жду", flush=True)
        time.sleep(600)
        return
    desk = EventsDesk(STATE_DIR / "events", Kalshi(), a, spot_closes)
    if "--once" in sys.argv:
        desk.step()
        print(desk.summary(), flush=True)
        return
    stop: dict = {}
    signal.signal(signal.SIGTERM, lambda s, f: stop.update(sig=s))
    ver = code_version()
    print(f"🎲 капсула событий запущена (pid {os.getpid()}), капитал ${desk.capital:,.0f}", flush=True)
    while not stop:
        t0 = time.time()
        try:
            desk.step(t0)
        except Exception as e:  # noqa: BLE001 — сбой шага не роняет службу
            print(f"events шаг упал: {type(e).__name__}: {e}", flush=True)
        if code_version() != ver:
            desk.save()
            print("events: новая версия — выход, systemd поднимет", flush=True)
            return
        while not stop and time.time() - t0 < LOOP_S:
            time.sleep(2)
    desk.save()


if __name__ == "__main__":
    main()
