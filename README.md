# tradebot

Систематический трейдинг-бот Станислава: акции, ETF и крипто-спот через Alpaca (по умолчанию paper), управление из Telegram.
Правила и стратегии взяты из базы знаний в проекте claude.ai «Инвестиции» (`claude/trading-knowledge-base.md`).

## Запуск на Mac
1. Распакуй архив в `~/Projects/tradebot`.
2. В Терминале:
   ```
   cd ~/Projects/tradebot
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env        # потом впиши ключи в текстовом редакторе
   python -m pytest -q
   python scripts/run_backtest.py --synthetic
   ```
3. В той же папке запусти Claude Code командой `claude`. Он прочитает `CLAUDE.md` и продолжит работу с того же места.

## Стратегии
| ID | Стратегия | Рынок |
|---|---|---|
| s1 | ETF-тренд: SMA200 на SPY/QQQ | акции |
| s2 | Откат в тренде: RSI(2) на крупных акциях | акции |
| s3 | Ежемесячная ротация секторных ETF | акции |
| s4 | Крипто-тренд: пробой Donchian плюс фильтр потоков денег | крипта |
| s5 | Покупка на капитуляции при экстремальном страхе | крипта |

## Безопасность
- По умолчанию paper. Для живой торговли нужно `ALPACA_PAPER=false` **и** `LIVE_TRADING_CONFIRMED=yes`.
- Telegram-бот принимает команды только из твоего chat ID. `/kill` перед закрытием всех позиций просит подтверждение.
- Файл `.env` и ключи никому не отправляй, мне тоже.
