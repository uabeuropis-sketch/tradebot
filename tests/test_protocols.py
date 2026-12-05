"""05.12 протоколы слабых мест: у каждого — признак, хозяин, страховка, выход; активные видит мозг."""
from tradebot.crypto import factor, protocols


def test_every_protocol_has_sign_owner_insurance_exit():
    keys = [p["key"] for p in protocols.PROTOCOLS]
    assert len(keys) == len(set(keys)) >= 6
    for p in protocols.PROTOCOLS:
        assert all(p[k].strip() for k in ("name", "sign", "owner", "insurance", "exit")), p["key"]


def test_one_bet_is_active_and_in_brief(tmp_path, monkeypatch):
    from tests.test_toolkit import _main
    e = _main(tmp_path, monkeypatch)
    monkeypatch.setattr(factor, "exposure", lambda eng: {"beta_pct": -0.27, "neutral_share": 0.0,
                                                         "gross_pct": 0.4, "beta_share": 0.9})
    monkeypatch.setattr(factor, "one_bet", lambda eng, x=None: True)
    b = protocols.brief(e)
    assert "одна ставка" in b and "хозяин риск-офис" in b and "выход:" in b
