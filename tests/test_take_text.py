from tradebot.crypto.arena import _take_text


def test_formal_cta_target_written_as_words():
    """Т-828: формальная цель CTA (−90%) не должна выглядеть числом-ошибкой в плане сделки."""
    assert _take_text(0.0557, 0.0557 * 0.1) == "цели нет (держим тренд до разворота)"
    assert _take_text(100.0, 190.0).startswith("цели нет")
    assert _take_text(100.0, 104.0) == "цель 104"
