

def test_exam_news_sent_once(tmp_path):
    """04.12 Т-673: итог экзамена из службы tradebot-lab уходит в группу один раз."""
    from tradebot.crypto import exam
    d = tmp_path / "exam"
    d.mkdir()
    (d / "report.md").write_text("🎓 Экзамен ботов: итог")
    assert exam.news(tmp_path) == "🎓 Экзамен ботов: итог"
    assert exam.news(tmp_path) is None


def test_exam_nightly_skips_when_ran_today(tmp_path, monkeypatch):
    from tradebot.crypto import exam
    monkeypatch.setattr(exam, "ran_today", lambda a, now=None: True)
    assert exam.nightly(tmp_path) is None
