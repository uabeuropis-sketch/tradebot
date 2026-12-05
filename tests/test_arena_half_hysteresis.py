"""Т-987: порог «риск вдвое» арены с зазором — сообщение не мигает на границе −20%."""
from tradebot.crypto.arena import half_state


def test_half_state_has_hysteresis_no_flapping_on_threshold():
    st, flips = False, 0
    for dd in [-0.199, -0.201, -0.199, -0.201, -0.198, -0.202, -0.17, -0.16]:
        new = half_state(st, dd, 0.20)
        flips += new != st
        st = new
    assert flips == 1 and st is True            # вошёл один раз и держит вдвое до −15%
    assert half_state(True, -0.149, 0.20) is False
    assert half_state(False, -0.19, 0.20) is False
