from aquasentinel_ml.domain import do_saturation_mg_l, unionized_ammonia_fraction


def test_unionized_fraction_matches_published_value():
    # about 5% at pH 8 and 25 C (Emerson et al. 1975)
    assert abs(float(unionized_ammonia_fraction(8.0, 25.0)) - 0.054) < 0.004


def test_unionized_fraction_rises_with_ph_and_temperature():
    assert unionized_ammonia_fraction(9.0, 25) > unionized_ammonia_fraction(8.0, 25)
    assert unionized_ammonia_fraction(8.0, 30) > unionized_ammonia_fraction(8.0, 20)


def test_do_saturation_reasonable():
    assert abs(float(do_saturation_mg_l(20.0)) - 9.1) < 0.3
    assert do_saturation_mg_l(30.0) < do_saturation_mg_l(20.0)