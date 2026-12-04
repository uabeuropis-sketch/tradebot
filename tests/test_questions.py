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
    assert p.reply(g(2, "Стас, ладно, посмотрим", 611)) is None      # без вопроса — просто разговор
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


def test_release_intro_once_per_version(tmp_path):
    e, p, sent = setup(tmp_path)
    assert p.release_intro("v1.14")
    txt = [kw["text"] for m, kw in sent if m == "sendMessage"]
    assert txt and "Добро пожаловать в новую версию Mercury Trading" in txt[0] and "ЦИФРЫ СЕЙЧАС" in "".join(txt)
    assert all(len(t) <= 3900 for t in txt) and not any("Т-" in t[:12] for t in txt)
    assert not p.release_intro("v1.14")
    assert p.release_intro("v1.15")


def test_split_parts_keeps_paragraphs():
    from tradebot.crypto.panel import split_parts
    text = "\n\n".join(["а" * 1500, "б" * 1500, "в" * 1500, "г" * 9000])
    parts = split_parts(text)
    assert all(len(x) <= 3800 for x in parts) and "".join(parts).replace("\n", "") == text.replace("\n", "")
    assert parts[0] == "а" * 1500 + "\n\n" + "б" * 1500


def test_release_intro_falls_back_to_intro_without_doc(tmp_path, monkeypatch):
    from tradebot.crypto import panel as panel_mod
    monkeypatch.setattr(panel_mod, "RELEASE_DOC", tmp_path / "нет.md")
    e, p, sent = setup(tmp_path)
    assert p.release_intro("v9")
    txt = [kw["text"] for m, kw in sent if m == "sendMessage"]
    assert txt and "обновлена до v9" in txt[0] and "Как устроено принятие решений" in txt[0]


def test_vote_buttons_owner_decides(tmp_path):
    e, p, sent = setup(tmp_path)
    called = []
    p.on_decided = lambda: called.append(1)
    p.post_vote("Р-3", "🗳 Нужно решение\nСузить грид до 1.5%?")
    (m, kw), = sent
    assert kw["chat_id"] == G and kw["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "v:3:y"
    sent.clear()
    p.on_callback({"id": "c1", "data": "v:3:y", "from": {"id": 2, "first_name": "Сергей"},
                   "message": {"chat": {"id": int(G)}, "message_id": 10}})
    assert not called and any("Сергей по Р-3: ✅ за" in kw.get("text", "") for _, kw in sent)
    p.on_callback({"id": "c2", "data": "v:3:n", "from": {"id": 1, "first_name": "Стас"},
                   "message": {"chat": {"id": int(G)}, "message_id": 10}})
    assert called == [1] and any("Р-3 отклонено" in kw.get("text", "") for _, kw in sent)
    p.on_callback({"id": "c3", "data": "v:3:y", "from": {"id": 1}, "message": {"chat": {"id": int(G)}, "message_id": 10}})
    assert called == [1]                                               # повторное нажатие не меняет решение
    log = (tmp_path / "votes.csv").read_text()
    assert "мнение" in log and "отклонено" in log and "одобрено" not in log
    p.on_callback({"id": "c4", "data": "v:3:y", "from": {"id": 99}, "message": {}})
    assert "одобрено" not in (tmp_path / "votes.csv").read_text()


def test_idea_template_and_missing_parts(tmp_path):
    e, p, sent = setup(tmp_path)
    assert "вход:" in p.reply(g(2, "/idea", 1))
    ans = p.reply(g(2, "/idea грид шире на SOL", 2))
    assert "допиши: вход, выход, стоп" in ans
    ans = p.reply(g(2, "/idea SOL 1ч: вход лонг на откате к SMA50, тейк +3%, стоп −1.5%", 3))
    assert "Все части есть" in ans


def test_shadow_runs_next_to_control(tmp_path, monkeypatch):
    from tradebot.crypto import arena as ar
    from tradebot.crypto.config import CryptoConfig
    monkeypatch.setattr(ar, "SHADOW_BASE", {})
    monkeypatch.setattr(ar, "ARENA_BOTS", dict(ar.ARENA_BOTS))
    monkeypatch.setattr(ar, "ARENA_NAMES", dict(ar.ARENA_NAMES))
    ar.register_shadow("grid15", "grid", "грид 1.5%", {"step": 0.015})
    a = ar.ArenaEngine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    names = [b.name for b in a.bots]
    assert "grid15" in names and "orig_grid" in names
    sh = next(b for b in a.bots if b.name == "grid15")
    assert sh.step == 0.015
    assert abs(a.account.sleeves["grid15"].capital - a.account.sleeves["orig_grid"].capital) < 1e-6
    assert "рано судить" in a.table()


def test_telegram_error_logged_without_token(tmp_path, monkeypatch, capsys):
    import requests
    from tradebot.crypto import panel as pm
    e, p, sent = setup(tmp_path)
    p.token = "123:SECRET"
    del p._call                                                # настоящий _call

    class R:
        ok, status_code = False, 400
        def json(self): return {"description": "Bad Request: chat not found"}
        def raise_for_status(self): raise requests.HTTPError("https://api.telegram.org/bot123:SECRET/sendMessage")
    monkeypatch.setattr(pm.requests, "post", lambda *a, **k: R())
    p.send_to("2", "привет")
    out = capsys.readouterr().out
    assert "chat not found" in out and "чат 2" in out and "SECRET" not in out


def test_release_intro_partner_not_marked_if_undelivered(tmp_path):
    import requests
    e, p, sent = setup(tmp_path, group="")

    def call(method, **kw):
        if kw.get("chat_id") == "2":
            raise requests.HTTPError("403")
        sent.append((method, kw))
        return {}
    p._call = call
    p.release_intro("v9")
    assert any(kw["chat_id"] == "1" for _, kw in sent)
    assert p._intro_once("2")                    # письмо не дошло — при первом сообщении пришлём снова


def test_group_migration_to_supergroup_followed(tmp_path):
    e, p, sent = setup(tmp_path, group="-5316")
    assert p.reply({"chat": {"id": -5316, "type": "group"}, "from": {"id": 1}, "migrate_to_chat_id": -100777}) is None
    assert p.group_id == "-100777"
    p2 = CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="", group_id="-5316")
    assert p2.group_id == "-100777"                        # после перезапуска помнит новый номер


