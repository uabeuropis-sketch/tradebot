"""Служба капсулы «фандинг и базис» (04.12.2026): своя книга, свой бюджет, ядро её не ждёт. deploy/tradebot-carry.service.

    python scripts/run_carry.py            # служба: шаг раз в CARRY_LOOP_S (60 с), проверка демо Bybit раз в 6 ч
    python scripts/run_carry.py --once     # один шаг и выход
    python scripts/run_carry.py --probe    # только проверка демо Bybit → carry/probe.json

Новая версия кода или настроек — сохраняемся и выходим, systemd поднимает службу на новой версии (как опционы).
Выключить: CARRY_DESK=off в config/settings.env. Живые деньги этим кодом не открываются. docs/CARRY_RU.md.
"""
import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradebot.crypto.config import STATE_DIR, CryptoConfig  # noqa: E402  (грузит .env)
from tradebot.crypto import carrydesk  # noqa: E402

LOOP_S = float(os.getenv("CARRY_LOOP_S", "60"))
PROBE_S = 6 * 3600


def code_version() -> float:
    newest = 0.0
    for p in [*(ROOT / "tradebot").rglob("*.py"), *(ROOT / "scripts").rglob("*.py"), ROOT / "config" / "settings.env"]:
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def notify(text: str) -> None:
    """Только красное (стоп-кран капсулы) — тем же каналом, что отдел опционов."""
    try:
        from tradebot.options import tg
        tg.send(text)
    except Exception as e:  # noqa: BLE001
        print(f"carry: Telegram не отправлен ({type(e).__name__})", flush=True)


def main() -> None:
    if CryptoConfig().live:
        sys.exit("капсула кэрри — только демо и бумага")
    sd = STATE_DIR / "carry"
    sd.mkdir(parents=True, exist_ok=True)
    if "--probe" in sys.argv:
        print(carrydesk.probe(sd), flush=True)
        return
    if not carrydesk.env_on("CARRY_DESK", "off"):
        print("CARRY_DESK=off: капсула кэрри выключена", flush=True)
        time.sleep(600)
        return
    from tradebot.crypto import carry_exec
    desk = carrydesk.CarryDesk(sd, market=carrydesk.BybitMarket(), notify=notify, executor=carry_exec.from_env(sd))
    if "--once" in sys.argv:
        desk.step()
        print(desk.text(), flush=True)
        return
    stop: dict = {}
    signal.signal(signal.SIGTERM, lambda s, f: stop.update(sig=s))
    ver, last_probe, fails = code_version(), 0.0, 0
    print(f"💱 служба кэрри запущена (pid {os.getpid()}), {desk.text()}", flush=True)
    while not stop:
        t0 = time.time()
        if t0 - last_probe > PROBE_S:
            last_probe = t0
            try:
                rep = carrydesk.probe(sd)
                print("carry probe:", {k: v.get("ok") for k, v in rep.items() if isinstance(v, dict)}, flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"carry probe упала: {type(e).__name__}: {e}", flush=True)
        if desk.need_exec and desk.ex is None:              # связь с демо пропала или не поднялась — пробуем каждую минуту
            desk.ex = carry_exec.from_env(sd)
        try:
            desk.step(t0)
            fails = 0
        except Exception as e:  # noqa: BLE001 — сбой шага не роняет службу; позиции сохранены
            fails += 1
            print(f"carry шаг упал ({fails}): {type(e).__name__}: {e}", flush=True)
        if code_version() != ver:
            desk.save()
            print("carry: новая версия — выход, systemd поднимет", flush=True)
            return
        time.sleep(max(1.0, LOOP_S - (time.time() - t0)))
    desk.save()


if __name__ == "__main__":
    main()
