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
