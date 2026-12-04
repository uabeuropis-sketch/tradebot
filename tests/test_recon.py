"""Ежечасная сверка счёта с журналом исполнений (Д-57, 01.12)."""
from tradebot.crypto import alertq
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.recon import Recon
from tests.test_crane import prep


def test_recon_catches_new_mismatch_only(tmp_path):
    e = prep(Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=True))
    px = e.prices["SOL"]
    e.account.sleeves["grid"].pos("ETH").qty = 0.5          # старое расхождение до запуска сверки — не наказываем
    r = Recon(tmp_path)
    res, ev = r.run(e, 1.0)
    assert res["ok"] and not ev
    e.account.fill("trend", "SOL", 3.0, px, False, "тест")
    e.account.fill("trend", "SOL", -1.0, px * 1.01, False, "тест")
    res, ev = Recon(tmp_path).run(e, 2.0)                   # с диска, читает журнал с места прошлой сверки
    assert res["ok"], res
    e.account.sleeves["trend"].pos("SOL").qty += 0.7         # позиция изменилась мимо журнала
    res, ev = Recon(tmp_path).run(e, 3.0)
    assert not res["ok"] and "trend SOL" in res["detail"] and ev
    assert "С1" in alertq.capture(tmp_path, ev[0], 3.0)
    res, ev2 = Recon(tmp_path).run(e, 4.0)
    assert not ev2                                          # одна и та же тревога — один раз


def test_recon_ignores_dust_after_close(tmp_path):
    """02.12: закрытие позиции командой Центра оставило по журналу пыль 4e-9 BNB — это не расхождение."""
    e = prep(Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=True))
    r = Recon(tmp_path)
    assert r.run(e, 1.0)[0]["ok"]
    e.account.sleeves["grid"].pos("SOL").qty += 1e-7         # пыль: доли цента
    res, ev = Recon(tmp_path).run(e, 2.0)
    assert res["ok"] and not ev, res


def test_recon_readded_bot_starts_from_base(tmp_path):
    """04.12 Т-679: бот снят с открытыми позициями и через двое суток возвращён с чистым счётом — его прошлое в журнале
    не расхождение; новая разница по нему после возвращения ловится как обычно."""
    from tradebot.crypto.paper import Sleeve
    e = prep(Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=True))
    px = e.prices["SOL"]
    e.account.fill("grid", "SOL", 2.0, px, False, "тест")    # открыта позиция
    assert Recon(tmp_path).run(e, 1.0)[0]["ok"]
    gone = e.account.sleeves.pop("grid")                    # бот снят: рукав пропал без строк закрытия
    assert Recon(tmp_path).run(e, 2.0)[0]["ok"]
    e.account.sleeves["grid"] = Sleeve(capital=gone.capital)  # вернули с чистым счётом
    res, ev = Recon(tmp_path).run(e, 3.0)
    assert res["ok"] and not ev, res
    e.account.sleeves["grid"].pos("ETH").qty = 0.3          # а вот новое расхождение после возвращения — тревога
    res, ev = Recon(tmp_path).run(e, 4.0)
    assert not res["ok"] and "grid ETH" in res["detail"]


def test_recon_dust_on_coin_without_engine_price(tmp_path):
    """04.12 В10: монета охотника (GRASS) закрыта и выпала из цен движка — пыль 3,5e-06 по цене журнала не расхождение."""
    e = prep(Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=True))
    e.prices["GRASS"] = 1.0
    e.account.fill("grid", "GRASS", -5.0, 1.0, False, "тест")
    e.account.fill("grid", "GRASS", 5.0, 0.99, False, "тест")
    r = Recon(tmp_path)
    assert r.run(e, 1.0)[0]["ok"]
    e.prices.pop("GRASS")                                   # монета больше не в ценах движка
    e.account.sleeves["grid"].pos("GRASS").qty += 3.5e-6    # пыль округления
    res, ev = Recon(tmp_path).run(e, 2.0)
    assert res["ok"] and not ev, res
    e.account.sleeves["grid"].pos("GRASS").qty += 2.0       # настоящее расхождение по той же монете ловится
    res, ev = Recon(tmp_path).run(e, 3.0)
    assert not res["ok"] and "GRASS" in res["detail"]



def test_recon_dust_closed_coin_no_price_anywhere(tmp_path):
    """04.12 В10: журнал прочитан до правки — цены монеты нет ни в движке, ни в состоянии сверки; закрытая позиция с
    остатком 3,5e-06 — пыль."""
    e = prep(Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=True))
    r = Recon(tmp_path)
    assert r.run(e, 1.0)[0]["ok"]
    r.st["qty"]["grid|GRASS"] = -3.5e-6                     # журнал помнит пыль, счёт закрыт, цены нет
    r._save()
    res, ev = Recon(tmp_path).run(e, 2.0)
    assert res["ok"] and not ev, res
