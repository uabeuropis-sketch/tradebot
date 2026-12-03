# Сервер: версия и настройки

- Стоит версия: 7abb0591649e; отклонённых версий: 21
- Службы и таймеры из репозитория ставятся сами: да
- Команда замены ключей tradebot-key: есть

```
⚙️ Настройки

Из репозитория (config/settings.env, меняет Claude):
  ALERTS_TO_GROUP = off
  ALPACA_CRYPTO_MIRROR = off
  ARENA_CHART_SHARE = 0.003
  ARENA_TRADE_ALERTS = off
  BOOK_W_DOWN_BREAKOUT = 0.35
  BOOK_W_DOWN_GRID = 0.2
  BOOK_W_DOWN_TREND = 0.45
  BRAIN_NET_CAP = 0.25
  BRAKE_HALF_DD = 0.15
  BRAKE_STOP_DD = 0.20
  CODEX_EXP_SINCE_MAIN = ladder=2026-12-02T00:00
  COUNCIL = on
  COUNCIL_AI = on
  CRITIC = off
  CRYPTO_COINS = SOL,DOGE,PEPE,ETH,BNB,SKY,ZEC,SEI,INJ,NEAR
  CRYPTO_GRID_COINS = SOL,DOGE,PEPE,ETH,BNB,XRP,ADA,LINK,AVAX,SUI,SKY,ZEC,SEI,INJ,ICP,FET,NEAR,OP,TIA,ARB
  CRYPTO_NO_CONFLICT = on
  DESK_CONFIRM_H = 6
  GOLDEN_BOOK_GATE = on
  GOLDEN_BOOK_RISK = 0.02
  GOLDEN_RISK = 0.01
  GOLDEN_RISK_GRID = 0.01
  GRID_BREADTH_FLIP = on
  GRID_DESK_CLOSE = on
  GRID_START_LOTS = 5
  GROUP_FEED = on
  LAB = timer
  MAIN_GUARD_BE_TREND = 2
  MAIN_HALF_DD = on
  MAIN_STRATEGY = v2
  OVERSIGHT_SILENCE_H = 4
  PROFIT_LOCK_MAIN = off
  SCHOOL = on
  SCHOOL_SHARE = 0.20
  TELEGRAM_GROUP_CHAT_ID = -5316192564
  TELEGRAM_PARTNER_CHAT_IDS = 293180331
  UTIL_MIN = 0.9
  WS_BYBIT = on

Только на сервере (.env):
  ALPACA_API_KEY = задан, скрыт
  ALPACA_CRYPTO_API_KEY = задан, скрыт
  ALPACA_CRYPTO_SECRET = задан, скрыт
  ALPACA_PAPER = true
  ALPACA_SECRET_KEY = задан, скрыт
  ANTHROPIC_API_KEY = задан, скрыт
  BUDGET_S1 = 1000
  BUDGET_S2 = 1000
  BUDGET_S3 = 1000
  BUDGET_S4 = 1000
  BUDGET_S5 = 1000
  BYBIT_DEMO_API_KEY = задан, скрыт
  BYBIT_DEMO_SECRET = задан, скрыт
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

В .env устарело (действует значение из репозитория): BRAKE_HALF_DD, BRAKE_STOP_DD
```