"""04.12 сверка торговли с правилами: учебный кошелёк — второе направление, а не копия ставки ядра.
На сервере sch_grid_short открывал те же лоты, что сетка ядра (SEI, NEAR в одну минуту), sch_cta_* — те же шорты, что
CTA ядра. Сторож класса: ни один направленный рукав кошелька не входит в монету, где ядро уже стоит в ту же сторону."""
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import Sleeve

T0 = 1_764_000_000


def _eng(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKET_SIDE_GUARD", "off")
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    bars = [Bar(T0 - (120 - i) * 3600, 100, 100.5, 99.5, 100 + (i % 2) * 0.1) for i in range(120)]
    e.hist["SOL"] = bars
    e.prices = {"SOL": bars[-1].close}
    e.now = T0
    for n in ("sch_grid_short", "sch_cta_trend", "sch_pairs"):
        e.account.sleeves[n] = Sleeve(1000.0)
    return e


def test_school_sleeve_same_idea_half_size(tmp_path, monkeypatch):
    """05.12 09:45 NY (Станислав: «всё ради прибыли»; правило №8): та же идея на монете ядра — не отказ, а ×0,5
    с тенью (rulebook.HALF «кошелёк: та же идея»); концентрацию держат потолок монеты, бета-потолок, гэп-стресс."""
    from tradebot.crypto import rulebook
    e = _eng(tmp_path, monkeypatch)
    e.account.sleeves["grid"].pos("SOL").qty = -1.0                      # ядро уже в шорте SOL сеткой
    q, verdict, why = e.brain._check_open("sch_grid_short", "SOL", -1.0, 100.0, False, maker=True)
    assert "той же идеей" in why and q < 0 and abs(q) <= 0.5 + 1e-9, (q, why)
    e.account.sleeves["grid"].pos("SOL").qty = 0.0
    e.account.sleeves["trend"].pos("SOL").qty = -1.0                     # ядро в шорте трендом
    q, verdict, why = e.brain._check_open("sch_cta_trend", "SOL", -1.0, 100.0, False, maker=True)
    assert "той же идеей" in why and abs(q) <= 0.5 + 1e-9, (q, why)
    assert rulebook.mode(e, "кошелёк: та же идея — ядро уже держит шорт") == "half"


def test_other_idea_is_not_a_duplicate_half_size(tmp_path, monkeypatch):
    """05.12 аудитор (1729 отказов «не дублирует», загрузка 32% в падении): сетка кошелька продаёт отскоки, а ядро держит
    шорт тренда — это другая идея: вход ×0,5 (правило 8, rulebook.HALF), не отказ."""
    from tradebot.crypto import rulebook
    e = _eng(tmp_path, monkeypatch)
    e.account.sleeves["trend"].pos("SOL").qty = -1.0
    q, verdict, why = e.brain._check_open("sch_grid_short", "SOL", -1.0, 100.0, False, maker=True)
    assert "не дублирует ядро" not in why, why
    assert q < 0 and abs(q) <= 0.5 + 1e-9, (q, verdict, why)              # вход идёт, размер не больше ×0,5
    assert "кошелёк: другая идея" in rulebook.HALF
    assert rulebook.mode(e, "кошелёк: другая идея — ядро держит шорт") == "half"


def test_neutral_leg_and_free_coin_not_blocked_by_dup_rule(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    e.account.sleeves["grid"].pos("SOL").qty = -1.0
    _, _, why = e.brain._check_open("sch_pairs", "SOL", -1.0, 100.0, False, maker=True)
    assert "не дублирует ядро" not in why                                 # нога пары — часть нейтральной книги
    e.account.sleeves["grid"].pos("SOL").qty = 0.0
    _, _, why = e.brain._check_open("sch_grid_short", "SOL", -1.0, 100.0, False, maker=True)
    assert "не дублирует ядро" not in why                                 # монета свободна — рукав входит
    monkeypatch.setenv("SCHOOL_NO_DUP", "off")
    e.account.sleeves["grid"].pos("SOL").qty = -1.0
    _, _, why = e.brain._check_open("sch_grid_short", "SOL", -1.0, 100.0, False, maker=True)
    assert "не дублирует ядро" not in why
