import os

# Тесты не должны зависеть от настроек сервера из config/settings.env (их проверяет test_repo_settings.py)
os.environ["REPO_SETTINGS"] = "off"

# 01.12: на сервере тесты новой версии запускает самообновление, а оно уже применило config/settings.env к своему
# окружению (MAIN_STRATEGY=v2 и др.) — тесты наследовали боевые настройки и падали (лесенки в v2 нет). Тесты
# всегда идут на значениях по умолчанию из кода: убираем из окружения всё, что задаёт config/settings.env.
def _repo_keys() -> list:
    from pathlib import Path
    f = Path(__file__).resolve().parents[1] / "config" / "settings.env"
    try:
        return [k for k in (ln.split("#", 1)[0].split("=", 1)[0].strip() for ln in f.read_text().splitlines()
                            if "=" in ln.split("#", 1)[0]) if k and k != "REPO_SETTINGS"]
    except OSError:
        return []


_REPO_KEYS = _repo_keys()
for _k in _REPO_KEYS:
    os.environ.pop(_k, None)

# Тесты не должны видеть Id чатов и ключи сервера (из окружения или .env через load_dotenv):
# пустая строка, а не удаление, — load_dotenv не перезаписывает уже заданные переменные.
for _k in ("TELEGRAM_ALLOWED_CHAT_ID", "TELEGRAM_PARTNER_CHAT_IDS", "TELEGRAM_VIEWER_CHAT_IDS",
           "TELEGRAM_GROUP_CHAT_ID", "TELEGRAM_BOT_TOKEN", "CRYPTO_TELEGRAM_BOT_TOKEN",
           "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
    os.environ[_k] = ""

import pytest


@pytest.fixture(autouse=True)
def _no_partner_jokes(monkeypatch, tmp_path):
    """Шутки для партнёра проверяются отдельным тестом, в остальных ответы сравниваются точно.
    И ещё раз убираем боевые настройки: load_dotenv при импорте мог вернуть их из .env сервера.
    01.12 (вторая серия отклонённых версий): домашняя папка тоже своя. На сервере тест экспорта видел настоящий
    ~/.tradebot_update_log и падал — сервер 10 раз отказался ставить новые версии. Тесты не видят сервер."""
    for k in _REPO_KEYS:
        monkeypatch.delenv(k, raising=False)
    # 02.12 новый формат группы (feed.py) проверяется в test_group_feed.py; старые тесты сделок, карточек и картинок
    # проверяют отправку в группу — для них старый формат
    monkeypatch.setenv("GROUP_FEED", "off")
    home = tmp_path / "_home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CROWD_LIVE", "off")          # 01.12: тесты не ходят в Hyperliquid и не пишут архив сервера
    monkeypatch.setenv("MAIN_EPOCH_UTC", os.getenv("TEST_EPOCH", "2000-01-01T00:00:00+00:00"))   # Mercury 2.0: эпоха v2 не режет синтетику тестов
    monkeypatch.setenv("EPOCH_UTC", "1970-01-01T00:00:00+00:00")   # правило №9: общая эпоха не режет синтетику
    monkeypatch.setenv("DERIVS_ARCHIVE", "off")
    monkeypatch.setenv("PESSIMIST", os.getenv("TEST_PESSIMIST", "off"))   # 04.12: пессимист проверяется своими тестами; механика остальных — без него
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


# 01.12 вечер: на сервере тесты новой версии гоняет самообновление (папка ~/tradebot-next) с лимитом 20 минут.
# Восемь тестов прогоняют ботов на истории (≈190 из 220 с у нас; на занятом сервере — в разы дольше), и весь набор
# перестал укладываться: Mercury 2.0 (45a0f5e) с 19:19 UTC не ставился, а основной счёт торговал старой версией
# (config/errors.csv). Как у фондов: полный набор — до слияния (у нас перед каждым PR), на воротах выкладки — быстрый.
# Полный набор на сервере: TRADEBOT_FULL_TESTS=1.
SLOW = {
    "tests/test_arena.py::test_replay_runs_and_table",
    "tests/test_arena.py::test_scalp_trades_on_5min_with_limit_and_stop",
    "tests/test_coins.py::test_fast_copy_trades_in_arena",
    "tests/test_desks.py::test_history_trainer",
    "tests/test_exam_lesson.py::test_exam_fetch_run_and_compare",
    "tests/test_lab.py::test_nightly_writes_candidates_and_council_reads",
    "tests/test_twins.py::test_twins_run_and_restore_brain",
    "tests/test_twins.py::test_nightly_writes_files",
}


def deploy_gate(rootname: str) -> bool:
    return rootname == "tradebot-next" and not os.getenv("TRADEBOT_FULL_TESTS")


def pytest_collection_modifyitems(config, items):
    if not deploy_gate(config.rootpath.name):
        return
    keep = [i for i in items if i.nodeid not in SLOW]
    gone = [i for i in items if i.nodeid in SLOW]
    if gone:
        config.hook.pytest_deselected(items=gone)
        items[:] = keep
