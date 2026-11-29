"""Помощник в Telegram видит журнал обучения и гипотезы из brain.db."""
from tradebot.crypto import assistant, braindb


def test_school_text_reads_lessons_and_hypotheses(tmp_path):
    assert assistant.school_text(tmp_path) == ""
    con = braindb.connect(tmp_path)
    con.execute("INSERT INTO lessons VALUES (?,?,?,?,?,?,?,?)",
                ("2026-11-29", "daily", "лесенка в шорт дала +4$", "боковик", "оставить", "проверить грид", "", ""))
    con.execute("INSERT INTO hypotheses VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("Г-1", "2026-11-29", "shadow", "ladder_tight", "ladder", "тень", "узкая лесенка лучше",
                 "проверяется", "12 сделок из 30", "2026-11-29"))
    con.commit()
    con.close()
    t = assistant.school_text(tmp_path)
    assert "лесенка в шорт дала +4$" in t and "Г-1" in t and "узкая лесенка лучше" in t and "проверяется" in t
