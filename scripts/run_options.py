"""Служба отдела опционов (04.12.2026): демо/бумага, свой счёт, свой мозг. deploy/tradebot-options.service.

    python scripts/run_options.py            # служба: шаг раз в OPT_LOOP_S (60 с), проверка доступности раз в 6 ч
    python scripts/run_options.py --once     # один шаг и выход (проверка руками)
    python scripts/run_options.py --probe    # только проверка доступности опционов → probe.json

Новая версия кода или настроек — сохраняемся и выходим, systemd поднимает службу на новой версии (как арена).
Выключить: OPTIONS_DESK=off в config/settings.env. Живые деньги этим кодом не открываются.
"""
import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradebot.crypto.config import STATE_DIR, CryptoConfig  # noqa: E402  (грузит .env)
from tradebot.options import probe, tg  # noqa: E402
from tradebot.options.chain import CryptoChains, USChains  # noqa: E402
from tradebot.options.desk import OptionsDesk  # noqa: E402

LOOP_S = float(os.getenv("OPT_LOOP_S", "60"))
PROBE_S = 6 * 3600


def code_version() -> float:
    newest = 0.0
    for p in [*(ROOT / "tradebot").rglob("*.py"), *(ROOT / "scripts").rglob("*.py"), ROOT / "config" / "settings.env"]:
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def enabled() -> bool:
    return os.getenv("OPTIONS_DESK", "off").lower() in ("on", "yes", "1")


def make_desk(sd: Path) -> OptionsDesk:
    us = None
    if os.getenv("OPT_US", "SPY,QQQ,IWM").strip():
        try:
            us = USChains()
        except Exception as e:  # noqa: BLE001
            print(f"options: фонды США недоступны ({type(e).__name__}: {e})", flush=True)
    mirror = None
    try:
        from tradebot.options.bybit_exec import from_env
        mirror = from_env(sd)
    except Exception as e:  # noqa: BLE001
        print(f"options: демо Bybit не подключён ({type(e).__name__}: {e})", flush=True)
    return OptionsDesk(sd, crypto=CryptoChains(), us=us, notify=tg.send, mirror=mirror)


def main() -> None:
    if CryptoConfig().live or os.getenv("ALPACA_PAPER", "true").lower() != "true":
        sys.exit("отдел опционов — только демо и бумага")
    sd = STATE_DIR / "options"
    if "--probe" in sys.argv:
        print(probe.run(sd), flush=True)
        return
    if not enabled():
        print("OPTIONS_DESK=off: отдел опционов выключен", flush=True)
        time.sleep(600)
        return
    desk = make_desk(sd)
    if "--once" in sys.argv:
        desk.step()
        print(desk.text(), flush=True)
        return
    stop: dict = {}
    signal.signal(signal.SIGTERM, lambda s, f: stop.update(sig=s))
    ver, last_probe = code_version(), 0.0
    print(f"🎯 служба опционов запущена (pid {os.getpid()}), счёт ${desk.book.equity():,.0f}, "
          f"позиций {len(desk.book.pos)}", flush=True)
    while not stop:
        t0 = time.time()
        if t0 - last_probe > PROBE_S:
            last_probe = t0
            try:
                rep = probe.run(sd)
                print("options probe:", {k: v.get("ok") for k, v in rep.items() if isinstance(v, dict)}, flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"options probe упала: {type(e).__name__}: {e}", flush=True)
        try:
            desk.step(t0)
        except Exception as e:  # noqa: BLE001 — сбой шага не роняет службу; позиции сохранены
            print(f"options шаг упал: {type(e).__name__}: {e}", flush=True)
        if code_version() != ver:
            desk.save()
            print("options: новая версия — выход, systemd поднимет", flush=True)
            return
        time.sleep(max(1.0, LOOP_S - (time.time() - t0)))
    desk.save()


if __name__ == "__main__":
    main()
