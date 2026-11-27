# Бесплатные данные для предварительного бэктеста (скачаны 26.11.2026)
Из облака Claude Yahoo, Coinbase, Binance закрыты, поэтому взяты публичные CSV с GitHub:
- `kr/` — github.com/ArjunDivecha/Kronos (data/ETF, data/Sector, data/SP500): дневные бары, скорректированы на сплиты и дивиденды. SPY/QQQ, 11 секторных ETF, 11 из 20 акций S2. До 10.04.2026.
- `bb/` — github.com/fja05680/brownbear (symbol-cache): все 20 акций S2, 2019-01 … 2026-08-28, OHLC скорректированы по Adj Close.
- `cr/` — github.com/PXLabs-code/crypto-market-indicators: BTC/ETH спот (Binance, пары к USDT) 2017-08 … 2026-11-25 и индекс Fear&Greed 2018-02 … 2026-11-25.
Это сторонние сборки, их никто не проверял. Окончательный бэктест — на данных Alpaca.
