"""Воскресный экзамен ботов на исторических кризисах (tradebot/crypto/exam.py).
Запускает run_crypto по воскресеньям отдельным процессом с низким приоритетом; можно и руками:
python scripts/exam.py           скачать недостающие свечи кризисов, прогнать, напечатать отчёт
python scripts/exam.py --fetch   только скачать свечи"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.crypto import exam  # noqa: E402
from tradebot.crypto.config import CryptoConfig  # noqa: E402

try:
    os.nice(19)                       # торговля важнее
except OSError:
    pass
sd = CryptoConfig().state_dir
print(exam.fetch(sd), file=sys.stderr)
if "--fetch" in sys.argv:
    sys.exit(0)
res = exam.run(sd)
print(exam.text(res, exam.load_history(sd / "arena")))
