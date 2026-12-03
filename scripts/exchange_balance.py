"""Выставить баланс ДЕМО-счёта Bybit (обнуление 04.12.2026: все счета с одинаковых $10 000).

На сервере (под пользователем ботов, из папки проекта):
    .venv/bin/python scripts/exchange_balance.py           # показать баланс демо
    .venv/bin/python scripts/exchange_balance.py 10000     # выставить ровно 10 000 USDT

Работает только с демо-адресом Bybit (bybit_mirror.DEMO_URL) и ключом из .env (BYBIT_DEMO_*). Позиции не трогает:
перед обнулением основного счёта их закрывает сам основной счёт, а зеркало повторяет закрытия на бирже.
Bybit принимает изменение демо-баланса не чаще раза в минуту и не больше 100 000 USDT за раз — скрипт ждёт сам.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tradebot.crypto import config as _cfg  # noqa: E402,F401  (загружает .env)
from tradebot.crypto.bybit_mirror import from_env  # noqa: E402


def main(argv: list[str]) -> int:
    m = from_env(Path("."))
    if m is None:
        print("Нет ключа демо Bybit в .env: сначала tradebot-key bybit")
        return 1
    if not argv:
        res = m._req("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED", "coin": "USDT"})
        for acc in res.get("list", []):
            print(f"Демо Bybit: капитал {acc.get('totalEquity')} USD, "
                  + ", ".join(f"{c.get('coin')} {c.get('walletBalance')}" for c in acc.get("coin", [])))
        return 0
    try:
        usd = float(argv[0])
    except ValueError:
        print("Сумма числом, например: 10000")
        return 1
    print(m.set_balance(usd))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
