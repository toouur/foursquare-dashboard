"""City inference: generic merge names stay local, unreviewed cities via real check-ins."""
import csv

from transform import apply_transforms, build_blank_city_resolver, drop_foreign_city_on_country_rows


def _review(tmp_path, points):
    p = tmp_path / "city_merge_normalized_review.csv"
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["decision_source", "resolved_city", "low_volume_checkins_detail",
                                           "country", "lat", "lng"])
        w.writeheader()
        for city, country, lat, lng in points:
            w.writerow({"decision_source": "BLANK_CITY_INFERRED", "resolved_city": city,
                        "low_volume_checkins_detail": "", "country": country, "lat": lat, "lng": lng})
    return build_blank_city_resolver(p)


def _row(city, country, lat, lng, ts="1"):
    return {"date": ts, "city": city, "country": country, "lat": str(lat), "lng": str(lng),
            "venue_id": "", "category": "Café"}


def test_downtown_of_another_city_is_not_cairo(tmp_path):
    resolver = _review(tmp_path, [("Alexandria", "Egypt", 31.20, 29.92)])
    rows = [_row("Cairo", "Egypt", 30.05, 31.24, str(i)) for i in range(3)]
    rows += [_row("Downtown", "Egypt", 30.046, 31.238, "10"),     # downtown Cairo
             _row("Downtown", "Egypt", 31.196, 29.898, "11")]     # downtown Alexandria
    apply_transforms(rows, {"city_merge": {"Downtown": "Cairo"}}, blank_city_resolver=resolver)
    assert rows[3]["city"] == "Cairo"
    assert rows[4]["city"] == "Alexandria" and rows[4]["city_inferred"] == "1"


def test_blank_row_takes_unreviewed_city_of_a_nearby_checkin(tmp_path):
    # the review only knows Charleroi (~90 km away); real check-ins name Liège
    resolver = _review(tmp_path, [("Charleroi", "Belgium", 50.41, 4.44)])
    rows = [_row("Liège", "Belgium", 50.633, 5.575, str(i)) for i in range(3)]
    rows.append(_row("", "Belgium", 50.6354, 5.5806, "10"))
    apply_transforms(rows, {}, blank_city_resolver=resolver)
    assert rows[3]["city"] == "Liège"


def test_reviewed_points_still_decide_near_them(tmp_path):
    # a suburb Foursquare labels with the big city's name keeps its reviewed name
    resolver = _review(tmp_path, [("Zarechye", "Belarus", 53.955, 27.385)])
    rows = [_row("Minsk", "Belarus", 53.956, 27.383, str(i)) for i in range(3)]
    rows.append(_row("", "Belarus", 53.958, 27.386, "10"))
    apply_transforms(rows, {}, blank_city_resolver=resolver)
    assert rows[3]["city"] == "Zarechye"


def test_country_row_keeps_a_border_twin_city():
    rows = [_row("Sculeni", "Moldova", 47.33, 27.62, "1"), _row("Sculeni", "Moldova", 47.33, 27.62, "2"),
            _row("Sculeni", "Romania", 47.317, 27.61, "3"),
            dict(_row("Sculeni", "Romania", 45.8, 24.9, "4"), category="Country"),
            dict(_row("Minsk", "Russia", 54.5, 31.0, "5"), category="Country")]
    rows.insert(0, _row("Minsk", "Belarus", 53.9, 27.56, "0"))
    assert drop_foreign_city_on_country_rows(rows) == 1
    assert rows[4]["city"] == "Sculeni" and rows[5]["city"] == ""


def test_neighbours_fill_takes_the_nearest_check_in_before_the_review(tmp_path):
    """settings.yaml blank_city_fill: neighbours — a young, dense archive knows its
    own towns better than the reviewed table's 90 km centroid."""
    rows = [_row("Zelva", "Belarus", "53.150", "24.820", ts="1000"),
            _row("", "Belarus", "53.152", "24.818", ts="900000")]
    resolver = _review(tmp_path, [("Slonim", "Belarus", 53.09, 25.31)])
    apply_transforms(rows, {"blank_city_fill": "neighbours"}, blank_city_resolver=resolver)
    assert rows[1]["city"] == "Zelva" and rows[1]["city_inferred"] == "1"


# ── Whole-country check-ins: the point of entry (transform.place_country_pins) ──

SIDES = {"Dolostsy|Russia": {"Belarus": "Yukhavichy"}, "rail": {"_name": "x", "Lithuania": "Kena"},
         "Losha|Belarus": {"Lithuania": "Šumskas"}}


def _place(tmp_path, rows, **mappings):
    """`rows`: (minute, city, country, category[, venue_id]) → the cities after the transform."""
    out = [dict(_row(city, country, 55.0, 24.0, str(1_600_000_000 + m * 60)), category=cat,
                venue_id=(vid or [""])[0]) for m, city, country, cat, *vid in rows]
    apply_transforms(out, {"border_sides": SIDES, **mappings}, blank_city_resolver=_review(
        tmp_path, [("Calarasi", "Moldova", 55.0, 24.0), ("Kaunas", "Lithuania", 55.0, 24.0)]))
    return [r["city"] for r in out]


def test_country_check_in_is_the_point_of_entry(tmp_path):
    # Vilnius comes first in time after it, the border post is where the country began
    assert _place(tmp_path, [(0, "Muravyovka", "Belarus", "Border Crossing"),
                             (40, "Medininkai", "Lithuania", "Border Crossing"),
                             (70, "Vilnius", "Lithuania", "Road"),
                             (75, "", "Lithuania", "Country"),
                             (80, "Vilnius", "Lithuania", "City")])[3] == "Medininkai"


