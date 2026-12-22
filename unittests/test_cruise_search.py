"""Pure-helper tests for SearchRoyalCaribbeanCruises.py (no network)."""
import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import SearchRoyalCaribbeanCruises as scs  # noqa: E402


def make(**kw):
    base = dict(package="AL07W756", sail_date="2027-02-21", nights=7,
                name="Perfect Day CocoCay & Caribbean Cruise", ship_code="AL",
                ship_name="Allure of the Seas", port_code="MIA", port_name="Miami",
                dest_code="CARIB", dest_name="Caribbean", ports_seq="MIA_CCY_CZM_MIA",
                link="/booking/landing?x=1")
    base.update(kw)
    return scs.Sailing(**base)


@pytest.mark.parametrize("spec,expected", [
    ("7", (7, 7)), ("6-9", (6, 9)), ("6~9", (6, 9)), ("9-6", (6, 9)),
    ("10+", (10, None)), ("-5", (None, 5)), ("", (None, None)), (None, (None, None)),
])
def test_parse_nights(spec, expected):
    assert scs.parse_nights(spec) == expected


def test_parse_classes_aliases_and_order():
    assert scs.parse_classes("suite, balcony,inside") == ["INTERIOR", "BALCONY", "DELUXE"]
    assert scs.parse_classes("oceanview") == ["OUTSIDE"]
    assert scs.parse_classes("all") == []
    assert scs.parse_classes("") == []
    with pytest.raises(ValueError):
        scs.parse_classes("penthouse")


def test_matches_any_code_or_name_fragment():
    assert scs.matches_any("FLL", "Fort Lauderdale", ["fll"])
    assert scs.matches_any("FLL", "Fort Lauderdale", ["Lauderdale"])
    assert not scs.matches_any("MIA", "Miami", ["FLL", "Galveston"])
    assert scs.matches_any("MIA", "Miami", [])
    # single letters never substring-match a name
    assert not scs.matches_any("MIA", "Miami", ["i"])


def test_build_filters_only_pushes_codes_to_server():
    f = scs.build_filters(date(2027, 1, 1), date(2027, 3, 1), (7, 7), ["WN", "al"],
                          ["Miami"], ["CARIB"], 1, 0)
    parts = f.split("|")
    assert "startDate:2027-01-01~2027-03-01" in parts
    assert "adults:1" in parts and "children:0" in parts
    assert "nights:7~7" in parts          # bare nights:7 is ignored by the graph
    assert "ship:WN,AL" in parts
    assert not any(p.startswith("departurePort") for p in parts)   # name -> client side
    assert "destination:CARIB" in parts


def test_build_filters_open_ended_nights():
    assert "nights:10~99" in scs.build_filters(date(2027, 1, 1), date(2027, 2, 1),
                                               (10, None), [], [], [], 1, 0)
    assert "nights:1~5" in scs.build_filters(date(2027, 1, 1), date(2027, 2, 1),
                                             (None, 5), [], [], [], 1, 0)


def test_parse_search_results_flattens_sailings():
    payload = {"data": {"cruiseSearch": {"results": {"total": 1, "cruises": [{
        "id": "G1", "sailings": [{
            "id": "AL07W756_2027-02-21", "sailDate": "2027-02-21", "bookingLink": "/b",
            "itinerary": {"code": "AL07W756", "name": "X", "sailingNights": 7,
                          "portSequence": "MIA_CCY_MIA",
                          "ship": {"code": "AL", "name": "Allure of the Seas"},
                          "departurePort": {"code": "MIA", "name": "Miami"},
                          "destination": {"code": "CARIB", "name": "Caribbean"}},
            "stateroomClassPricing": [
                {"price": {"value": 900.5}, "stateroomClass": {"id": "INTERIOR"}},
                {"price": None, "stateroomClass": {"id": "BALCONY"}},
            ]}]}]}}}}
    total, rows = scs.parse_search_results(payload)
    assert total == 1 and len(rows) == 1
    s = rows[0]
    assert (s.package, s.nights, s.port_code, s.dest_code) == ("AL07W756", 7, "MIA", "CARIB")
    assert s.search_pp == {"INTERIOR": 900.5}       # sold-out class dropped


def test_parse_search_results_tolerates_garbage():
    assert scs.parse_search_results({}) == (0, [])
    assert scs.parse_search_results({"data": {"cruiseSearch": None}}) == (0, [])


