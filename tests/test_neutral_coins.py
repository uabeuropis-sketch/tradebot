"""05.12: нейтральная корзина ядра (relval) — на своих монетах вне направленных книг (CORE_NEUTRAL_COINS в settings.env).
Без них в падении все монеты ядра заняты шортами, лонг-ног нет, пары n=0 — нейтраль 0 при доле 10%."""
from pathlib import Path


def _settings() -> dict:
    out = {}
    for ln in (Path(__file__).resolve().parents[1] / "config" / "settings.env").read_text().splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#") and "=" in ln:
            k, v = ln.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def test_core_neutral_has_own_coins_outside_core():
    s = _settings()
    nc = [c.strip() for c in s.get("CORE_NEUTRAL_COINS", "").split(",") if c.strip()]
    core = {c.strip() for c in s.get("CRYPTO_COINS", "").split(",") if c.strip()}
    k = int(s.get("CORE_NEUTRAL_K", "2"))
    free = [c for c in nc if c not in core and c != "BTC"]
    assert len(free) >= 4 * k, "нейтрали нужно ≥2k монет на каждую сторону вне монет ядра"


def test_relval_core_bot_uses_neutral_coins(tmp_path, monkeypatch):
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    monkeypatch.setenv("CORE_NEUTRAL_SHARE", "0.10")
    monkeypatch.setenv("CORE_NEUTRAL_COINS", "XRP,ADA,AVAX,LINK,LTC,SUI")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    rb = next(b for b in e.bots if b.name == "relval")
    assert {"XRP", "ADA", "BTC"} <= set(rb.coins) and "SOL" not in rb.coins
    assert "XRP" in e.all_coins                                   # история и цены для нейтрали грузятся
