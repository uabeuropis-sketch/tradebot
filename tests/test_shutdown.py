"""02.12: SIGKILL при остановке службы давал двойные закрытия сделок — проверяем, что остановка успевает сохраниться."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_stop_timeout_covers_long_pass_and_update_waits_for_it():
    unit = (ROOT / "deploy" / "tradebot-crypto.service").read_text()
    stop = int(re.search(r"TimeoutStopSec=(\d+)", unit).group(1))
    assert stop >= 300
    upd = (ROOT / "scripts" / "self_update.py").read_text()
    restart = int(re.search(r'"restart", SERVICE\], timeout=(\d+)', upd).group(1))
    assert restart > stop                     # иначе самообновление сочтёт долгий останов провалом и откатит версию


def test_stop_signal_checked_right_after_price_pass():
    src = (ROOT / "scripts" / "run_crypto.py").read_text()
    beat = src.index('watchdog.beat("цикл цен")')
    nxt = src[beat:beat + 400]
    assert "if stop_sig:" in nxt and "stop_now(" in nxt   # часовые задачи после прохода не держат остановку
