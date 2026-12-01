"""v1.12: общая группа «владелец + партнёр + бот»."""
import time

from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.panel import CryptoPanel

G = "-1001"


def setup(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=True)
    p = CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="3", group_id=G)
    p.username = "mercury_bot"
    p._survey_mem = {"2"}
    p._intro_mem = {"2"}
    sent = []
    p._call = lambda method, **kw: sent.append((method, kw)) or {}
    p.ask_fn = lambda q, ctx, who: f"ИИ:{q}"
    return e, p, sent


def g(uid, text, name="Сергей", **extra):
    return dict({"chat": {"id": int(G), "type": "supergroup"}, "from": {"id": uid, "first_name": name}, "text": text}, **extra)


def test_reports_go_to_group_and_viewers_only(tmp_path):
    e, p, sent = setup(tmp_path)
    p.send("отчёт")
    assert sorted(kw["chat_id"] for _, kw in sent) == sorted([G, "3"])


def test_group_people_talk_is_logged_not_answered(tmp_path):
    e, p, sent = setup(tmp_path)
    assert p.reply(g(1, "Серёга, глянь на SOL", "Стас")) is None
    assert p.reply(g(2, "вижу, вход ранний", reply_to_message={"from": {"id": 1, "is_bot": False}})) is None
    assert p.reply(g(2, "ок")) is None
    log = (tmp_path / "chat.csv").read_text()
    assert "глянь на SOL" in log and "вход ранний" in log and "группа" in log


def test_group_bot_answers_when_addressed(tmp_path):
    e, p, sent = setup(tmp_path)
    assert p.reply(g(2, "@mercury_bot почему вошли в SOL?")) == "ИИ:почему вошли в SOL?"
    assert p.reply(g(1, "бот, как дела?", "Стас")) == "ИИ:бот, как дела?"
    assert p.reply(g(2, "а это?", reply_to_message={"from": {"is_bot": True}})) == "ИИ:а это?"
    assert "Состояние" in p.reply(g(2, "/status"))
    assert p.reply(g(99, "/status", "Чужой")) is None                       # не из команды — молчим
    assert p.reply({"chat": {"id": -5, "type": "group"}, "from": {"id": 2}, "text": "/status"}) is None


def test_group_partner_control_is_request_seen_in_group(tmp_path):
    e, p, sent = setup(tmp_path)
    ans = p.reply(g(2, "/pause"))
    assert "рассмотрит Центр принятия решений" in ans and not e.paused
    assert any(kw["chat_id"] == G and "Заявка №1" in kw["text"] for _, kw in sent)
    sent.clear()
    ok = p.reply(g(1, "/approve 1", "Стас"))
    assert "одобрена" in ok and e.paused
    assert sent == []                                                       # ответ один, в группе


def test_group_evening_question_and_feedback(tmp_path):
    e, p, sent = setup(tmp_path)
    t = 1_764_000_000 - 1_764_000_000 % 86400 + 18 * 3600 + 60
    p.tick(t)
    asks = [kw for _, kw in sent if "вечерний вопрос" in kw.get("text", "")]
    assert len(asks) == 1 and asks[0]["chat_id"] == G
    p.awaiting_feedback["2"] = time.time()
    sent.clear()
    ans = p.reply(g(2, "грид рано выходит"))                               # без обращения, но это ответ на вопрос
    assert "Спасибо" in ans and "грид рано выходит" in (tmp_path / "feedback.csv").read_text()
    assert sent == []                                                       # владелец видит в группе, не дублируем


def test_chatid_helper_for_owner(tmp_path):
    e, p, sent = setup(tmp_path)
    p.group_id = ""
    ans = p.reply({"chat": {"id": -777, "type": "group"}, "from": {"id": 1}, "text": "/chatid"})
    assert "TELEGRAM_GROUP_CHAT_ID=-777" in ans
    assert p.reply({"chat": {"id": -777, "type": "group"}, "from": {"id": 2}, "text": "/chatid"}) is None


def test_group_menu(tmp_path):
    e, p, sent = setup(tmp_path)
    p.set_menu()
    scopes = [kw["scope"]["chat_id"] for m, kw in sent if m == "setMyCommands"]
    assert int(G) in scopes


def test_reply_to_trade_card_passes_card_to_ai(tmp_path):
    """В-4: «основание для входа в эту сделку» ответом на карточку — ИИ видит подпись карточки."""
    e, p, sent = setup(tmp_path)
    card = {"from": {"is_bot": True}, "caption": "✅ №А-512 · Пробой · SOL лонг\n   вход: пробой 20-часового максимума"}
    ans = p.reply(g(2, "Распиши основание для входа в эту сделку?", reply_to_message=card))
    assert "№А-512" in ans and "пробой 20-часового максимума" in ans
    human = {"from": {"id": 1, "is_bot": False}, "text": "секрет"}
    assert "секрет" not in (p.reply(g(1, "бот, а это?", "Стас", reply_to_message=human)) or "")
