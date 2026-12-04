"""04.12 аудитор: постоянная часть системы мозга — свой блок кэша, живая — отдельный; смена живой не переписывает постоянную."""
from tradebot.crypto import think


def test_blocks_split_static_and_live():
    b = think._blocks("ЗАКОНЫ" + think.CUT + "СИТУАЦИЯ")
    assert [x["text"] for x in b] == ["ЗАКОНЫ", "СИТУАЦИЯ"]
    assert all(x["cache_control"]["ttl"] == "1h" for x in b)


def test_blocks_without_live_is_one_block():
    assert len(think._blocks("ЗАКОНЫ")) == 1


def test_system_static_part_stable_and_live_after_cut(tmp_path):
    t = think.Thinker(tmp_path, call=lambda s, u: ("{}", 0.0))
    s = t._system_build()
    head, cut, tail = s.partition(think.CUT)
    assert cut and "СИТУАЦИЯ ЧАСА" in tail and "СИТУАЦИЯ ЧАСА" not in head
    assert len(head) > 5 * len(tail)               # почти всё — в дешёвом постоянном кэше
    assert t._system_build().partition(think.CUT)[0] == head
