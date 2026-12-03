"""03.12: файл больше предела GitHub не блокирует отчёт (arena/dossiers.csv дорос до 101 МБ)."""
import subprocess

from tradebot.crypto import export


def test_cap_text_keeps_header_and_tail():
    text = "t,a\n" + "".join(f"{i},x\n" for i in range(5000))
    out = export.cap_text(text, "dossiers.csv", limit=2048)
    assert out.startswith("t,a\n") and out.endswith("4999,x\n") and len(out.encode()) <= 2048
    assert all(len(r.split(",")) == 2 for r in out.strip().split("\n"))      # ни одной обрезанной строки
    assert export.cap_text("x" * 5000, "state.json", limit=1000) is None       # не журнал — пропуск
    assert export.cap_text("small", "a.csv", limit=1000) == "small"


def test_build_caps_big_file(tmp_path, monkeypatch):
    st, out = tmp_path / "s", tmp_path / "o"
    (st / "arena").mkdir(parents=True)
    (st / "arena" / "dossiers.csv").write_text("h\n" + "row\n" * 3000)
    monkeypatch.setattr(export, "EXPORT_MAX_BYTES", 1000)
    export.build(st, out, tmp_path / ".env")
    f = out / "latest" / "arena" / "dossiers.csv"
    assert f.exists() and f.stat().st_size <= 1000 and f.read_text().startswith("h\n")


def _git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=False)


def test_push_squashes_rejected_commit(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    _git("init", "-q", "--bare", "-b", "reports", str(remote))
    hook = remote / "hooks" / "pre-receive"           # как GitHub: файл больше 2000 байт — отказ всему пушу
    hook.write_text("#!/bin/sh\nwhile read old new ref; do\n"
                    "  for o in $(git rev-list $new --not --all 2>/dev/null); do\n"
                    "    git ls-tree -r -l $o | awk '$4>2000{exit 1}' || { echo 'File too big' >&2; exit 1; }\n"
                    "  done\ndone\n")
    hook.chmod(0o755)
    repo = tmp_path / "work"
    repo.mkdir()
    (repo / "a.csv").write_text("h\n1\n")
    assert export.push(repo, str(remote), None) == "отправлено"
    (repo / "big.csv").write_text("h\n" + "r\n" * 3000)                 # прошлый час: большой файл ушёл в коммит
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "big", cwd=repo)
    assert _git("push", "-q", "origin", "HEAD:reports", cwd=repo).returncode != 0
    monkeypatch.setattr(export, "GITHUB_HARD_BYTES", 2000)
    res = export.push(repo, str(remote), None)
    assert res.startswith("отправлено")
    log = _git("log", "--format=%s", "reports", cwd=remote).stdout
    assert "big" not in log.split("\n")                    # застрявший коммит с большим файлом не ушёл
    tree = _git("ls-tree", "-r", "-l", "reports", cwd=remote).stdout
    assert "big.csv" in tree and all(int(line.split()[3]) <= 2000 for line in tree.strip().split("\n"))


def test_push_rejected_by_remote_still_squashes(tmp_path):
    """Чужой коммит в ветке на GitHub: первый пуш отклонён, второй — поверх свежей ветки."""
    remote = tmp_path / "remote.git"
    _git("init", "-q", "--bare", "-b", "reports", str(remote))
    repo = tmp_path / "work"
    repo.mkdir()
    (repo / "a.csv").write_text("h\n1\n")
    assert export.push(repo, str(remote), None) == "отправлено"
    other = tmp_path / "other"
    _git("clone", "-q", "-b", "reports", str(remote), str(other))
    (other / "x.txt").write_text("x")
    _git("add", "-A", cwd=other)
    _git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "other", cwd=other)
    _git("push", "-q", "origin", "HEAD:reports", cwd=other)
    (repo / "a.csv").write_text("h\n2\n")
    assert export.push(repo, str(remote), None).startswith("отправлено (")
