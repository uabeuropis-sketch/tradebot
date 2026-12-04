"""Одна граница эпохи для всех книг (04.12): ключи *EPOCH_UTC в config/settings.env совпадают.
Класс ошибок: границы эпохи расходятся между книгами (EPOCH_UTC 01:00 NY против MAIN/STOCKS 07:45 NY) — одни книги
судят сделки старых правил, другие нет."""
from datetime import datetime
from pathlib import Path

SETTINGS = Path(__file__).resolve().parents[1] / "config" / "settings.env"
# Ключ эпохи, который сознательно не совпадает с общей границей: имя → причина. Пусто — исключений нет.
EXCEPTIONS: dict = {}


def _keys() -> dict:
    out = {}
    for line in SETTINGS.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip().endswith("EPOCH_UTC"):
            out[k.strip()] = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    return out


def test_epoch_keys_agree():
    keys = _keys()
    assert {"EPOCH_UTC", "MAIN_EPOCH_UTC", "STOCKS_EPOCH_UTC"} <= set(keys)
    base = keys["EPOCH_UTC"]
    bad = {k: v.isoformat() for k, v in keys.items() if v != base and k not in EXCEPTIONS}
    assert not bad, f"границы эпохи расходятся с EPOCH_UTC={base.isoformat()}: {bad}"


def test_epoch_matches_account_reset():
    for line in SETTINGS.read_text().splitlines():
        if line.startswith("ACCOUNT_RESET="):
            at = datetime.fromisoformat(line.split("@", 1)[1].strip().replace("Z", "+00:00"))
            assert _keys()["EPOCH_UTC"] == at, "эпоха должна совпадать с последним сбросом счёта"


def test_default_matches_settings():
    from tradebot.crypto import epoch
    assert datetime.fromisoformat(epoch.GLOBAL_DEFAULT) == _keys()["EPOCH_UTC"]
