from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_nightly_lab_runs_trainer_last():
    """Д-34 (04.12): тренажёр на истории съедал 4 ч службы до отчёта дня и двойников — теперь он последний шаг."""
    s = (ROOT / "scripts" / "lab.py").read_text()
    assert "trainer=False" in s
    i_tr = s.index("lab.history_trades(folder)")
    for step in ("twins.nightly", "situations.nightly", "allocator.report", "wallets.nightly", '"last_run.md")'):
        assert s.index(step) < i_tr, step