def test_sailing_matches_checks_every_criterion_per_sailing():
    s = make()
    window = (date(2027, 1, 1), date(2027, 12, 31))
    assert scs.sailing_matches(s, *window, (6, 8), ["Allure"], ["MIA"], ["CARIB"], [], [])
    assert not scs.sailing_matches(s, *window, (10, None), [], [], [], [], [])
    assert not scs.sailing_matches(s, date(2027, 3, 1), date(2027, 4, 1), (None, None),
                                   [], [], [], [], [])
    assert not scs.sailing_matches(s, *window, (None, None), [], ["FLL"], [], [], [])
    assert not scs.sailing_matches(s, *window, (None, None), [], [], [], [], ["AL"])
    assert scs.sailing_matches(s, *window, (None, None), [], [], [], ["ccy"], [])
    assert not scs.sailing_matches(s, *window, (None, None), [], [], [], ["COZ"], [])
    assert not scs.sailing_matches(make(sail_date="bad"), *window, (None, None),
                                   [], [], [], [], [])


def test_best_price_prefers_live_totals_over_search_estimate():
    s = make(search_pp={"INTERIOR": 500.0, "BALCONY": 800.0})
    assert scs.best_price(s, [], 2) == 1000.0                 # 500 pp x 2
    assert scs.best_price(s, ["BALCONY"], 2) == 1600.0
    s.live = {"INTERIOR": 950.0, "BALCONY": 1500.0}
    assert scs.best_price(s, [], 2) == 950.0
    assert scs.best_price(s, ["DELUXE"], 2) is None


@pytest.mark.parametrize("req,loyal,adults,children,expected", [
    ("auto", True, 1, 0, "compare"),
    ("auto", False, 1, 0, "off"),
    ("on", False, 1, 0, "on"),          # user forces it; Royal decides
    ("compare", True, 2, 0, "off"),     # solo-only code
    ("on", True, 1, 1, "off"),
    ("off", True, 1, 0, "off"),
])
def test_dp340_mode(req, loyal, adults, children, expected):
    assert scs.dp340_mode(req, loyal, adults, children) == expected


def test_parse_rooms_cheapest_per_class_and_advisories():
    payload = {"rooms": [{
        "advisories": [{"code": "INVALID_COUPON_CODE"}],
        "options": {"stateroomTypes": [
            {"code": "INTERIOR", "stateroomSubtypes": [
                {"pricing": {"invoice": {"total": 440.76}}},
                {"pricing": {"invoice": {"total": 261.76}}},
                {"pricing": None}]},
            {"code": "DELUXE", "stateroomSubtypes": [{"pricing": {"invoice": {}}}]},
        ]}}]}
    prices, adv, err, _ = scs.parse_rooms(payload)
    assert prices == {"INTERIOR": 261.76}
    assert adv == ["INVALID_COUPON_CODE"]
    assert err is None
    assert scs.parse_rooms({"rooms": []})[2] == "no rooms returned"


def _fake_rooms(responses):
    calls = []

    def fake(s, party, coupon):
        calls.append(coupon)
        return responses[coupon]
    return fake, calls


def test_reprice_compare_records_saving(monkeypatch):
    fake, calls = _fake_rooms({"DP340": ({"INTERIOR": 875.0}, [], None, set()),
                               None: ({"INTERIOR": 1116.0}, [], None, set())})
    monkeypatch.setattr(scs, "price_rooms", fake)
    s = make()
    scs.reprice(s, scs.Party(), "compare")
    assert calls == ["DP340", None]
    assert s.live == {"INTERIOR": 875.0} and s.live_plain == {"INTERIOR": 1116.0}
    assert s.dp340_status == "applied"
    plain, _ = scs.class_cell(s, "INTERIOR", 1, "compare")
    assert plain == "875 (-241)"


def test_reprice_compare_rejected_skips_second_call(monkeypatch):
    fake, calls = _fake_rooms({"DP340": ({"INTERIOR": 1116.0}, ["INVALID_COUPON_CODE"], None, set())})
    monkeypatch.setattr(scs, "price_rooms", fake)
    s = make()
    scs.reprice(s, scs.Party(), "compare")
    assert calls == ["DP340"]
    assert s.dp340_status == "rejected"


def test_reprice_compare_no_saving(monkeypatch):
    fake, _ = _fake_rooms({"DP340": ({"INTERIOR": 1362.0}, [], None, set()),
                           None: ({"INTERIOR": 1362.0}, [], None, set())})
    monkeypatch.setattr(scs, "price_rooms", fake)
    s = make()
    scs.reprice(s, scs.Party(), "compare")
    assert s.dp340_status == "no saving"


def test_reprice_failure_keeps_search_estimate(monkeypatch):
    fake, _ = _fake_rooms({None: ({}, [], "request failed", set())})
    monkeypatch.setattr(scs, "price_rooms", fake)
    s = make(search_pp={"INTERIOR": 700.0})
    scs.reprice(s, scs.Party(), "off")
    assert s.live == {} and s.live_error == "request failed"
    assert scs.class_cell(s, "INTERIOR", 1, "off")[0] == "700*"


