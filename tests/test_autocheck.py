"""Е-4: мозг сам проходит чекап У1, когда Центр молчит."""
import json
from collections import Counter
from types import SimpleNamespace

from tradebot.crypto import autocheck


class _Acc:
    def equity(self, p):
        return 10_000.0

    def notional(self, p):
        return 5_100.0


def _eng(tmp_path):
    return SimpleNamespace(prices={"BTC": 1.0}, account=_Acc(), persist=False,
                           cfg=SimpleNamespace(state_dir=tmp_path),
                           brain=SimpleNamespace(starve={"grid": {10**9: (4, 3, Counter({"план мозга": 3}))}}),
                           _reflow_prev={"grid"})


def test_report_goes_to_group_only_when_center_silent(tmp_path, monkeypatch):
    from tradebot.crypto import utilization
    monkeypatch.setattr(utilization, "load", lambda eng: 0.37)     # 05.12 одна норма — доля риск-бюджета
    now = 1_796_331_000.0
    (tmp_path / "speed.json").write_text(json.dumps({"t": now - 30, "price_max_1h": 0.2, "loop_max_1h": 3.1}))
    (tmp_path / "mirror_bybit.json").write_text(json.dumps({"positions": 20, "stops": 19, "unprotected": ["DOGE"],
                                                            "errors": 0, "queue": 0, "connected": True}))
    (tmp_path / "think.json").write_text(json.dumps({"spent": 3.97}))
    # Центр писал отчёт 2 ч назад — молчит
    (tmp_path / "journal_seen.txt").write_text("outbox/2026-12-03-1900-report.md\n")
    txt = autocheck.step(tmp_path, _eng(tmp_path), now)
    assert txt and "вместо Центра" in txt
    assert "в рынке 37% риск-бюджета" in txt         # норма — риск-бюджет (карточка Станислава 05.12)
    assert "деньги в сделках $5,100" in txt          # деньги — справочно рядом, из книги позиций
    assert "БЕЗ СТОПА: DOGE" in txt and txt.index("🔴") < txt.index("✅")   # красные первыми
    assert "Т12" in txt and "Т15–Т17" in txt
    saved = json.loads((tmp_path / "autocheck.json").read_text())
    assert saved["silent"] and len(saved["items"]) == 14
    # раньше срока повтор не шлёт
    assert autocheck.step(tmp_path, _eng(tmp_path), now + 60) is None


def test_center_active_writes_file_but_stays_quiet(tmp_path):
    now = 1_796_331_000.0
    (tmp_path / "journal_seen.txt").write_text("outbox/2026-12-03-2045-act.md\n")   # 20:45 UTC
    now = 1_796_331_000.0                                                            # 20:50 UTC
    assert autocheck.step(tmp_path, _eng(tmp_path), now) is None
    saved = json.loads((tmp_path / "autocheck.json").read_text())
    assert saved["silent"] is False and saved["center_ago_min"] < 45


def test_arena_engine_skipped(tmp_path):
    e = _eng(tmp_path)
    e.arena_names = {}
    assert autocheck.step(tmp_path, e, 1_796_331_000.0) is None
