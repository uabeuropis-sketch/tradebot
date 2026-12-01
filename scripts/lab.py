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
try:                                  # книга ситуаций (situations.py): история + прожитые вживую случаи
    from tradebot.crypto import situations  # noqa: E402
    print()
    print(situations.nightly(folder, CryptoConfig().state_dir / "arena", CryptoConfig().state_dir))
except Exception as e:  # noqa: BLE001
    print(f"📖 Книга ситуаций: сборка не удалась ({type(e).__name__}: {e})")
if os.getenv("TWINS", "on").lower() not in ("off", "no", "0"):
    try:                              # двойники основного портфеля (twins.py): одно правило изменено, итог — в тот же отчёт
        from tradebot.crypto import twins  # noqa: E402
        print()
        print(twins.nightly(folder, CryptoConfig().state_dir / "arena"))
    except Exception as e:  # noqa: BLE001 — двойники не должны ломать ночной отчёт
        print(f"👥 Двойники: прогон не удался ({type(e).__name__}: {e})")
