"""Пачка вливаний (scripts/batch_gate.py): пачка хуже main — деление пополам находит виновный PR."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("batch_gate", Path(__file__).resolve().parents[1] / "scripts" / "batch_gate.py")
bg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bg)


def _fake(monkeypatch, bad: set, pair: set = frozenset()):
    built = {}

    def build(tree, prs):
        built[str(tree)] = list(prs)
        return list(prs), []

    def score(tree, data):
        prs = set(built[str(tree)])
        hit = bool(prs & bad) or (pair and pair <= prs)
        m = 0.0 if hit else 0.03
        return {w: {"month": m, "dd": -0.1} for w in ("IS", "OOS")}

    monkeypatch.setattr(bg, "build", build)
    monkeypatch.setattr(bg, "score", score)
    monkeypatch.setattr(bg, "drop", lambda tree: None)


def test_worse_uses_tolerance():
    base = {w: {"month": 0.03} for w in ("IS", "OOS")}
    assert not bg.worse(base, {w: {"month": 0.029} for w in ("IS", "OOS")})
    assert bg.worse(base, {"IS": {"month": 0.03}, "OOS": {"month": 0.02}})


def test_culprit_found_by_halving(monkeypatch, tmp_path):
    _fake(monkeypatch, bad={7})
    base = {w: {"month": 0.03} for w in ("IS", "OOS")}
    assert bg.culprits([3, 5, 7, 9], "d", base, tmp_path) == [7]


def test_pair_conflict_blames_both(monkeypatch, tmp_path):
    _fake(monkeypatch, bad=set(), pair={3, 9})
    base = {w: {"month": 0.03} for w in ("IS", "OOS")}
    assert sorted(bg.culprits([3, 9], "d", base, tmp_path)) == [3, 9]
