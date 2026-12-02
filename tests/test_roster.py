"""01.12 «единая система»: все боты на новой модели, старые версии — только тенями v1 без влияния."""
from tradebot.crypto import arena as A
from tradebot.crypto import roster
from tradebot.crypto.arena import ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine


def _pair(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    a = ArenaEngine(CryptoConfig(state_dir=tmp_path), persist=False)
    a.main = e
    return e, a


def test_arena_v2_copies_follow_main_desk_and_v1_shadows_do_not(tmp_path, monkeypatch):
    e, a = _pair(tmp_path, monkeypatch)
    by = {b.name: b for b in a.bots}
    assert by["orig_grid"].desk is not None and by["grid_kb"].desk is not None
    assert "v1_grid" not in by and by["orig_ladder"].desk is None and by["grid_long"].desk is None   # 02.12: v1 сняты
    e.desk.t, e.desk.state = 1.0, -1                     # основной отдел режима: падение
    a._desk_follow()
    assert by["orig_grid"].desk == -1 and by["trend_cap"].desk == -1
    assert A.DESK_BASE.get("ladder_kb", "").find("v1") < 0     # 02.12: лесенка — часть v2 (книга режимов)


def test_roster_roles_and_problems(tmp_path, monkeypatch):
    e, a = _pair(tmp_path, monkeypatch)
    rep = roster.build(e, a)
    roles = {(r["book"], r["bot"]): r["role"] for r in rep["rows"]}
    assert roles[("основной", "grid")] == "боевой v2" and roles[("арена", "orig_trend")] == "контроль v2"
    assert ("арена", "v1_breakout") not in roles and roles[("арена", "grid_kb")] == "кандидат v2"
    assert "тень v1" not in set(roles.values())                          # 02.12: в отчётах версии 1 нет
    assert not rep["problems"] and roster.check(rep)["ok"]
    next(b for b in a.bots if b.name == "orig_grid").desk = None            # контроль v2 ушёл со своего режима
    assert not roster.check(roster.build(e, a))["ok"]


def test_roster_flags_v1_main(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v1")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    assert not roster.check(roster.build(e))["ok"]


def test_v1_only_one_line(tmp_path):
    """02.12 Станислав: «почему я ещё вижу версию 1?» — v1 только строкой ночного двойника."""
    import json
    from tradebot.crypto import twins
    assert twins.v1_line(tmp_path) == ""
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "twins.json").write_text(json.dumps(
        {"since": "2026-12-01", "live": {"base": {"ret": 0.01}, "V1": {"ret": -0.02}}}))
    assert "v2 против v1" in twins.v1_line(tmp_path) and "в пользу v2" in twins.v1_line(tmp_path)
