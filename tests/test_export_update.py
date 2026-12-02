"""v1.6: выгрузка отчётов без секретов и правила самообновления."""
import json
import subprocess
import time

from tradebot.crypto.export import build, env_secrets, push, scrub, summary
from tradebot.selfupdate import allowed, decide, read_env, sync_tree

TOKEN = "8123456789:AAH-fake_token_for_tests_0123456789abc"


def _state(tmp_path):
    st = tmp_path / "state"
    st.mkdir()
    now = time.time()
    (st / "state.json").write_text(json.dumps({
        "now": now, "peak": 10500.0, "mult": 1.0, "lev_target": 4, "brake_level": 0, "paused": False,
        "bot_paused": {"grid": True}, "equity_log": [[now - 90000, 10000.0], [now, 10200.0]],
        "account": {"ladder": {"capital": 2500, "realized": 12.5, "fees": 1.2, "funding": -0.3, "wins": 3, "losses": 1,
                               "positions": {"SOL": {"qty": -2.0, "avg": 150.0}}}}}))
    (st / "journal.csv").write_text("time_utc,bot,coin,side,realized_pnl,fee\n2099-01-01T00:00,ladder,SOL,sell,1.0,0.1\n")
    (st / "decisions.csv").write_text(
        "time_utc,bot,coin,side,asked_usd,verdict,why,bot_basis\n"
        f"2099-01-01T00:00,ladder,SOL,sell,100,одобрено,ok,ошибка https://api.telegram.org/bot{TOKEN}/getUpdates\n")
    env = tmp_path / ".env"
    env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nANTHROPIC_API_KEY=sk-ant-api03-SECRETSECRET\nCRYPTO_MODE=paper\n"
                   "CRYPTO_LEVERAGE=4\nTELEGRAM_ALLOWED_CHAT_ID=589121388\n")
    return st, env


def test_scrub_removes_env_values_and_token_shapes():
    s = ["supersecretvalue"]
    text = f"a supersecretvalue b {TOKEN} c sk-ant-api03-XYZXYZXYZXYZ d ghp_abcdefghijklmnopqrstuvwx"
    out = scrub(text, s)
    assert "supersecret" not in out and TOKEN not in out and "sk-ant" not in out and "ghp_" not in out
    assert "a *** b" in out


def test_env_secrets_keeps_public_settings(tmp_path):
    _, env = _state(tmp_path)
    sec = env_secrets(env)
    assert TOKEN in sec and "sk-ant-api03-SECRETSECRET" in sec
    assert "paper" not in sec and "4" not in sec


def test_build_exports_only_whitelist_without_secrets(tmp_path):
    st, env = _state(tmp_path)
    (st / "secret.txt").write_text("не должен уехать")
    out = tmp_path / "repo"
    files = build(st, out, env, log_text=f"Traceback ... {TOKEN} ... sk-ant-api03-SECRETSECRET")
    assert set(files) == {"latest/journal.csv", "latest/decisions.csv", "latest/state.json",
                          "latest/summary.md", "latest/service_log.txt", "latest/settings.md"}
    blob = "".join(p.read_text() for p in out.rglob("*") if p.is_file())
    assert TOKEN not in blob and "SECRETSECRET" not in blob and "589121388" not in blob
    assert not (out / "latest" / "secret.txt").exists() and not (out / "latest" / ".env").exists()


def test_summary_readable(tmp_path):
    st, _ = _state(tmp_path)
    s = summary(st)
    assert "Баланс $10,200.00" in s and "за сутки +2.00%" in s and "grid" in s and "SOL шорт" in s


def test_push_to_local_bare_repo(tmp_path):
    st, env = _state(tmp_path)
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    repo = tmp_path / "work"
    build(st, repo, env)
    assert push(repo, str(bare), None) == "отправлено"
    assert push(repo, str(bare), None) == "нет изменений"
    log = subprocess.run(["git", "-C", str(bare), "log", "--oneline", "reports"], capture_output=True, text=True)
    assert log.returncode == 0 and "отчёт" in log.stdout


def test_update_rules(tmp_path):
    assert allowed({"CRYPTO_MODE": "paper"})[0]
    assert not allowed({"CRYPTO_MODE": "live"})[0]
    assert allowed({"CRYPTO_MODE": "live", "AUTO_UPDATE_LIVE": "yes"})[0]
    assert not allowed({"CRYPTO_MODE": "paper", "AUTO_UPDATE": "off"})[0]
    assert not allowed({"CRYPTO_MODE": "paper", "ALPACA_PAPER": "false"})[0]
    assert decide("abc", None, set()) == "install"
    assert decide("abc", "abc", set()) == "skip-same"
    assert decide("abc", "old", {"abc"}) == "skip-bad"
    e = tmp_path / ".env"
    e.write_text("# c\nCRYPTO_MODE=paper  # бумага\nAUTO_UPDATE=off\n")
    assert read_env(e) == {"CRYPTO_MODE": "paper", "AUTO_UPDATE": "off"}


