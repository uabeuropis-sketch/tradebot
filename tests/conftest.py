import os

# Тесты не должны зависеть от настроек сервера из config/settings.env (их проверяет test_repo_settings.py)
os.environ["REPO_SETTINGS"] = "off"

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


# ---- «маяк» для самообновления сервера (01.12) ----
# Сервер гоняет тесты новой версии в ~/tradebot-next перед установкой. С 06:30 01.12 они там падали, хотя везде
# зелёные, а хвост ошибки уходил только в Telegram. Старая (стоящая) версия выгружает в отчёты папку
# state/crypto/learn → learn/main/, поэтому при провале на сервере кладём туда короткую сводку (без секретов).
_FAILS: list[str] = []


def pytest_runtest_logreport(report):
    if report.failed:
        _FAILS.append(f"### {report.nodeid} ({report.when})\n```\n{str(report.longrepr)[-2500:]}\n```\n")


def pytest_collectreport(report):
    if report.failed:
        _FAILS.append(f"### сбор {report.nodeid}\n```\n{str(report.longrepr)[-2500:]}\n```\n")


def pytest_sessionfinish(session, exitstatus):
    from pathlib import Path
    home = Path.home()
    live = home / "tradebot" / "state" / "crypto" / "learn"
    if not _FAILS or not live.is_dir() or Path.cwd().resolve() != (home / "tradebot-next").resolve():
        return
    try:
        import platform
        import time
        from tradebot.crypto.export import env_secrets, scrub
        text = (f"# Тесты обновления упали на сервере {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}\n"
                f"Python {platform.python_version()}, провалов {len(_FAILS)}\n\n" + "\n".join(_FAILS[:5]))
        (live / "update_fail.md").write_text(scrub(text, env_secrets(home / "tradebot" / ".env"))[:20000])
    except Exception:  # noqa: BLE001 — маяк не должен мешать самим тестам
        pass
