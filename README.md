# Отчёты торговых ботов (paper)

Обновляется сервером раз в час. Ключей и .env здесь нет.
- `latest/summary.md` — сводка
- `latest/journal.csv` — сделки
- `latest/decisions.csv` — решения мозга
- `latest/chat.csv` — переписка с ботом в Telegram, `latest/requests.csv` — заявки партнёра, `latest/feedback.csv` — его вечерние отзывы, `latest/survey.csv` — его ответы о стратегиях
- `latest/state.json` — состояние счёта
- `latest/service_log.txt` — последние строки журнала службы
- `tradedb/{main,arena}/` — база закрытых сделок: `index.csv` (строка на сделку) и `ГГГГ-ММ/<№>.json` (исполнения, причины, слово мозга, свечи до и после, контекст рынка), `<№>.png` — картинка
- `learn/{main,arena}/` — ученик: разрез по обстановке, правила, выходы, гипотезы, конспект `notes.md`
- `brain/` — единая база мозга `brain.db.gz` (SQLite), реестр гипотез `hypotheses.csv`, журнал обучения `lessons.md`
- `council/` — совет Центра принятия решений: доклады отделов и решение за каждый день, `council.json`
