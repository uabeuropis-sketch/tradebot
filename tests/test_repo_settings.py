"""v1.16: настройки из репозитория, помощник служб, замена ключей, серверные команды в Telegram."""
import importlib.machinery
import importlib.util
import os
import sys
from pathlib import Path

from tradebot import repo_settings as rs

ROOT = Path(__file__).resolve().parents[1]


def _load(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


# ---------- config/settings.env в репозитории ----------
def test_repo_settings_file_is_clean():
    """Красный тест = самообновление не поставит версию. Так в main не попадут секрет или переключатель денег."""
    rows = rs.parse(rs.FILE.read_text())
    for n, k, v in rows:
        assert v is not None, f"config/settings.env:{n}: строка без «=»"
        ok, why = rs.allowed_key(k)
        assert ok, f"config/settings.env:{n}: {k} — {why}"
        assert not rs.SECRET_RE.search(v) or len(v) < 20, f"{k}: значение похоже на ключ"
    keys = [k for _, k, _ in rows]
    assert len(keys) == len(set(keys)), "ключ повторяется"
    num = {"AI_DAILY_LIMIT", "STALE_ALERT_MINUTES", "JOURNAL_EVERY_MIN", "CRYPTO_PAPER_CAPITAL", "CRYPTO_LEVERAGE",
           "BRAKE_HALF_DD", "BRAKE_STOP_DD", "ARENA_LEVERAGE"}
    for _, k, v in rows:
        if k in num:
            float(v)
        if k in ("CRYPTO_LEVERAGE", "ARENA_LEVERAGE"):
            assert float(v) <= 4, "потолок плеча 4x"
        if k.endswith("_TIME_UTC"):
            h, m = v.split(":")
            assert 0 <= int(h) < 24 and 0 <= int(m) < 60


def test_repo_wins_over_env_but_not_for_secrets_and_safety(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_SETTINGS", "on")
    for k in ("TELEGRAM_PARTNER_CHAT_IDS", "AI_DAILY_LIMIT", "ANTHROPIC_API_KEY", "CRYPTO_MODE", "TELEGRAM_ALLOWED_CHAT_ID"):
        monkeypatch.setenv(k, "from-env")
    f = tmp_path / "settings.env"
    f.write_text("# комментарий\nTELEGRAM_PARTNER_CHAT_IDS=111,222\nAI_DAILY_LIMIT=10  # меньше\n"
                 "ANTHROPIC_API_KEY=sk-ant-oops\nCRYPTO_MODE=live\nTELEGRAM_ALLOWED_CHAT_ID=999\n")
    env = tmp_path / ".env"
    env.write_text("CRYPTO_MODE=paper\nTELEGRAM_PARTNER_CHAT_IDS=111\n")
    got = rs.apply(f, env, force=True)
    assert got == {"TELEGRAM_PARTNER_CHAT_IDS": "111,222", "AI_DAILY_LIMIT": "10"}
    assert os.environ["TELEGRAM_PARTNER_CHAT_IDS"] == "111,222"
    assert os.environ["ANTHROPIC_API_KEY"] == "from-env"
    assert os.environ["CRYPTO_MODE"] == "from-env"
    assert os.environ["TELEGRAM_ALLOWED_CHAT_ID"] == "from-env"
    assert set(rs.skipped()) == {"ANTHROPIC_API_KEY", "CRYPTO_MODE", "TELEGRAM_ALLOWED_CHAT_ID"}


def test_live_money_ignores_repo_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_SETTINGS", "on")
    monkeypatch.setenv("AI_DAILY_LIMIT", "40")
    f = tmp_path / "settings.env"
    f.write_text("AI_DAILY_LIMIT=10\n")
    for live in ("CRYPTO_MODE=live\n", "ALPACA_PAPER=false\n"):
        env = tmp_path / ".env"
        env.write_text(live)
        assert rs.apply(f, env, force=True) == {}
        assert os.environ["AI_DAILY_LIMIT"] == "40"


def test_switch_off(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_SETTINGS", "off")
    f = tmp_path / "settings.env"
    f.write_text("AI_DAILY_LIMIT=10\n")
    assert rs.apply(f, tmp_path / ".env", force=True) == {}


def test_describe_never_shows_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_SETTINGS", "on")
    monkeypatch.setenv("GROUP_REPLY", "all")
    f = tmp_path / "settings.env"
    f.write_text("GROUP_REPLY=mention\n")
    env = tmp_path / ".env"
    env.write_text("OPENAI_API_KEY=sk-secret-value-123456789012345\nTELEGRAM_BOT_TOKEN=\nGROUP_REPLY=all\nCRYPTO_MODE=paper\n")
    rs.apply(f, env, force=True)
    text = rs.describe(env)
    assert "sk-secret" not in text
    assert "OPENAI_API_KEY = задан, скрыт" in text and "TELEGRAM_BOT_TOKEN = НЕ ЗАДАН" in text
    assert "GROUP_REPLY = mention" in text and "устарело" in text and "CRYPTO_MODE = paper" in text


# ---------- помощник служб (root) ----------
def test_repo_units_pass_helper_checks():
    au = _load(ROOT / "deploy" / "tradebot-apply-units", "apply_units")
    names = [n for n in os.listdir(ROOT / "deploy") if au.NAME.match(n)]
    assert "tradebot-crypto.service" in names and "tradebot-update.timer" in names
    for n in names:
        assert au.validate(n, (ROOT / "deploy" / n).read_text()) == [], n


def test_helper_rejects_root_tricks():
    au = _load(ROOT / "deploy" / "tradebot-apply-units", "apply_units")
    bad = {
        "User=root": "[Service]\nUser=root\nExecStart=/bin/true\n",
        "plus prefix": "[Service]\nUser=bot\nExecStart=+/bin/sh -c id\n",
        "bang prefix": "[Service]\nUser=bot\nExecStartPre=-!/bin/sh\n",
        "env file": "[Service]\nUser=bot\nEnvironmentFile=/etc/shadow\nExecStart=/bin/true\n",
        "output file": "[Service]\nUser=bot\nStandardOutput=file:/etc/passwd\nExecStart=/bin/true\n",
        "no user": "[Service]\nExecStart=/bin/true\n",
        "foreign dep": "[Unit]\nWants=reboot.target\n[Service]\nUser=bot\nExecStart=/bin/true\n",
        "socket": "[Socket]\nListenStream=80\n",
        "continuation": "[Service]\nUser=bot\nExecStart=/bin/true \\\n",
    }
    for why, text in bad.items():
        assert au.validate("tradebot-x.service", text), why
    assert au.validate("tradebot-x.timer", "[Timer]\nUnit=sshd.service\n")
    assert au.validate("tradebot-x.timer", "[Timer]\nOnCalendar=*-*-* 08:00\nUnit=tradebot-x.service\n") == []


def test_sudoers_is_narrow():
    lines = [x for x in (ROOT / "deploy" / "sudoers-tradebot").read_text().splitlines() if x.strip() and not x.startswith("#")]
    assert all(x.startswith("bot ALL=(root) NOPASSWD: ") for x in lines)
    cmds = ",".join(x.split("NOPASSWD:", 1)[1] for x in lines)
    for c in (x.strip() for x in cmds.split(",")):
        assert c in ("/usr/bin/systemctl restart tradebot-crypto",
                     "/usr/bin/systemctl start --no-block tradebot-update.service",
                     "/usr/local/sbin/tradebot-apply-units", "/usr/local/sbin/tradebot-apply-units --check"), c


# ---------- замена ключей ----------
def test_set_key_rewrites_env_lines(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import set_key
    lines = ["# ключи", "ANTHROPIC_API_KEY=old", "X=1", "ANTHROPIC_API_KEY=dup"]
    out = set_key.set_values(lines, {"ANTHROPIC_API_KEY": "sk-ant-new", "OPENAI_API_KEY": "sk-o"})
    assert out == ["# ключи", "ANTHROPIC_API_KEY=sk-ant-new", "X=1", "OPENAI_API_KEY=sk-o"]
    assert set_key.preview("sk-ant-api03-abcdef") == "sk-ant-… (19 символов)"
    monkeypatch.setattr(set_key, "ENV", tmp_path / ".env")
    monkeypatch.setattr(set_key, "BACKUP", tmp_path / "bak")
    (tmp_path / ".env").write_text("A=1\n")
    set_key.write_env(out)
    assert oct((tmp_path / ".env").stat().st_mode & 0o777) == "0o600"
    assert (tmp_path / "bak").read_text() == "A=1\n"
    assert "ANTHROPIC_API_KEY=sk-ant-new" in (tmp_path / ".env").read_text()
    assert "CRYPTO_MODE" in set_key.FORBIDDEN and "LIVE_TRADING_CONFIRMED" in set_key.FORBIDDEN


# ---------- серверные команды в Telegram ----------
def _panel(tmp_path):
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    from tradebot.crypto.panel import CryptoPanel
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    p = CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="3", group_id="")
    p._survey_mem = {"2"}
    p._intro_mem = {"2"}
    p._call = lambda method, **kw: {}
    return p


def _dm(uid, text):
    return {"chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": "X"}, "text": text}


def test_owner_server_commands(tmp_path, monkeypatch):
    from tradebot.crypto import ops
    calls = []

    class R:
        returncode, stdout, stderr = 0, "", ""
    monkeypatch.setattr(ops, "run", lambda cmd, timeout=60: calls.append(cmd) or R())
    monkeypatch.setattr(ops, "MARK", tmp_path / "mark")
    p = _panel(tmp_path)
    assert "Проверяю обновление" in p.reply(_dm(1, "/update"))
    assert calls[-1] == ["sudo", "-n", "/usr/bin/systemctl", "start", "--no-block", "tradebot-update.service"]
    assert "Версия" in p.reply(_dm(1, "/version"))
    assert "Настройки" in p.reply(_dm(1, "/settings"))
    assert "Центр принятия решений" in p.reply(_dm(2, "/restart"))
    assert "только на просмотр" in p.reply(_dm(3, "/update"))


def test_export_shows_chat_ids_and_settings(tmp_path):
    from tradebot.crypto.export import build, env_secrets
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_GROUP_CHAT_ID=-1001234567\nANTHROPIC_API_KEY=sk-ant-abcdefghijklmnopqrstuvwxyz\n")
    sec = env_secrets(env)
    assert "-1001234567" not in sec and "sk-ant-abcdefghijklmnopqrstuvwxyz" in sec
    sd = tmp_path / "state"
    sd.mkdir()
    build(sd, tmp_path / "out", env)
    text = (tmp_path / "out" / "latest" / "settings.md").read_text()
    assert "TELEGRAM_GROUP_CHAT_ID = -1001234567" in text and "sk-ant-abc" not in text


def test_self_update_reports_settings_diff(tmp_path):
    su = _load(ROOT / "scripts" / "self_update.py", "self_update_mod")
    a, b = tmp_path / "a.env", tmp_path / "b.env"
    a.write_text("AI_DAILY_LIMIT=40\n")
    b.write_text("AI_DAILY_LIMIT=20\nGROUP_REPLY=mention\n")
    d = su.settings_diff(a, b)
    assert "AI_DAILY_LIMIT: 40 → 20" in d and "GROUP_REPLY: — → mention" in d
    assert su.settings_diff(a, tmp_path / "missing.env") == "\nНастройки: AI_DAILY_LIMIT: 40 → —"
