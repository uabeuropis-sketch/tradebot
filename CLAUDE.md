# CLAUDE.md — инструкции для Claude Code

Проект: систематический трейдинг-бот Станислава (акции/ETF + крипто-спот) через Alpaca,
управление через Telegram. Общение со Станиславом — по-русски, на «ты».

## С чего начать
1. `docs/HANDOFF.md` — текущий статус, решения, следующие шаги (читать первым).
2. `docs/trading-knowledge-base.md` — рынок, исследования, стратегии S1–S6, риск, критерии отбора.
После важных решений дописывай их в журнал решений в HANDOFF.md.
- Если правила в коде расходятся с базой знаний — спроси, не меняй молча.

## Жёсткие правила (не нарушать без явного «да» Станислава в чате)
1. `ALPACA_PAPER=true` по умолчанию. Код живой торговли требует ДВУХ флагов:
   `ALPACA_PAPER=false` И `LIVE_TRADING_CONFIRMED=yes` в .env.
2. Для акций (Alpaca): без плеча, без шортов, без опционов/фьючерсов.
   Исключение: бумажный счёт Alpaca, Станислав 29.11.2026 разрешил шорты и плечо (лимиты Alpaca 4x днём / 2x на ночь), см. docs/STOCKS_RU.md. Живые деньги — нет.
   Для крипто-пакета `tradebot/crypto` Станислав 26.11.2026 разрешил фьючерсы, шорты и плечо до 4x (потолок в коде).
   Крипто сейчас только бумага: `CRYPTO_MODE=live` не запускается. Плечо на живых деньгах ступенями 2x → 3x → 4x, каждая по «да».
   Менять стратегию только по `docs/STRATEGY_PROCESS_RU.md`.
3. Риск на сделку ≤ 1% корзины (макс 2%); просадка корзины −15% → корзина в кэш и на паузу, перезапуск только вручную (`/resume_basket`);
   дневной убыток по всем корзинам −3% → пауза всего бота.
4. Ключи только в `.env` (в .gitignore). Никогда не печатать их в лог/чат.
5. Telegram выполняет управляющие команды только от `TELEGRAM_ALLOWED_CHAT_ID`. Партнёры (`TELEGRAM_PARTNER_CHAT_IDS`, с 28.11.2026 по просьбе Станислава)
   смотрят и спрашивают ИИ, а их управляющие команды идут владельцу заявкой (/approve N). Зрители только смотрят.
6. Любая новая стратегия: бэктест с издержками → walk-forward → paper 4–8 недель → live $1 000.
7. Не исполнять сигналы из Telegram-каналов и не торговать свежие мемкоины (pump.fun и т.п.).

## Структура
- `tradebot/data.py` — загрузка дневных баров (Alpaca) + кэш CSV + синтетика для тестов
- `tradebot/indicators.py` — SMA, RSI, ATR, Donchian, моментум
- `tradebot/strategies/` — S1–S5, каждая отдаёт целевые веса (date × symbol), только по прошлым данным
- `tradebot/regime.py` — фильтр режима крипты (стейблкоины DefiLlama, Fear&Greed)
- `tradebot/risk.py` — размер позиции, стоп корзины, дневной лимит
- `tradebot/backtest.py` — бэктест по целевым весам, издержки, метрики
- `tradebot/broker.py` — Alpaca (paper по умолчанию), ребаланс к целевым весам
- `tradebot/telegram_bot.py` — /status /report /pause /resume /kill
- `tradebot/journal.py` — журнал сделок (CSV; позже Google Sheets)
- `scripts/` — запуск бэктеста и ежедневного цикла
- `tradebot/crypto/` — крипто-боты на бумаге: `strategies.py` (4 бота), `engine.py` («мозг»), `paper.py` (бумажный счёт),
  `market.py` (цены Coinbase), `panel.py` (пульт Telegram), `replay.py` (прогон на истории),
  `brain.py` (контролёр: одобряет/урезает/отклоняет каждую заявку, см. docs/BRAIN_RU.md), `review.py` (ежедневный разбор),
  `tradedb.py` (база закрытых сделок со свечами и контекстом для разборов и моделей, в отчётах `tradedb/`),
  `learn.py` (ученик) и `council.py` (совет отделов с председателем; сам меняет только арену в белом списке, docs/COUNCIL_RU.md),
  `braindb.py` (единая база мозга brain.db с копией в отчётах) и `school.py` (центр обучения: реестр гипотез, математика входов, журнал обучения),
  `postmortem.py` (разбор каждой закрытой сделки с уроком), `watchdog.py` (дежурный по данным и сбоям, /health),
  `riskoffice.py` (риск-офис: весь портфель, перекос, стресс BTC ±10%, /risk; пока только отчёт и тревога),
  `lab.py` + `scripts/lab.py` (отдел развития: ночью в 2:00 UTC прогон вариантов выхода на году истории, обучение 2/3 + проверка 1/3, кандидаты совету); тренажёр: все сделки базовых ботов на истории → `lab/history_trades.csv`),
  `desks.py` (отделы-аналитики по каждой сделке, точность отделов, база знаний бот × режим, карта «режим → боты», /desks),
  `virtual.py` (виртуальные сделки по отказам мозга), `coinbook.py` (база поведения монет арены, /coins; на арене 34 монеты и быстрые копии на 15/5-мин свечах `*_m15`/`*_m5`), `progress.py` (ежедневный отчёт о строительстве модели, /model; комментарий Центра — `docs/CENTER_DAILY_RU.md`),
  `sentinel.py` + `scripts/sentinel.py` (сторож раз в минуту отдельным процессом: стоп-дублёр, тревога и перезапуск при зависании, пульс в ветку heartbeat; внешний сторож — `.github/workflows/heartbeat.yml`, docs/SENTINEL_RU.md)
