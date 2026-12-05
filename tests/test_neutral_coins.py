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


def test_core_relval_small_leg_lifted_to_min_leg(tmp_path, monkeypatch):
    """05.12 10:45 NY: relval ядра с капиталом ~$760 и риском 0,5% давал ногу ~$60 < $200 и молча не слал её.
    Нога поднимается до порога, если её риск до стопа ≤ закона сделки от счёта и в пределах места рукава."""
    from tradebot.crypto import drills
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    monkeypatch.setenv("CORE_NEUTRAL_SHARE", "0.10")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, drills._bars(300))
    e.prices = {c: e.hist[c][-1].close for c in e.all_coins}
    e.now = e.hist["BTC"][-1].t + 3600
    rb = next(b for b in e.bots if b.name == "relval")
    ctx = e._ctx("relval", "SOL")
    ctx.can_open = True
    px = e.prices["SOL"]
    assert rb.size_usd(ctx, px, px * 0.94) < 200                 # сама по риску нога мельче порога
    monkeypatch.setattr(e.brain, "review", lambda *a, **k: (a[2], "одобрено", ""), raising=False)
    sent = []
    monkeypatch.setattr(e.account, "fill", lambda bot, coin, q, p, *a, **k: sent.append(abs(q) * p) or p)
    e.account.last_filled = True
    rb.enter("SOL", 1, px, px * 0.94, px * 1.2, ctx, "тест")
    assert sent and abs(sent[0] - 200) < 1e-6
