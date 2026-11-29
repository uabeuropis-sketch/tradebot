"""Отдел развития: ночной поиск улучшений выхода на истории (tradebot/crypto/lab.py).
Запускает run_crypto раз в сутки отдельным процессом с низким приоритетом; можно и руками:
python scripts/lab.py [папка со свечами]"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.crypto import lab  # noqa: E402
from tradebot.crypto.config import CryptoConfig  # noqa: E402

try:
    os.nice(19)                       # торговля важнее: процесс отдела — самый низкий приоритет
except OSError:
    pass
folder = sys.argv[1] if len(sys.argv) > 1 else str(Path(os.getenv("REPORTS_DIR", Path.home() / "tradebot-reports"))
                                                    / "market" / "1h")
if not (Path(folder) / "BTC.csv").exists():
    sys.exit(f"нет свечей в {folder}")
print(lab.nightly(folder, CryptoConfig().state_dir / "arena"))
