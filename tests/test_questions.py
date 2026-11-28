"""v1.13: журнал вопросов партнёра В-N и выводы ответом на исходное сообщение."""
from tradebot.crypto import panel as panel_mod
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.notes import answer_ref
from tradebot.crypto.panel import CryptoPanel

G = "-1001"


def setup(tmp_path, group=G):
    e = Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=True)
    p = CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="", group_id=group)
    p.username = "mercury_bot"
    p._survey_mem = {"2"}
    sent = []
    p._call = lambda method, **kw: sent.append((method, kw)) or {}
    p.ask_fn = lambda q, ctx, who: f"ИИ:{q}"
    return e, p, sent


def g(uid, text, mid, name="Сергей", **extra):
    return dict({"chat": {"id": int(G), "type": "supergroup"}, "from": {"id": uid, "first_name": name},
                 "text": text, "message_id": mid}, **extra)


def test_partner_question_gets_number_and_tag(tmp_path, monkeypatch):
    monkeypatch.setattr(panel_mod, "QUESTION_TAGS", True)
    e, p, sent = setup(tmp_path)
    ans = p.reply(g(2, "бот, почему грид не торгует PEPE?", 501))
    assert ans.startswith("ИИ:") and "🔖 В-1" in ans
    assert "🔖" not in p.reply(g(2, "/status", 502))                 # просмотр — не вопрос
    ans2 = p.reply(g(2, "/idea грид шире до 3%", 503))
    assert "В-2" in ans2
    assert "В-1" in p.questions_text() and "В-2" in p.questions_text()
    assert p.reply(g(1, "бот, а у меня?", 504, "Стас")).startswith("ИИ:")   # вопросы владельца не нумеруем
    assert "В-3" not in p.questions_text()


def test_unaddressed_group_question_is_numbered_with_eyes(tmp_path):
    e, p, sent = setup(tmp_path)
    assert p.reply(g(2, "Стас, может сузить стоп на ETH?", 610)) is None
    assert p.reply(g(2, "ладно, посмотрим", 611)) is None            # без вопроса — просто разговор
    assert any(m == "setMessageReaction" and kw["message_id"] == 610 for m, kw in sent)
    assert "сузить стоп" in p.questions_text() and "посмотрим" not in p.questions_text()


def test_answer_goes_as_reply_and_closes_question(tmp_path):
    e, p, sent = setup(tmp_path)
    p.reply(g(2, "бот, почему грид не торгует PEPE?", 501))
    sent.clear()
    assert p.answer_question(answer_ref("outbox/2026-11-28-2300-answer-q1.md"), "💬 Вывод по вопросу\nPEPE убрали из грида.")
    (m, kw), = [x for x in sent if x[0] == "sendMessage"]
    assert kw["chat_id"] == G and kw["reply_parameters"]["message_id"] == 501
    assert "PEPE убрали" in kw["text"] and "вопрос В-1 от Сергей" in kw["text"]
    assert "Открытых вопросов нет" in p.questions_text()
    assert not p.answer_question("В-9", "нет такого")


def test_private_question_answer_also_copied_to_group(tmp_path):
    e, p, sent = setup(tmp_path)
    p.reply({"chat": {"id": 2, "type": "private"}, "from": {"id": 2, "first_name": "Сергей"},
             "text": "что с арeной?", "message_id": 77})
    sent.clear()
    assert p.answer_question("В-1", "вывод")
    chats = [kw["chat_id"] for m, kw in sent if m == "sendMessage"]
    assert chats == ["2", G]
    assert sent[0][1]["reply_parameters"]["message_id"] == 77


def test_answer_ref():
    assert answer_ref("outbox/2026-11-28-2300-answer-q12.md") == "В-12"
    assert answer_ref("outbox/2026-11-28-2300-decision.md") is None


def test_intro_when_partner_joins_group(tmp_path):
    e, p, sent = setup(tmp_path)
    join = {"chat": {"id": int(G), "type": "supergroup"}, "from": {"id": 1, "first_name": "Стас"},
            "new_chat_members": [{"id": 2, "first_name": "Сергей"}], "message_id": 900}
    out = p.reply(join)
    assert "добро пожаловать" in out and "Лесенка" in out and "Открытые позиции" in out and "БУМАЖНЫЙ" in out
    assert p.reply(join) is None                                       # второй раз не повторяем
    assert p.reply(dict(join, new_chat_members=[{"id": 55}])) is None   # посторонним не рассказываем


def test_intro_on_first_private_message_and_command(tmp_path):
    e, p, sent = setup(tmp_path, group="")
    p.remember_note("🛠 Изменения ботов\nгрид сузили до 1.5%")
    p.reply({"chat": {"id": 2, "type": "private"}, "from": {"id": 2, "first_name": "Сергей"}, "text": "привет", "message_id": 1})
    intro = [kw["text"] for m, kw in sent if m == "sendMessage" and "добро пожаловать" in kw["text"]]
    assert len(intro) == 1 and "грид сузили" in intro[0]
    sent.clear()
    p.reply({"chat": {"id": 2, "type": "private"}, "from": {"id": 2, "first_name": "Сергей"}, "text": "ещё", "message_id": 2})
    assert not any("добро пожаловать" in kw.get("text", "") for _, kw in sent)
    assert "добро пожаловать" in p.reply({"chat": {"id": 1, "type": "private"}, "from": {"id": 1}, "text": "/intro"})
