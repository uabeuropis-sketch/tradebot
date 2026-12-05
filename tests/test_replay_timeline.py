"""05.12 сторож класса «одна монета обнуляет прогон истории» (PR 542 → history-gate без итога у всех PR)."""
from tradebot.crypto import replay


def test_coin_without_bars_or_with_exchange_hours_does_not_cut_the_timeline():
    crypto = set(range(0, 100 * 3600, 3600))
    stamps = {"BTC": crypto, "ETH": crypto,
              "XAU": set(),                                   # пустой файл истории TradFi
              "EURUSD": {t for t in crypto if t < 50 * 3600}}  # часы своей биржи (выходные)
    assert replay.timeline(stamps) == sorted(crypto)


def test_new_crypto_listing_without_history_is_skipped_not_fatal():
    crypto = set(range(0, 10 * 3600, 3600))
    assert replay.timeline({"BTC": crypto, "NEWCOIN": set()}) == sorted(crypto)
    assert replay.timeline({"XAU": set()}) == []
