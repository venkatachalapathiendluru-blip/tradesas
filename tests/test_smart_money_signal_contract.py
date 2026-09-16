"""The Smart Money card must be safe and useful for option buyers."""

from traps.signal_composer import get_trading_signal


def _inputs(ce_score, pe_score):
    def result(score):
        return {"score": score, "max_score": 5, "conditions": []}

    return result(ce_score), result(pe_score)


def test_three_of_five_is_wait(monkeypatch):
    monkeypatch.setattr(
        "traps.signal_composer.score_ce_buy",
        lambda *args: _inputs(3, 0)[0],
    )
    monkeypatch.setattr(
        "traps.signal_composer.score_pe_buy",
        lambda *args: _inputs(3, 0)[1],
    )
    result = get_trading_signal("NIFTY")
    assert result["action"] == "WAIT"
    assert result["confidence"] == "NONE"
    assert result["premium"] == 0


def test_four_of_five_is_actionable(monkeypatch):
    monkeypatch.setattr(
        "traps.signal_composer.score_ce_buy",
        lambda *args: _inputs(4, 0)[0],
    )
    monkeypatch.setattr(
        "traps.signal_composer.score_pe_buy",
        lambda *args: _inputs(4, 0)[1],
    )
    result = get_trading_signal("NIFTY")
    assert result["action"] == "BUY_CE"
    assert result["confidence"] in {"MEDIUM", "HIGH"}


def test_equal_scores_are_wait(monkeypatch):
    monkeypatch.setattr(
        "traps.signal_composer.score_ce_buy",
        lambda *args: _inputs(4, 4)[0],
    )
    monkeypatch.setattr(
        "traps.signal_composer.score_pe_buy",
        lambda *args: _inputs(4, 4)[1],
    )
    result = get_trading_signal("NIFTY")
    assert result["action"] == "WAIT"
    assert result["premium"] == 0
