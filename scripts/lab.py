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


class _Tee:
    """Итог прогона — и в журнал службы, и в lab/last_run.md: бот перешлёт его в Telegram (lab.news)."""
    def __init__(self, *outs):
        self.outs = outs

    def write(self, s):
        for o in self.outs:
            o.write(s)
        return len(s)

    def flush(self):
        for o in self.outs:
            o.flush()


_lab_dir = CryptoConfig().state_dir / "arena" / "lab"
_lab_dir.mkdir(parents=True, exist_ok=True)
_out = (_lab_dir / "last_run.md.tmp").open("w")
sys.stdout = _Tee(sys.__stdout__, _out)
try:                                  # Р-12 (02.12): пробой утра на акциях с подтверждением, только отчёт (lab/orb_study.md); первым — не ждёт долгих шагов крипты
    import tradebot.config  # noqa: E402,F401 — подтягивает .env (ключи Alpaca)
    from tradebot.stocks import orb_study  # noqa: E402
    if os.getenv("ORB_STUDY", "on").lower() not in ("off", "no", "0") and os.getenv("ALPACA_API_KEY"):
        print(orb_study.nightly(CryptoConfig().state_dir / "arena")[:1500])
        print()
except Exception as e:  # noqa: BLE001 — исследование не должно ломать ночной прогон
    print(f"📈 Р-12 пробой утра: прогон не удался ({type(e).__name__}: {e})")
folder = sys.argv[1] if len(sys.argv) > 1 else str(Path(os.getenv("REPORTS_DIR", Path.home() / "tradebot-reports"))
                                                    / "market" / "1h")
if not (Path(folder) / "BTC.csv").exists():
    sys.exit(f"нет свечей в {folder}")
# Д-34 (04.12): тренажёр на истории (все сделки базовых ботов) шёл внутри lab.nightly до отчёта дня и съедал 4 ч службы —
# 02–03.12 служба убита по таймауту: нет отчёта дня, книги ситуаций, двойников (twins.json ни разу). Тренажёр — последним.
print(lab.nightly(folder, CryptoConfig().state_dir / "arena", trainer=False))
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
try:                                  # 01.12 лестница стратегий и распределитель по живым сделкам (только отчёт)
    import json  # noqa: E402

    from tradebot.crypto import allocator  # noqa: E402
    ad = CryptoConfig().state_dir / "arena"
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from allocator_report import last_prices  # noqa: E402
    opened = {}
    if (ad / "state.json").exists():
        opened = allocator.open_pnl(json.loads((ad / "state.json").read_text()), last_prices(Path(folder)))
    md = allocator.report(ad / "journal.csv", opened=opened)
    (ad / "lab").mkdir(parents=True, exist_ok=True)
    (ad / "lab" / "allocator.md").write_text(md + "\n")
    print()
    print(md.split("\n## ")[0][:1500])
except Exception as e:  # noqa: BLE001 — отчёт не должен ломать ночной прогон
    print(f"🪜 Лестница стратегий: расчёт не удался ({type(e).__name__}: {e})")
try:                                  # 03.12 этап 2: полки × итоги живых сделок (мозг учится применять базу)
    from tradebot.kb import learn  # noqa: E402
    print()
    print(learn.nightly(CryptoConfig().state_dir))
except Exception as e:  # noqa: BLE001
    print(f"📖 Полки × итоги: расчёт не удался ({type(e).__name__}: {e})")
if os.getenv("KB_WALLETS", "on").lower() not in ("off", "no", "0"):
    try:                              # 03.12 база трейдера: живой раздел кошельков Hyperliquid (жизнь и просадка)
        from tradebot.kb import wallets  # noqa: E402
        print()
        print(wallets.nightly(CryptoConfig().state_dir))
    except Exception as e:  # noqa: BLE001 — раздел знаний не должен ломать ночной прогон
        print(f"👛 Кошельки Hyperliquid: сбор не удался ({type(e).__name__}: {e})")
sys.stdout.flush()
_out.close()
(_lab_dir / "last_run.md.tmp").replace(_lab_dir / "last_run.md")
if os.getenv("LAB_TRAINER", "on").lower() not in ("off", "no", "0"):
    try:                              # тренажёр последним: самый долгий шаг, его сбой или таймаут не стирают отчёты выше
        hist = lab.history_trades(folder)
        lab.write_history(CryptoConfig().state_dir / "arena", hist)
        print(f"Тренажёр на истории: {len(hist)} размеченных сделок базовых ботов", file=sys.__stdout__)
    except Exception as e:  # noqa: BLE001
        print(f"Тренажёр на истории не прошёл: {type(e).__name__}: {e}", file=sys.__stdout__)
if os.getenv("EXAM", "on").lower() not in ("off", "no", "0"):
    try:                              # 04.12 (Т-673): экзамен на кризисах — здесь, а не в процессе ботов (его перезапускает обновление)
        from tradebot.crypto import exam as _exam  # noqa: E402
        r = _exam.nightly(CryptoConfig().state_dir)
        if r:
            print(r, file=sys.__stdout__)
    except Exception as e:  # noqa: BLE001
        print(f"🎓 Экзамен ботов не прошёл: {type(e).__name__}: {e}", file=sys.__stdout__)