def test_group_understands_requests_without_bot_word(tmp_path):
    e, p, sent = setup(tmp_path)
    assert p.reply(g(1, "дай полный отчет по сегодняшнему дню", 1, "Стас")).startswith("ИИ:")
    assert p.reply(g(2, "Покажи, что с ETH", 2)).startswith("ИИ:")
    assert p.reply(g(1, "Серёг, дай знать, когда будешь", 3, "Стас")) is None   # людям — молчим
    assert p.reply(g(1, "ну и рынок сегодня", 4, "Стас")).startswith("ИИ:")       # всё в группе — к боту
    assert p.reply(g(1, "спасибо!", 5, "Стас")) is None


def test_unknown_question_goes_to_curator(tmp_path):
    e, p, sent = setup(tmp_path)
    p.ask_fn = lambda q, ctx, who: "🤖 КУРАТОР: нужны данные по фандингу за месяц"
    ans = p.reply(g(1, "какой фандинг был по SOL в октябре?", 70, "Стас"))
    assert "В-1" in ans and "Центр принятия решений" in ans and "фандингу" in ans and "🔖" not in ans
    assert "к куратору" in (tmp_path / "questions.csv").read_text()
    p.ask_fn = lambda q, ctx, who: "🤖 Нет связи с ИИ, попробуй через минуту."
    assert "В-2" in p.reply(g(2, "что с рынком?", 71))


def test_slow_reply_notice(tmp_path, monkeypatch):
    import time as _t
    from tradebot.crypto import panel as pm
    monkeypatch.setattr(pm, "SLOW_REPLY_SEC", 0.05)
    e, p, sent = setup(tmp_path)
    t = p._slow_notice(G, 5)
    _t.sleep(0.2)
    assert any("Принял" in kw.get("text", "") for _, kw in sent)
    sent.clear()
    t = p._slow_notice(G, 6)
    t.cancel()
    _t.sleep(0.2)
    assert sent == []


