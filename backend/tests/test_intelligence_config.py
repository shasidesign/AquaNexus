import pytest

from app.config import Settings


def test_critical_do_threshold_is_configurable_and_physically_bounded():
    assert Settings(critical_do_mg_l=3.0).critical_do_mg_l == 3.0
    for value in (0, -1, 25.1, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="CRITICAL_DO_MG_L"):
            Settings(critical_do_mg_l=value)
