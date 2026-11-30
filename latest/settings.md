# Сервер: версия и настройки

- Стоит версия: f95afc057931; отклонённых версий: 1
- Службы и таймеры из репозитория ставятся сами: да
- Команда замены ключей tradebot-key: есть

```
⚙️ Настройки

Из репозитория (config/settings.env, меняет Claude):
  ARENA_CHART_SHARE = 0.003
  BRAIN_NET_CAP = 0.25
  COUNCIL = on
  COUNCIL_AI = on
  CRITIC = off
  MAIN_FREEZE_UNTIL = 2026-12-28
  TELEGRAM_GROUP_CHAT_ID = -5316192564
  TELEGRAM_PARTNER_CHAT_IDS = 293180331

Только на сервере (.env):
  ALPACA_API_KEY = задан, скрыт
  ALPACA_PAPER = true
  ALPACA_SECRET_KEY = задан, скрыт
  ANTHROPIC_API_KEY = задан, скрыт
  BRAKE_HALF_DD = 0.30
  BRAKE_STOP_DD = 0.50
  BUDGET_S1 = 1000
  BUDGET_S2 = 1000
  BUDGET_S3 = 1000
  BUDGET_S4 = 1000
  BUDGET_S5 = 1000
  CRYPTO_LEVERAGE = 4
  CRYPTO_MODE = paper
  CRYPTO_PAPER_CAPITAL = 10000
  CRYPTO_TELEGRAM_BOT_TOKEN = НЕ ЗАДАН
  LIVE_TRADING_CONFIRMED = no
  OPENAI_API_KEY = задан, скрыт
  REPORTS_REPO = git@github.com:uabeuropis-sketch/tradebot.git
  REPORT_HOUR_UTC = 1
  TELEGRAM_ALLOWED_CHAT_ID = ***
  TELEGRAM_BOT_TOKEN = задан, скрыт
```