"""v1.12: журнал Claude из ветки journal (outbox/) в Telegram."""
import subprocess

from tradebot.crypto.notes import fetch_new, pick_new

NOW = 1_764_370_000.0       # 2025-11-28 ~22:46 UTC


def test_pick_new_first_run_only_fresh_then_unseen():
    names = ["outbox/2025-11-28-2200-brief.md", "outbox/2025-11-20-0800-brief.md", "outbox/README.md"]
    assert pick_new(names, None, NOW) == ["outbox/2025-11-28-2200-brief.md"]
    assert pick_new(names, {"outbox/2025-11-28-2200-brief.md"}, NOW) == ["outbox/2025-11-20-0800-brief.md"]


def git(repo, *a):
    subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)


def test_fetch_new_from_local_remote(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    git(src, "init", "-q", "-b", "journal")
    git(src, "config", "user.email", "t@t")
    git(src, "config", "user.name", "t")
    (src / "outbox").mkdir()
    (src / "outbox" / "2025-11-28-2230-update.md").write_text("Грид: шаг 2% → 2.5%\nПочему: комиссии съедали прибыль.")
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", "x")
    seen = tmp_path / "state" / "journal_seen.txt"
    out = fetch_new(tmp_path / "clone", str(src), None, seen, now=NOW)
    assert len(out) == 1 and out[0][1].startswith("🛠 Изменения ботов\nГрид: шаг 2%")
    assert fetch_new(tmp_path / "clone", str(src), None, seen, now=NOW) == []          # второй раз не шлём
    (src / "outbox" / "2025-11-28-2240-evening.md").write_text("Итог дня")
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", "y")
    out = fetch_new(tmp_path / "clone", str(src), None, seen, now=NOW)
    assert [o[1] for o in out] == ["🌙 Итог дня и план\nИтог дня"]
    assert fetch_new(tmp_path / "clone2", str(tmp_path / "nope"), None, tmp_path / "s2.txt", now=NOW) == []


def test_outbox_name_with_t_separator_is_read():
    """04.12: файл outbox/2026-12-04T0202-act.md сервер пропускал — ответы Центра на тревоги висели час."""
    from tradebot.crypto import notes
    assert notes._stamp("outbox/2026-12-04T0202-act.md") == notes._stamp("outbox/2026-12-04-0202-act.md") is not None
    assert notes.pick_new(["outbox/2026-12-04T0202-act.md"], set(), 0) == ["outbox/2026-12-04T0202-act.md"]
