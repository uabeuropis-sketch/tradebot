"""Памятка мозгу «от отца сыну» (04.12): правила + самообучение на повторах ошибок."""
from tradebot.kb import wisdom
from tradebot.crypto import inquest


def test_rules_and_limit(tmp_path):
    t = wisdom.text(tmp_path)
    assert t.startswith("ПАМЯТКА ТРЕЙДЕРУ")
    assert "Доливай только в плюс" in t
    assert len(t.encode("utf-8")) <= 4000
    assert len(wisdom.RULES) >= 20


def test_learn_grows_and_dedups(tmp_path):
    rep = {"base": "trend", "cause": "поздний_вход", "n": 4, "usd": -120.0, "gain": 60.0}
    line = wisdom.learn(tmp_path, rep, now=1000)
    assert "Не повторяй" in line and "trend" in line and "-120$" in line
    wisdom.learn(tmp_path, dict(rep, n=5), now=2000)
    assert len(wisdom._load(tmp_path)) == 1                 # та же пара — одна строка, свежая
    (tmp_path / "arena").mkdir()
    wisdom.learn(tmp_path / "arena", dict(rep, base="fastbo"), now=3000)
    t = wisdom.text(tmp_path, limit=10000)
    assert "ВЫУЧЕНО НА НАШИХ СДЕЛКАХ" in t and "[арена]" in t and "5 раз" in t


def test_keep_last(tmp_path):
    for i in range(wisdom.KEEP + 5):
        wisdom.learn(tmp_path, {"base": f"b{i}", "cause": "x", "n": 3, "usd": -1}, now=i + 1)
    assert len(wisdom._load(tmp_path)) == wisdom.KEEP


def test_inquest_book_feeds_wisdom(tmp_path, monkeypatch):
    sd = tmp_path / "state"
    (sd / "tradedb").mkdir(parents=True)
    b = inquest.Book(sd / "tradedb", "основной")
    rep = {"base": "trend", "cause": "поздний_вход", "n": 3, "usd": -90.0, "gain": 0, "ids": []}
    monkeypatch.setattr(inquest, "repeats", lambda rows, book, now: [rep])
    monkeypatch.setattr(inquest, "row", lambda out: [])
    b.add({"pnl": -30, "base": "trend", "cause": "поздний_вход"}, 5000.0)
    assert b.take() == [rep]
    assert "поздний_вход" in wisdom.text(sd)


def test_think_prompt_has_wisdom(tmp_path):
    from tradebot.crypto import think
    assert "ПАМЯТКА ТРЕЙДЕРУ" in think._wisdom(tmp_path)
