"""Systematic trading bot: stocks/ETFs + crypto spot via Alpaca, Telegram control."""

# v1.16: несекретные настройки из config/settings.env (их меняет Claude коммитом) поверх .env.
# Секреты и предохранители денег берутся только из .env на сервере, см. tradebot/repo_settings.py.
from tradebot import repo_settings as _repo_settings  # noqa: E402

_repo_settings.apply()
