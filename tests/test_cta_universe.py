"""05.12: CTA ядра на широкой вселенной (CORE_CTA_COINS), отдельно от корзины нейтрали; TradFi — только известные тикеры."""
from pathlib import Path

from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine


def test_core_cta_takes_extra_coins_and_tradfi(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    monkeypatch.setenv("CORE_CTA_SHARE", "0.20")
    monkeypatch.setenv("CORE_CTA_COINS", "ETC,HBAR,XAU,NOPE_TF")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    cb = next(b for b in e.bots if b.name == "cta")
    assert {"ETC", "HBAR", "XAU"} <= set(cb.coins)
    assert "ETC" in e.all_coins and "XAU" in e.all_coins


def test_settings_cta_and_neutral_universes_do_not_overlap():
    s = {}
    for ln in (Path(__file__).resolve().parents[1] / "config" / "settings.env").read_text().splitlines():
        if ln.strip() and not ln.startswith("#") and "=" in ln:
            k, v = ln.split("=", 1)
            s[k.strip()] = {c.strip() for c in v.split(",") if c.strip()}
    assert not (s.get("CORE_CTA_COINS", set()) & s.get("CORE_NEUTRAL_COINS", set()))
