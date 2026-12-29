import math

import pytest

import geo
from errors import Problem


@pytest.mark.parametrize("lat, lon", [(0, 0), (90, 180), (-90, -180), ("1.5", "2.5")])
def test_real_places_are_accepted(lat, lon):
    assert geo.check_place(lat, lon) == (float(lat), float(lon))


@pytest.mark.parametrize("lat, lon", [
    (91, 0), (0, 181), (math.nan, 0), (0, math.nan), (math.inf, 0), ("inf", 0), (None, 0), ("north", 0), ([], 0), (10**400, 0),
])
def test_anything_else_is_refused(lat, lon):
    with pytest.raises(Problem):
        geo.check_place(lat, lon)


@pytest.mark.parametrize("value", [0, -1, math.nan, math.inf, None, "fast"])
def test_a_speed_or_radius_must_be_above_zero(value):
    with pytest.raises(Problem, match="speed"):
        geo.check_above_zero(value, "speed")


def test_a_short_walk_over_the_date_line_stays_short():
    start, end = (0.0, 179.9), (0.0, -179.9)
    middle = geo.between(start, end, 0.5)
    assert abs(abs(middle[1]) - 180) < 1e-6
    assert geo.check_place(*geo.offset((0.0, 179.9999), 0, 100))
    assert geo.offset((90.0, 0.0), 5, 0)[0] == 90


def test_the_other_side_of_the_world_has_a_distance():
    """Rounding can make the sum a hair more than one there."""
    half = math.pi * 6371000
    for lat in range(-90, 91):
        for tenth in range(10):
            here = lat + tenth / 10 if lat < 90 else lat
            assert geo.distance((here, 0), (-here, 180)) == pytest.approx(half, rel=1e-6)
