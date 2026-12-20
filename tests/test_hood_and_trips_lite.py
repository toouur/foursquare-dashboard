"""Neighbourhood spelling twins (city pages) and the departure city in trips_lite (companions)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from gen_companions import trips_lite  # noqa: E402
from gen_country_pages import _hood_spellings  # noqa: E402


def test_hood_spellings_merge_to_most_frequent():
    rows = [{"neighborhood": "Râșcani"}] * 487 + [{"neighborhood": "Rîșcani"}] * 2 + [{"neighborhood": "Centru"}]
    m = _hood_spellings(rows)
    assert m["Rîșcani"] == "Râșcani" and m["Râșcani"] == "Râșcani" and m["Centru"] == "Centru"


def test_hood_spellings_cedilla_and_blank():
    rows = [{"neighborhood": "Poșta Veche"}, {"neighborhood": "Poşta Veche"}, {"neighborhood": "Poșta Veche"}, {"neighborhood": ""}]
    m = _hood_spellings(rows)
    assert set(m.values()) == {"Poșta Veche"} and "" not in m


def _trip(cities):
    return {"id": 1, "name": "t", "start_date": "2026-05-16", "end_date": "2026-05-18", "checkin_count": len(cities),
            "duration": 3, "checkins": [{"ts": 1000 + i, "city": c} for i, c in enumerate(cities)]}


def test_trips_lite_departure_city_and_single_city_flag():
    lite = trips_lite([_trip(["Minsk", "Minsk", "Mogilev"]), _trip(["Hrodna", "Hrodna"])])
    assert lite[0][9] == "Minsk" and lite[0][10] == 0
    assert lite[1][9] == "Hrodna" and lite[1][10] == 1