def test_sync_keeps_env_state_venv(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "tradebot").mkdir(parents=True)
    (src / "tradebot" / "x.py").write_text("new")
    for p in (".env", "state/crypto/state.json", ".venv/bin/python", "data/a.csv", "old.py"):
        f = dst / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("keep")
    sync_tree(src, dst)
    assert (dst / "tradebot" / "x.py").read_text() == "new"
    for p in (".env", "state/crypto/state.json", ".venv/bin/python", "data/a.csv"):
        assert (dst / p).read_text() == "keep", p
    assert not (dst / "old.py").exists()      # старые файлы кода удаляются
    (src / "tradebot" / "__pycache__").mkdir()
    (src / "tradebot" / "__pycache__" / "x.pyc").write_text("c")
    sync_tree(src, dst)
    assert not (dst / "tradebot" / "__pycache__").exists()


def test_second_copy_cannot_start(tmp_path):
    from tradebot.crypto.lock import acquire, holder
    first = acquire(tmp_path)
    assert first is not None and holder(tmp_path).isdigit()
    import multiprocessing as mp
    q = mp.get_context("spawn").Queue()
    p = mp.get_context("spawn").Process(target=_try_lock, args=(str(tmp_path), q))
    p.start(); p.join(30)
    assert q.get(timeout=5) is False          # другой процесс замок не получил
    first.close()
    p = mp.get_context("spawn").Process(target=_try_lock, args=(str(tmp_path), q))
    p.start(); p.join(30)
    assert q.get(timeout=5) is True           # после остановки первой копии старт возможен


def _try_lock(path, q):
    from pathlib import Path
    from tradebot.crypto.lock import acquire
    q.put(acquire(Path(path)) is not None)


def test_update_market_incremental(tmp_path):
    from tradebot.crypto.export import update_market
    from tradebot.crypto.market import Bar

    class Fake:
        calls = []

        def candles(self, coin, sec, start, end):
            self.calls.append((coin, sec, start, end))
            return [Bar(t, 1, 2, 0.5, 1.5) for t in range(start - start % sec, end, sec)]

    m = Fake()
    now = 400 * 86400
    update_market(tmp_path, ["BTC"], m, now)
    h = (tmp_path / "market" / "1h" / "BTC.csv").read_text().splitlines()
    assert len(h) == 1 + 365 * 24
    mins = (tmp_path / "market" / "1m" / "BTC.csv").read_text().splitlines()
    assert len(mins) == 1 + 3 * 1440
    m.calls.clear()
    update_market(tmp_path, ["BTC"], m, now + 7200)             # через 2 часа догружаем только новое
    assert all(start >= now - 3600 for _, _, start, _ in m.calls)
    assert len((tmp_path / "market" / "1h" / "BTC.csv").read_text().splitlines()) == 1 + 365 * 24 + 2
    assert len((tmp_path / "market" / "1m" / "BTC.csv").read_text().splitlines()) == 1 + 3 * 1440   # окно 3 дня


def test_update_log_keeps_last_20(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("self_update_script", "scripts/self_update.py")
    su = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(su)
    monkeypatch.setattr(su, "ULOG", tmp_path / "ulog")
    for i in range(25):
        su.note(f"{i:08d}abcd", "тесты не прошли", "FAILED tests/test_x.py::test_y" if i % 2 else "")
    text = (tmp_path / "ulog").read_text()
    assert text.count("## ") == 20 and "00000024" in text and "00000004" not in text
    assert "FAILED tests/test_x.py" in text


def test_git_runs_with_low_memory_packing(monkeypatch, tmp_path):
    """02.12: OOM торговой службы во время часовой выгрузки — git обязан упаковывать с ограничением памяти."""
    from tradebot.crypto import export
    seen = []
    monkeypatch.setattr(export.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or
                        __import__("subprocess").CompletedProcess(cmd, 0, "", ""))
    export._git(tmp_path, "status")
    cmd = seen[0]
    assert cmd[0] == "git" and "pack.threads=1" in cmd and "pack.windowMemory=32m" in cmd
    assert cmd.index("pack.threads=1") < cmd.index("-C")


def test_service_logs_include_sentinel(monkeypatch):
    import tradebot.crypto.export as ex
    monkeypatch.setattr(ex, "service_log", lambda unit="tradebot-crypto", n=0: f"<{unit}>")
    out = ex.service_logs()
    assert "<tradebot-crypto>" in out and "<tradebot-sentinel>" in out and "сторож" in out
