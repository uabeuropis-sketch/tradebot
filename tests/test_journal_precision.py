"""05.12 Т-904: журнал исполнений — независимый источник для сверки, базы сделок и книги прибыли.
Деньги в нём не округляются до цента: иначе почти постоянный итог сетки/лесенки даёт смещённую ошибку,
которая растёт с числом сделок и красит сверку (ложная С1)."""
import csv

from tradebot.crypto.paper import PaperAccount
from tradebot.crypto.recon import Recon


class _Eng:
    def __init__(self, acc):
        self.account, self.prices = acc, {"NEAR": 3.3}


def test_journal_sums_equal_account_after_many_constant_pnl_trades(tmp_path):
    acc = PaperAccount({"ladder_kb": 10_000.0}, maker=0.0002, taker=0.00055, slippage=0.0,
                       journal=tmp_path / "journal.csv")
    for i in range(600):                     # лесенка: шорт лота и выход +0,8% — итог ~0.8549 каждый раз
        px = 3.339 + i * 1e-4
        q = 106.87 / px
        acc.fill("ladder_kb", "NEAR", -q, px, True, "старт")
        acc.fill("ladder_kb", "NEAR", q, px * (1 - 0.008), True, "ladder take 0.8%")
    s = acc.sleeves["ladder_kb"]
    with (tmp_path / "journal.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    pnl = sum(float(r["realized_pnl"]) for r in rows)
    fee = sum(float(r["fee"]) for r in rows)
    assert abs(pnl - s.realized) < 1e-3, (pnl, s.realized)
    assert abs(fee - s.fees) < 1e-3, (fee, s.fees)


def test_recon_stays_green_on_constant_pnl_trades(tmp_path):
    acc = PaperAccount({"grid_a5": 10_000.0}, maker=0.0002, taker=0.00055, slippage=0.0,
                       journal=tmp_path / "journal.csv")
    eng = _Eng(acc)
    assert Recon(tmp_path).run(eng, 1.0)[0]["ok"]
    for i in range(1000):                    # сетка: лот и выход на шаге −2% — итог ~0.5453
        px = 1.83192 - i * 1e-5
        q = 15.107596
        acc.fill("grid_a5", "NEAR", -q, px, True, "сетка шорт")
        acc.fill("grid_a5", "NEAR", q, px * 0.98, True, "grid buy −2%")
    res, ev = Recon(tmp_path).run(eng, 2.0)
    assert res["ok"] and not ev, res["detail"]
