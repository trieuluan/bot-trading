import math

import pytest

from backend.app import risk_caps
from backend.app.risk_caps import DEFAULTS, RiskCaps


def caps(**kw):
    return RiskCaps(**{**risk_caps.as_dict(DEFAULTS), **kw})

def test_defaults_valid_and_not_above():
    assert risk_caps.validate_caps(DEFAULTS) and risk_caps.above_default(DEFAULTS) == []
    assert risk_caps.above_default(caps(risk_total=0.05, gross_max=3.0, beta_max=4)) == ["risk_total", "beta_max", "gross_max"]
    assert risk_caps.above_default(caps(risk_per_trade=0.001, daily_loss=0.02)) == []

@pytest.mark.parametrize("kw", [dict(risk_per_trade=0), dict(risk_per_trade=-1), dict(risk_total=math.nan),
                                dict(gross_max=math.inf), dict(gross_max=0), dict(risk_per_trade=1.5, risk_total=1.0),
                                dict(risk_per_trade=0.05, risk_total=0.04), dict(risk_total=1.5),
                                dict(risk_per_pair=0.06), dict(risk_per_pair=0.001), dict(beta_max=0), dict(beta_max=1.5),
                                dict(daily_loss=0), dict(daily_loss=1.01), dict(daily_loss_mode="x")])
def test_absurd_rejected(kw):
    with pytest.raises(ValueError):
        risk_caps.validate_caps(caps(**kw))

def test_above_default_valid():
    risk_caps.validate_caps(caps(risk_per_trade=0.01, risk_per_pair=0.05, risk_total=0.2, beta_max=10, gross_max=10,
                                 daily_loss=1.0, daily_loss_mode="halt"))
def test_study_spec_hash_ignores_caps_but_moves_with_study():
    kw = dict(configs={"a": {"x": 1}}, universe="MEXC", timeframes={"a": [14400]}, start_at=1000, commit="c1")
    h = risk_caps.study_spec_hash(**kw)
    assert h == risk_caps.study_spec_hash(**kw)
    assert h != risk_caps.study_spec_hash(**{**kw, "commit": "c2"})
    assert h != risk_caps.study_spec_hash(**{**kw, "start_at": 2000})
    assert h != risk_caps.study_spec_hash(**{**kw, "configs": {"a": {"x": 2}}})
    assert h != risk_caps.study_spec_hash(**{**kw, "universe": "other"})