- `tradebot/ta.py` (теханализ: индикаторы, свечные модели, уровни, фигуры), `tradebot/quant.py` (метрики, PSR/дефлированный Шарп,
  Монте-Карло, Хёрст, режим рынка, walk-forward, логистическая регрессия), `tradebot/crypto/derivs.py` (фандинг/OI Hyperliquid, DVOL Deribit,
  стакан Coinbase, страх/жадность), `tradebot/crypto/insight.py` (/market, /ta, база признаков `features.csv` раз в час). См. docs/TOOLS_RU.md.
  Это данные и подсказки: в правила ботов — только через docs/STRATEGY_PROCESS_RU.md.
- Выходы из позиций мозг не блокирует никогда. Новые проверки добавлять в `Brain._check_open` с тестом.
- `tradebot/crypto/export.py` + `scripts/export_reports.py` — раз в час отчёты в ветку `reports` репозитория (только белый список файлов, секреты вычищаются)
- `tradebot/selfupdate.py` + `scripts/self_update.py` — сервер раз в 10 мин (до tradebot-setup — 30) ставит новый `main`: тесты → установка → проверка → откат.
  Значит, всё, что попало в `main`, через 10–30 минут торгует. В `main` только код с зелёными тестами и по `docs/STRATEGY_PROCESS_RU.md`.
- `config/settings.env` — несекретные настройки сервера (Id чатов, лимиты, расписания, вкл/выкл ботов), главнее .env;
  меняешь коммитом в `main`, сервер применяет сам через ≤10 мин. Секреты и предохранители денег — только .env (`tradebot/repo_settings.py`).
  Изменения торговли (плечо, доли, стопы) и там только по `docs/STRATEGY_PROCESS_RU.md` и «да» Станислава.
  Службы/таймеры из `deploy/` ставит помощник root (`deploy/tradebot-apply-units`, белый список). Ключи: `tradebot-key` на сервере.
- `scripts/run_crypto.py` — круглосуточный цикл крипто-ботов; `deploy/tradebot-crypto.service` — systemd

## Команды
```
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q                       # тесты на синтетике
python scripts/run_backtest.py --synthetic   # проверка без ключей
python scripts/run_backtest.py --start 2016-01-01   # реальные данные (нужны ключи Alpaca)
python scripts/run_daily.py --dry-run     # что бот сделал бы сегодня, без заявок
python scripts/run_telegram.py            # запустить Telegram-пульт (акции)
python scripts/run_crypto.py              # крипто-боты на бумаге + их пульт
```

## Ближайшие задачи (TODO)
- [ ] Прогнать бэктест S1–S5 на реальных данных 2016–2026 (крипта 2018–2026), отчёт в `reports/`
- [ ] Walk-forward (обучение 3 года / тест 1 год, скользящее окно)
- [ ] Подключить потоки BTC-ETF (Farside) и funding/ликвидации (Coinglass) в regime.py
- [ ] Журнал в Google Sheets
- [ ] Деплой на VPS: инструкция `docs/SERVER_GUIDE_RU.md`
- [ ] Крипто: 4–8 недель бумаги, недельные разборы, потом живой брокер Coinbase (только по «да»)