class _FakeStocks:
    def __init__(self):
        import threading
        self.lock = threading.Lock()
        self.resumed = None

    def table(self):
        return "Всего $20,000\nУсреднение 2x: $10,000 (+0.0%)"

    def resume(self, name=""):
        self.resumed = name
        return f"▶️ {name or 'Акции'} снова работает"


def test_stocks_commands(tmp_path):
    from tradebot.crypto.panel import handle, VIEW_CMDS
    from tradebot.crypto.engine import Engine
    from tradebot.crypto.config import CryptoConfig
    eng = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    assert "выключены" in handle(eng, "/stocks", {})
    eng.stocks = _FakeStocks()
    assert "Всего $20,000" in handle(eng, "/stocks", {}, viewer=True)
    assert "/stocks" in VIEW_CMDS and "/stocks_resume" not in VIEW_CMDS
    assert "Нет" not in handle(eng, "/stocks_resume sideavg2x", {})
    assert eng.stocks.resumed == "sideavg2x"
    handle(eng, "/stocks_resume", {})
    assert eng.stocks.resumed == ""
    assert "Акции (бумага Alpaca)" in eng._stocks_block()


def test_no_owner_or_curator_words_in_bot_texts():
    """29.11: в текстах бота нет «владелец» и «куратор», обращения идут в Центр принятия решений."""
    import re
    from pathlib import Path
    from tradebot.crypto import assistant, ops
    texts = [panel_mod.HELP, panel_mod.PARTNER_HELP, panel_mod.VIEW_HELP, ops.OPS_HELP]   # SYSTEM для ИИ сам запрещает эти слова
    texts += [d for _, d in panel_mod.MENU_PARTNER + panel_mod.MENU_GROUP + panel_mod.MENU_VIEW]
    src = re.sub(r'"""[\s\S]*?"""', "", Path(panel_mod.__file__).read_text())   # docstrings — для разработчика
    src = re.sub(r"#[^\n]*", "", src)
    strings = [m for m in re.findall(r'f?"([^"\n]*)"', src)]
    strings = [x for x in strings if x != "к куратору"]       # внутренняя метка в questions.csv
    for t in texts + strings:
        assert "владел" not in t.lower() and "куратор" not in t.lower(), t


def test_escalation_triggers_quick_export(tmp_path):
    e, p, sent = setup(tmp_path)
    calls = []
    p.on_decided = lambda: calls.append(1)
    p.ask_fn = lambda q, ctx, who: "КУРАТОР: нужны данные"
    ans = p.reply(g(2, "бот, сколько фандинг за год?", 900))
    assert "Центр принятия решений" in ans and calls == [1]


def test_escalation_knocks_inbox(tmp_path):
    e, p, sent = setup(tmp_path)
    knocks = []
    p.on_question = lambda qid, who, text, why: knocks.append((qid, who, text))
    p.ask_fn = lambda q, ctx, who: "КУРАТОР: нужны данные"
    p.reply(g(2, "бот, сколько фандинг за год?", 901))
    assert knocks and knocks[0][0] == "В-1" and "фандинг" in knocks[0][2]


def test_push_inbox_roundtrip(tmp_path):
    import subprocess
    from tradebot.crypto.export import push_inbox
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "inbox", str(remote)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "inbox", str(seed)], check=True)
    (seed / "README.md").write_text("x")
    for c in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "s"],
              ["push", "-q", str(remote), "inbox"]):
        subprocess.run(["git", "-C", str(seed), *c], check=True)
    assert push_inbox(tmp_path / "work", str(remote), None, "2026-11-29-0800-q1", "В-1 от Сергей\nвопрос") == "отправлено"
    push_inbox(tmp_path / "work", str(remote), None, "2026-11-29-0801-q2", "второй")
    files = subprocess.run(["git", "--git-dir", str(remote), "ls-tree", "-r", "--name-only", "inbox"],
                           capture_output=True, text=True).stdout
    assert "inbox/2026-11-29-0800-q1.md" in files and "inbox/2026-11-29-0801-q2.md" in files and "README.md" in files
