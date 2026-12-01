from tradebot.crypto import decide as dc
from tradebot.crypto import directives as dr


def ctx(vs, **kw):
    c = {"bot": "trend", "coin": "ETH", "side": "лонг", "price": 100.0, "atr": 1.0, "votes": vs, "learn": {}, "risk": {}}
    c.update(kw)
    return c


def test_clear_for_full_size():
    d = dc.decide(ctx([("a", 1, "x"), ("b", 1, "y"), ("c", 0, "z")]))
    assert d["choice"] == dc.FULL and d["mult"] == 1.0 and not dc.quality(d["text"])
    assert "тезис отменит: цена 99" in d["text"] and "не «" in d["text"]


def test_slightly_against_half_and_clearly_against_skip():
    d = dc.decide(ctx([("a", -1, "x"), ("b", 0, "y"), ("c", 0, "z")]))
    assert d["choice"] == dc.HALF and d["mult"] == 0.5
    d = dc.decide(ctx([("a", -1, "x"), ("b", -1, "y"), ("c", -1, "z"), ("e", 1, "q")]))
    assert d["choice"] == dc.SKIP and d["mult"] == 0.0


def test_learning_and_efficiency_move_the_choice():
    vs = [("a", 1, "x"), ("b", 0, "y"), ("c", 0, "z")]
    assert dc.decide(ctx(vs))["choice"] == dc.FULL
    bad = dc.decide(ctx(vs, learn={"mean": -0.02, "n": 30, "src": "бумага", "win": 0.3},
                        eff={"wrong": 0.5, "n": 10, "hint": "часто зря"}))
    assert bad["choice"] in (dc.HALF, dc.SKIP) and "часто зря" in bad["text"]


def test_quality_catches_template():
    assert dc.quality("одобрено: в пределах всех лимитов")
    assert "нет условия отмены тезиса" in dc.quality("варианты: «а» «б» «в» не «а» • • • ожидание:")


def test_directives_lifecycle(tmp_path):
    b = dr.Book(tmp_path)
    assert b.add("основной", "trend", "*", "no_long", "6", "BTC ломает поддержку, лонги ждут", 0).startswith("🧭 Мозг принял")
    assert b.add("основной", "trend", "*", "boom", "6", "неизвестный вид директивы", 0).startswith("❌")
    assert b.add("основной", "trend", "*", "half", "6", "", 0).startswith("❌")   # без причины не берём
    q, notes, refuse = b.apply(100, "trend", "ETH", 1.0, False)
    assert q == 0 and refuse.startswith("директива Центра Ц-1") and notes
    q, notes, refuse = b.apply(100, "trend", "ETH", -1.0, False)
    assert q == -1.0 and not refuse                               # шорт не трогает
    assert b.apply(7 * 3600, "trend", "ETH", 1.0, False)[0] == 1.0  # срок вышел
    b.add("основной", "*", "ETH", "trail=1.0", "4", "узкий скользящий на ETH до выхода данных", 0)
    assert b.trail(10, "grid", "ETH") == 1.0 and b.trail(10, "grid", "BTC") is None
    assert "Ц-1" in dr.Book(tmp_path).text(100)                  # переживает перезапуск
    assert "снята" in b.cancel("Ц-1")


def test_directive_lines_parse():
    adds, dels = dr.parse("Пояснение\n!directive основной trend * half 12 отдаём прибыль на откатах\n!undirective арена Ц-3")
    assert adds == [("основной", "trend", "*", "half", "12", "отдаём прибыль на откатах")] and dels == [("арена", "Ц-3")]


def test_law_voices_cap_but_do_not_refuse():
    vs = [("a", 1, "x"), ("b", 1, "y"), ("c", 1, "z")]
    d = dc.decide(ctx(vs, laws=[("закон Т-3", -1, "Т-3 не догонять — размер вдвое")], cap_half="Т-3 не догонять",
                      time_stop="бот обычно доходит до результата за ~6 ч"))
    assert d["choice"] == dc.HALF and "закон Т-3" in d["text"] and "по времени (В-3)" in d["text"]
    assert not dc.quality(d["text"])
