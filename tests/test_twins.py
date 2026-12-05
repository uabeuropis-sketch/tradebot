"""Двойники основного портфеля: одно изменённое правило, тот же код, честное правило выбора (1.12.2026)."""
import json
from datetime import datetime, timezone

from test_lab import _market

from tradebot.crypto import brain, twins


def test_twins_run_and_restore_brain(tmp_path):
    # 01.12: все 10 двойников — на живом отрезке, окно истории — на двух (так тест в 5 раз быстрее: на занятом
    # однопроцессорном сервере полный прогон тестов перед обновлением не укладывался по времени)
    _market(tmp_path / "m", hours=2600)
    since = datetime.fromtimestamp(1_700_000_400 + 2400 * 3600, timezone.utc).strftime("%Y-%m-%d")
    cap = brain.NET_CAP
    res = twins.run(tmp_path / "m", since=since, windows=0)
    assert brain.NET_CAP == cap                                   # прогон не меняет настоящий мозг
    assert set(res["live"]) == set(twins.VARIANTS) and all("ret" in v for v in res["live"].values())
    t = twins.text(res)
    assert "как сейчас" in t and "без запрета «конфликт»" in t
    two = {k: twins.VARIANTS[k] for k in ("base", "A")}
    res = twins.run(tmp_path / "m", since=since, windows=1, variants=two)
    assert brain.NET_CAP == cap
    assert res["windows"] and {"base", "A"} <= set(res["windows"][0])


def test_verdict_needs_live_and_history():
    w = {"base": {"month": 0.01, "dd": -0.2}, "A": {"month": 0.03, "dd": -0.21}}
    res = {"live": {"base": {"ret": 0.0, "dd": -0.05}, "A": {"ret": 0.02, "dd": -0.06}}, "windows": [w, w, dict(w)]}
    assert twins.verdict(res, "A").startswith("✅")
    res["windows"] = [{"base": w["base"], "A": {"month": 0.0, "dd": -0.4}}] * 3   # на истории хуже
    assert twins.verdict(res, "A").startswith("⏳")
    res["live"]["A"]["ret"] = -0.01
    assert twins.verdict(res, "A").startswith("❌")


def test_nightly_writes_files(tmp_path):
    _market(tmp_path / "m", hours=1700)
    since = datetime.fromtimestamp(1_700_000_400 + 1600 * 3600, timezone.utc).strftime("%Y-%m-%d")
    out = twins.nightly(tmp_path / "m", tmp_path / "arena", since=since, windows=0)
    assert "Двойники" in out
    d = tmp_path / "arena" / "lab"
    assert json.loads((d / "twins.json").read_text())["live"]["base"] and (d / "twins.md").exists()


def test_v1_twin_runs_old_strategy_and_restores_env(tmp_path, monkeypatch):
    """1.12 Р-7: двойник V1 — целиком стратегия v1 (лесенка есть), настройки сервера после прогона прежние."""
    import os

    from tradebot.crypto.engine import Engine
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    monkeypatch.setenv("BRAKE_HALF_DD", "0.15")
    _market(tmp_path / "m", hours=1700)
    seen = []
    orig = Engine.__init__

    def spy(self, *a, **k):
        orig(self, *a, **k)
        seen.append((self.strategy, self.cfg.brake_half_dd, [b.name for b in self.bots]))
    monkeypatch.setattr(Engine, "__init__", spy)
    r = twins.replay(tmp_path / "m", 1_700_000_400 + 1600 * 3600, twins.VARIANTS["V1"][1])
    assert "ret" in r and seen[0][0] == "v1" and seen[0][1] == 0.30 and "ladder" in seen[0][2]
    assert os.environ["MAIN_STRATEGY"] == "v2" and os.environ["BRAKE_HALF_DD"] == "0.15"
    assert "MAIN_ADAPT" not in os.environ


def test_nightly_saves_partial_after_live(tmp_path, monkeypatch):
    """04.12 П-010: прогон прервался после живого отрезка — twins.json уже есть с пометкой partial."""
    _market(tmp_path / "m", hours=1700)
    since = datetime.fromtimestamp(1_700_000_400 + 1600 * 3600, timezone.utc).strftime("%Y-%m-%d")
    real = twins.run

    def broken(*a, on_step=None, **k):
        out = {"since": since, "live": {"base": {"ret": 0.0, "dd": 0.0}}, "windows": [], "variants": {"base": "как сейчас"}}
        on_step(out)
        raise TimeoutError("служба остановлена по таймауту")
    monkeypatch.setattr(twins, "run", broken)
    try:
        twins.nightly(tmp_path / "m", tmp_path / "arena", since=since, windows=4)
    except TimeoutError:
        pass
    r = json.loads((tmp_path / "arena" / "lab" / "twins.json").read_text())
    assert r["partial"] is True and r["live"]["base"] and r["windows_planned"] == 4
    monkeypatch.setattr(twins, "run", real)


def test_replay_survives_coin_without_history(tmp_path, monkeypatch):
    """05.12 (#542): монета ядра без истории (TradFi XAU — пустой файл, новый листинг — свечи только в конце)
    обнуляла пересечение шкалы — прогон «мало свечей», history-gate падал на всех PR. Теперь шкала — по монетам
    с полной историей, новая монета торгует с первой своей свечи."""
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    _market(tmp_path / "m", hours=1700)
    from tradebot.crypto.config import CryptoConfig
    coins = CryptoConfig().coins
    (tmp_path / "m" / "XAU.csv").write_text("t,open,high,low,close\n")               # TradFi: файла истории нет
    late = (tmp_path / "m" / f"{coins[0]}.csv").read_text().splitlines()
    new = tmp_path / "m" / "NEWC.csv"
    new.write_text("\n".join([late[0]] + late[-50:]) + "\n")                          # листинг: последние 50 ч
    monkeypatch.setenv("CORE_CTA_COINS", "XAU,NEWC")
    r = twins.replay(tmp_path / "m", 1_700_000_400 + 1600 * 3600, twins.VARIANTS["V1"][1] | {"env": {"MAIN_STRATEGY": "v2"}})
    assert "error" not in r and "ret" in r
