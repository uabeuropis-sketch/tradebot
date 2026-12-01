import os

# Тесты не должны зависеть от настроек сервера из config/settings.env (их проверяет test_repo_settings.py)
os.environ["REPO_SETTINGS"] = "off"

# 01.12: self_update на сервере сам импортирует repo_settings, и настройки сервера (MAIN_STRATEGY=v2 и др.) попадали
# в окружение pytest: 9 версий подряд отклонены, тесты ждали v1 по умолчанию. Убираем все ключи settings.env —
# и из этой версии, и из установленной на сервере.
def _settings_keys():
    from pathlib import Path
    keys = set()
    for f in (Path(__file__).resolve().parents[1] / "config" / "settings.env",
              Path.home() / "tradebot" / "config" / "settings.env"):
        try:
            for line in f.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    keys.add(line.split("=", 1)[0].strip())
        except OSError:
            pass
    return keys


for _k in _settings_keys():
    os.environ.pop(_k, None)

# Тесты не должны видеть Id чатов и ключи сервера (из окружения или .env через load_dotenv):
# пустая строка, а не удаление, — load_dotenv не перезаписывает уже заданные переменные.
for _k in ("TELEGRAM_ALLOWED_CHAT_ID", "TELEGRAM_PARTNER_CHAT_IDS", "TELEGRAM_VIEWER_CHAT_IDS",
           "TELEGRAM_GROUP_CHAT_ID", "TELEGRAM_BOT_TOKEN", "CRYPTO_TELEGRAM_BOT_TOKEN",
           "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
    os.environ[_k] = ""

import pytest


@pytest.fixture(autouse=True)
def _no_partner_jokes(monkeypatch):
    """Шутки для партнёра проверяются отдельным тестом, в остальных ответы сравниваются точно."""
    import tradebot.crypto.panel as panel
    monkeypatch.setattr(panel, "PARTNER_JOKES", False)
    monkeypatch.setattr(panel, "QUESTION_TAGS", False)


# ---------- «маяк» самообновления (01.12) ----------
# Сервер прогоняет тесты новой версии в ~/tradebot-next, а результат видно только в Telegram владельца.
# Пока старый self_update не умеет выгружать хвост ошибки, тесты сами кладут итог в папку отдела развития арены:
# её .md файлы старый экспорт уже копирует в ветку reports (lab/_selftest/last.md). Только на сервере.
_FAILS: list = []


def pytest_collectreport(report):
    if report.failed:
        _FAILS.append(f"### сбор {report.nodeid}\n```\n{str(report.longrepr)[-2500:]}\n```")


def pytest_runtest_logreport(report):
    if report.failed:
        _FAILS.append(f"### {report.nodeid} ({report.when})\n```\n{report.longreprtext[-2500:]}\n```")


def pytest_sessionfinish(session, exitstatus):
    from pathlib import Path
    import time as _t
    live = Path.home() / "tradebot"
    out = live / "state" / "crypto" / "arena" / "lab" / "_selftest"   # 01.12: было state/arena — такой папки нет
    if Path.cwd().name != "tradebot-next" or not out.parent.is_dir():
        return
    try:
        from tradebot.crypto.export import env_secrets, scrub
        head = (f"# Тесты новой версии на сервере\n\n{_t.strftime('%Y-%m-%d %H:%M UTC', _t.gmtime())}, "
                f"итог pytest: {int(exitstatus)}, упало: {len(_FAILS)}\n\n")
        text = scrub(head + "\n\n".join(_FAILS[:5]), env_secrets(live / ".env"))
        out.mkdir(exist_ok=True)
        (out / "last.md").write_text(text)
    except Exception:  # noqa: BLE001 — маяк не должен ломать прогон
        pass
