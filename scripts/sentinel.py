"""Сторож и стоп-дублёр (tradebot/crypto/sentinel.py). Отдельный процесс, таймер systemd раз в минуту:
python scripts/sentinel.py            одна проверка (и пульс в ветку heartbeat раз в 5 минут)
python scripts/sentinel.py --dry-run  проверка без отправки в Telegram и без пульса
Работает, даже если процесс ботов завис или упал: от него он не зависит."""
import argparse
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.crypto import sentinel  # noqa: E402
from tradebot.crypto.config import CryptoConfig  # noqa: E402
from tradebot.crypto.market import CoinbaseMarket  # noqa: E402


def main() -> int:
    a = argparse.ArgumentParser()
    a.add_argument("--dry-run", action="store_true")
    a = a.parse_args()
    cfg = CryptoConfig()
    if a.dry_run:
        send = print
    else:
        from tradebot.crypto.panel import CryptoPanel
        panel = CryptoPanel(SimpleNamespace(cfg=cfg, persist=True))
        # 03.12 (Станислав): сторож и стоп-дублёр — мозгу и Центру (очередь тревог, center_feed), не в группу
        send = lambda m: panel.alert(m, whole=True)   # noqa: E731
    msgs = sentinel.run_once(cfg.state_dir, CoinbaseMarket(), send,
                             restart=(lambda: False) if a.dry_run else sentinel.restart_service)
    if not a.dry_run:                            # 03.12: мозг-процесс отдельно от ботов — тоже под присмотром
        try:
            for m in sentinel.brain_check(cfg.state_dir):
                send(m)
                msgs.append(m)
        except Exception as e:  # noqa: BLE001
            print(f"проверка мозга: {type(e).__name__}: {e}")
    print("сторож:", "; ".join(msgs) if msgs else "всё в порядке")
    remote = os.getenv("REPORTS_REPO", "").strip()
    if not a.dry_run and remote:                 # новый вызов Центра — сразу, без ожидания пульса
        key = Path(os.getenv("REPORTS_KEY", Path.home() / ".ssh" / "reports_key"))
        try:
            print(sentinel.push_call(Path.home() / "tradebot-calls", remote, key if key.exists() else None,
                                     cfg.state_dir))
        except Exception as e:  # noqa: BLE001
            print(f"вызов не отправлен: {type(e).__name__}")
    if not a.dry_run and remote and time.gmtime().tm_min % 5 == 0:
        key = Path(os.getenv("REPORTS_KEY", Path.home() / ".ssh" / "reports_key"))
        try:
            print(sentinel.push_heartbeat(Path.home() / "tradebot-heartbeat", remote, key if key.exists() else None,
                                          cfg.state_dir))
        except Exception as e:  # noqa: BLE001 — пульс не должен ломать сторожа
            print(f"пульс не отправлен: {type(e).__name__}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