def test_country_check_in_after_a_flight_is_the_airport_not_the_country_centre(tmp_path):
    assert _place(tmp_path, [(0, "Istanbul", "Turkey", "Airport Gate"),
                             (5, "Istanbul", "Turkey", "Plane"),
                             (100, "Chișinău", "Moldova", "International Airport"),
                             (130, "", "Moldova", "Country")])[3] == "Chișinău"


def test_country_check_in_without_a_post_on_this_side(tmp_path):
    left = (0, "Dolostsy", "Russia", "Border Crossing")
    assert _place(tmp_path, [left, (20, "", "Belarus", "Country"),
                             (80, "Polotsk", "Belarus", "City")])[1] == "Yukhavichy"
    # a venue id beats the city of the post; an unknown post falls to the next check-in
    assert _place(tmp_path, [(0, "Losha", "Belarus", "Border Crossing", "rail"),
                             (5, "", "Lithuania", "Country")])[1] == "Kena"
    assert _place(tmp_path, [(0, "Hong Kong", "Hong Kong", "Platform"), (40, "", "China", "Country"),
                             (105, "Guangzhou", "China", "City")])[1] == "Guangzhou"


def test_country_check_in_long_after_entry_is_where_you_were(tmp_path):
    day = 24 * 60
    assert _place(tmp_path, [(0, "Guarulhos", "Brazil", "International Airport"),
                             (10 * day, "Rio de Janeiro", "Brazil", "Structure"),
                             (10 * day + 23, "", "Brazil", "Country"),
                             (10 * day + 57, "Rio de Janeiro", "Brazil", "Road")])[2] == "Rio de Janeiro"


def test_country_check_in_alone_stays_blank_and_a_manual_fix_wins(tmp_path):
    assert _place(tmp_path, [(0, "", "Moldova", "Country")]) == [""]
    assert _place(tmp_path, [(0, "Sentsyury", "Belarus", "Border Crossing"), (1, "", "Russia", "Country"),
                             (4, "Krasnoye", "Russia", "Rail Station"), (9, "Buda", "Russia", "Road")],
                  city_fixes={"1600000060": "Krasnoye"})[1] == "Krasnoye"


def test_vehicle_without_a_city_belongs_to_the_city_it_left(tmp_path):
    resolver = _review(tmp_path, [("Călărași", "Moldova", 47.25, 28.31)])
    t0 = 1798761600 + 86400
    def at(h, city, country="Moldova", cat="Rail Station", lat=47.20, lng=28.43):
        return dict(_row(city, country, lat, lng, str(int(t0 + h * 3600))), category=cat)
    rows = [at(0, "Chișinău"), at(1, "", cat="Train"), at(1.5, "", cat="Café"),     # the train, a café there
            at(20, "", cat="Bus Line"),                                            # left long ago
            at(21, "Chișinău"), at(22, "", "Romania", cat="Train"),                # not across a border
            at(23, "Ungheni"), at(23.2, "Cornești", cat="Train")]                  # Foursquare's own city stays
    old = [dict(r, date=str(int(r["date"]) - 400 * 86400)) for r in (at(0, "Chișinău"), at(1, "", cat="Train"))]
    rows = old + rows
    apply_transforms(rows, {}, blank_city_resolver=resolver)
    assert [r["city"] for r in rows[2:6]] == ["Chișinău", "Chișinău", "Călărași", "Călărași"]
    assert rows[7]["city"] != "Chișinău" and rows[9]["city"] == "Cornești"
    assert rows[1]["city"] == "Călărași"                                           # before 2027: by hand only


SQUARE = [{"city": "Kopishche", "country": "Belarus",
           "outline": [[53.96, 27.65], [53.96, 27.67], [53.95, 27.67], [53.95, 27.65]]}]


def test_a_hand_drawn_outline_names_the_town():
    rows = [_row("Minsk", "Belarus", 53.955, 27.66, "1"),                            # inside
            _row("", "Belarus", 53.955, 27.66, "2"),                                 # inside, no city
            _row("Minsk", "Belarus", 53.94, 27.66, "3"),                             # outside
            dict(_row("Minsk", "Belarus", 53.955, 27.66, "4"), category="Bus Line"),  # boarded elsewhere
            _row("Minsk", "Belarus", 53.955, 27.66, "5"),                            # fixed by hand
            dict(_row("Minsk", "Belarus", 53.955, 27.66, "6"), venue_id="v1")]       # pinned by hand
    apply_transforms(rows, {"districts": SQUARE, "city_fixes": {"5": "Minsk"},
                            "venue_fixes": {"v1": {"city": "Minsk", "country": "Belarus"}}})
    assert [r["city"] for r in rows] == ["Kopishche", "Kopishche", "Minsk", "Minsk", "Minsk", "Minsk"]


def test_an_evening_on_the_edge_of_the_home_city_is_not_a_trip():
    from metrics.trips import detect_trips, home_area
    rows = [_row("Minsk", "Belarus", 53.90, 27.56, "1600000000")]
    rows += [_row("Minsk", "Belarus", 53.955, 27.66, str(1600000000 + i * 600)) for i in range(1, 7)]
    rows.append(_row("Minsk", "Belarus", 53.90, 27.56, "1600009000"))
    away = [dict(r) for r in rows]
    apply_transforms(rows, {"districts": SQUARE, "home_area": {"Minsk": ["Kopishche"]}})
    assert [r["city"] for r in rows[1:7]] == ["Kopishche"] * 6 and home_area(rows[1]) == "Minsk"
    assert detect_trips(rows, "Minsk") == []
    apply_transforms(away, {"districts": SQUARE})            # a town elsewhere is a trip
    assert len(detect_trips(away, "Minsk")) == 1