def test_reprice_sold_out(monkeypatch):
    fake, _ = _fake_rooms({None: ({}, [], None, set())})
    monkeypatch.setattr(scs, "price_rooms", fake)
    s = make()
    scs.reprice(s, scs.Party(), "off")
    assert s.live_error == "sold out"


ROOMS_MIXED = {"rooms": [{"advisories": [], "options": {"stateroomTypes": [
    {"code": "INTERIOR", "stateroomSubtypes": [
        {"code": "ZI", "name": "Interior", "guarantee": True, "pricing": {"invoice": {"total": 1258.0}}},
        {"code": "W", "name": "Studio Interior", "guarantee": False, "pricing": {"invoice": {"total": 1300.0}}},
        {"code": "U", "name": "Interior with Virtual Balcony", "guarantee": False,
         "pricing": {"invoice": {"total": 1814.0}}}]},
    {"code": "BALCONY", "stateroomSubtypes": [
        {"code": "XB", "name": "Ocean View Balcony", "guarantee": True, "pricing": {"invoice": {"total": 1896.0}}}]},
    {"code": "OUTSIDE", "stateroomSubtypes": [
        {"code": "N", "name": "Ocean View", "pricing": {"invoice": {"total": 1775.0}}}]},
]}}]}


def test_parse_rooms_no_exclusions_takes_cheapest():
    prices, _, _, excluded = scs.parse_rooms(ROOMS_MIXED)
    assert prices == {"INTERIOR": 1258.0, "BALCONY": 1896.0, "OUTSIDE": 1775.0}
    assert excluded == set()


def test_parse_rooms_exclude_gty():
    prices, _, _, excluded = scs.parse_rooms(ROOMS_MIXED, exclude_gty=True)
    assert prices == {"INTERIOR": 1300.0, "OUTSIDE": 1775.0}   # studio W is next cheapest
    assert excluded == {"BALCONY"}                              # only a GTY was left


def test_parse_rooms_exclude_studio():
    prices, _, _, _ = scs.parse_rooms(ROOMS_MIXED, exclude_studio=True)
    assert prices["INTERIOR"] == 1258.0


def test_parse_rooms_exclude_both():
    prices, _, _, excluded = scs.parse_rooms(ROOMS_MIXED, exclude_gty=True, exclude_studio=True)
    assert prices["INTERIOR"] == 1814.0
    assert excluded == {"BALCONY"}


def test_excluded_class_cell(monkeypatch):
    monkeypatch.setattr(scs, "price_rooms",
                        lambda s, p, c: ({"INTERIOR": 900.0}, [], None, {"BALCONY"}))
    s = make()
    scs.reprice(s, scs.Party(exclude_gty=True), "off")
    assert scs.class_cell(s, "BALCONY", 1, "off")[0] == "excluded"
    assert scs.class_cell(s, "DELUXE", 1, "off")[0] == "sold out"


def test_profile_fields():
    payload = {"contactInformation": {"address": {"residencyCountryCode": "USA", "state": "WA"}},
               "loyaltyInformation": {"crownAndAnchorId": "123456789",
                                      "crownAndAnchorSocietyLoyaltyRelationshipPoints": None}}
    assert scs.profile_fields(payload) == ("WA", "123456789", 0)   # JSON null points -> 0
    payload["contactInformation"]["address"]["residencyCountryCode"] = "GBR"
    assert scs.profile_fields(payload)[0] is None                    # residency rates are US/CA only
    assert scs.profile_fields({}) == (None, None, 0)


def _leg(pkg, day, nights, port="SAN", seq=None, ship="SR", pp=None):
    return make(package=pkg, sail_date=day, nights=nights, ship_code=ship,
                ship_name={"SR": "Serenade of the Seas", "OV": "Ovation of the Seas"}[ship],
                port_code=port, ports_seq=seq or f"{port}_ESE_{port}",
                search_pp=pp or {"INTERIOR": 300.0, "BALCONY": 400.0})


ALL = [
    _leg("SR03A", "2027-02-18", 3),
    _leg("SR04B", "2027-02-21", 4),
    _leg("SR03C", "2027-02-25", 3),
    _leg("OV04X", "2027-02-21", 4, ship="OV"),
    _leg("SR07Z", "2027-02-18", 7, port="LAX", seq="LAX_CSL_LAX"),
]
WIN = (date(2027, 2, 1), date(2027, 2, 28))


def test_end_port_and_date():
    assert scs.end_port(_leg("X", "2027-01-01", 3, port="LAX", seq="LAX_CAT_VAN")) == "VAN"
    assert scs.end_port(_leg("X", "2027-01-01", 3, seq="")) == "SAN"
    assert scs.end_date(_leg("X", "2027-02-18", 3)) == "2027-02-21"


def test_build_chains_combined_nights_same_ship():
    chains = scs.build_chains(ALL, *WIN, (7, 7), [], [], [], [], [])
    keys = sorted(c.package for c in chains)
    assert keys == ["SR03A+SR04B", "SR04B+SR03C"]      # OV leg needs a ship change
    c = next(c for c in chains if c.package == "SR03A+SR04B")
    assert c.nights == 7 and [l.nights for l in c.legs] == [3, 4]
    assert c.search_pp == {"INTERIOR": 600.0, "BALCONY": 800.0}


def test_build_chains_ship_change_and_ports():
    chains = scs.build_chains(ALL, *WIN, (7, 7), [], [], ["SAN"], [], [], ship_change=True)
    assert "SR03A+OV04X" in {c.package for c in chains}
    assert scs.build_chains(ALL, *WIN, (7, 7), [], [], ["LAX"], [], []) == []


def test_build_chains_three_legs_and_avoid():
    chains = scs.build_chains(ALL, *WIN, (10, 10), [], [], [], [], [], max_legs=3)
    assert [c.package for c in chains] == ["SR03A+SR04B+SR03C"]
    assert scs.build_chains(ALL, *WIN, (10, 10), [], [], [], [], [], max_legs=2) == []
    assert scs.build_chains(ALL, *WIN, (7, 7), [], ["SR"], [], [], []) == []


def test_build_chains_first_leg_must_start_in_window():
    chains = scs.build_chains(ALL, date(2027, 2, 19), date(2027, 2, 28), (7, 7),
                              [], [], [], [], [])
    assert [c.package for c in chains] == ["SR04B+SR03C"]


def _priced(leg, live, plain=None, status="applied", err=""):
    leg.priced, leg.live, leg.live_plain, leg.dp340_status, leg.live_error = \
        True, live, plain or {}, status, err
    return leg


def test_aggregate_chain_sums_common_classes_and_savings():
    a = _priced(_leg("A", "2027-02-18", 3), {"INTERIOR": 200.0, "BALCONY": 380.0},
                {"INTERIOR": 260.0, "BALCONY": 380.0})
    b = _priced(_leg("B", "2027-02-21", 4), {"INTERIOR": 250.0},
                {"INTERIOR": 300.0}, status="no saving")
    chain = scs.make_chain([a, b])
    scs.aggregate_chain(chain, "compare")
    assert chain.live == {"INTERIOR": 450.0}             # balcony not on every leg
    assert chain.live_plain == {"INTERIOR": 560.0}
    assert chain.dp340_status == "applied"
    assert scs.class_cell(chain, "INTERIOR", 1, "compare")[0] == "450 (-110)"


def test_aggregate_chain_statuses_and_sold_out():
    a = _priced(_leg("A", "2027-02-18", 3), {"INTERIOR": 200.0}, status="rejected")
    b = _priced(_leg("B", "2027-02-21", 4), {"INTERIOR": 250.0}, status="applied")
    chain = scs.make_chain([a, b]); scs.aggregate_chain(chain, "on")
    assert chain.dp340_status == "partial"
    b.live_error = "sold out"
    scs.aggregate_chain(chain, "on")
    assert chain.live_error == "sold out" and chain.live == {}


def test_aggregate_chain_unpriced_leg_keeps_estimate():
    a = _priced(_leg("A", "2027-02-18", 3), {"INTERIOR": 200.0})
    b = _leg("B", "2027-02-21", 4)
    chain = scs.make_chain([a, b]); scs.aggregate_chain(chain, "off")
    assert chain.live == {} and not chain.priced
    assert scs.class_cell(chain, "INTERIOR", 1, "off")[0] == "600*"


def test_reprice_item_prices_shared_legs_once(monkeypatch):
    calls = []

    def fake(s, party, coupon):
        calls.append(s.package)
        return {"INTERIOR": 100.0}, [], None, set()
    monkeypatch.setattr(scs, "price_rooms", fake)
    a, b, c = (_leg("A", "2027-02-18", 3), _leg("B", "2027-02-21", 4),
               _leg("C", "2027-02-25", 3))
    for chain in (scs.make_chain([a, b]), scs.make_chain([b, c])):
        scs.reprice_item(chain, scs.Party(), "off")
        assert chain.live == {"INTERIOR": 200.0}
    assert calls == ["A", "B", "C"]
