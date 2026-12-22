"""
SearchRoyalCaribbeanCruises.py - find Royal Caribbean sailings that match your
criteria (dates, length, ship, departure port, destination, cabin class, budget)
and price them for your travel party - optionally with the DP340 Diamond Plus
single-supplement code.

Two sources, both public:
  1. Search  - the cruiseSearch graph behind royalcaribbean.com/cruises. Server
     side it filters on date window, nights, ship, departure port and
     destination; every criterion is re-checked here per SAILING, because one
     search "cruise" groups sailings of different lengths/itineraries.
     Its price is the cheapest per-person fare incl. taxes for the requested
     occupancy (adults:1 = the solo price).
  2. Reprice - the room-selection rooms API (the same POST the price checker
     uses) for the cheapest N matches: the all-in invoice total per stateroom
     class with your loyalty number, residency state and qualifiers applied,
     and the DP340 coupon when asked for. Royal answers a rejected coupon with
     an INVALID_COUPON_CODE advisory, which is reported instead of hidden.

DP340 is a Diamond Plus (340+ points) code for solo (1 adult) bookings and
Royal rejects it without a Crown & Anchor number, so with a config the script
logs in to read the account's loyalty number. Royal decides who qualifies; a
rejection comes back as an INVALID_COUPON_CODE advisory and is shown per row. --public skips the login (search prices only plus
anonymous repricing, no DP340).

The cruiseSearch graph indexes Royal Caribbean only (see issue #77), so this
script is Royal-only.

Examples:
  python SearchRoyalCaribbeanCruises.py -c config.yaml --start 2027-01-01 --end 2027-04-30 --nights 6-9 --ports FLL,MIA --classes balcony
  python SearchRoyalCaribbeanCruises.py -c config.yaml --nights 7 --dp340 compare --max-price 3000
  python SearchRoyalCaribbeanCruises.py --public --ships "Utopia,Icon" --adults 2
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

import CheckRoyalCaribbeanPrice as crccl
from CheckRoyalCaribbeanPrice import RED, GREEN, YELLOW, BLUE, RESET, USER_AGENT_WEB

##################################
# Constants
##################################
SEARCH_URL = "https://www.royalcaribbean.com/cruises/graph"
ROOMS_URL = "https://www.royalcaribbean.com/room-selection/api/v1/rooms"
BOOKING_HOST = "https://www.royalcaribbean.com"
PAGE_SIZE = 200          # the graph honours up to 200 cruises per page
MAX_PAGES = 25
DP340_CODE = "DP340"

# Stateroom class ids shared by the search graph and the rooms API, in rank order
CLASS_ORDER = ["INTERIOR", "OUTSIDE", "BALCONY", "DELUXE"]
CLASS_LABEL = {"INTERIOR": "Interior", "OUTSIDE": "Ocean View",
               "BALCONY": "Balcony", "DELUXE": "Suite"}
CLASS_ALIASES = {
    "interior": "INTERIOR", "inside": "INTERIOR", "i": "INTERIOR",
    "outside": "OUTSIDE", "oceanview": "OUTSIDE", "ocean view": "OUTSIDE",
    "ov": "OUTSIDE", "o": "OUTSIDE",
    "balcony": "BALCONY", "b": "BALCONY",
    "suite": "DELUXE", "suites": "DELUXE", "deluxe": "DELUXE", "s": "DELUXE",
}

SEARCH_QUERY = """
query cruiseSearch($filters: String, $skip: Int, $count: Int) {
  cruiseSearch(filters: $filters, pagination: {count: $count, skip: $skip}) {
    results {
      total
      cruises {
        id
        sailings {
          id
          sailDate
          bookingLink
          taxesAndFees { value }
          itinerary {
            code
            name
            sailingNights
            portSequence
            ship { code name }
            departurePort { code name }
            destination { code name }
          }
          stateroomClassPricing {
            price { value }
            stateroomClass { id name }
          }
        }
      }
    }
  }
}
"""

log = print   # rebound to crccl.log once logging is set up


##################################
# Criteria parsing (pure helpers - unit tested)
##################################
def parse_nights(spec: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    """'7' -> (7, 7); '6-9' / '6~9' -> (6, 9); '10+' -> (10, None); '-5' -> (None, 5)."""
    if not spec or not str(spec).strip():
        return None, None
    s = str(spec).strip().replace("~", "-").replace(" ", "")
    if s.endswith("+"):
        return int(s[:-1]), None
    if "-" in s:
        lo, hi = s.split("-", 1)
        lo_v = int(lo) if lo else None
        hi_v = int(hi) if hi else None
        if lo_v is not None and hi_v is not None and lo_v > hi_v:
            lo_v, hi_v = hi_v, lo_v
        return lo_v, hi_v
    n = int(s)
    return n, n


def parse_classes(spec: Optional[str]) -> List[str]:
    """Comma list of class names/aliases -> class ids in rank order ([] = all)."""
    if not spec or not str(spec).strip() or str(spec).strip().lower() == "all":
        return []
    out = set()
    for tok in str(spec).split(","):
        t = tok.strip().lower()
        if not t:
            continue
        if t.upper() in CLASS_ORDER:
            out.add(t.upper())
        elif t in CLASS_ALIASES:
            out.add(CLASS_ALIASES[t])
        else:
            raise ValueError(f"unknown cabin class '{tok.strip()}' "
                             f"(use interior, oceanview, balcony, suite)")
    return [c for c in CLASS_ORDER if c in out]


def split_list(spec: Optional[str]) -> List[str]:
    return [t.strip() for t in str(spec or "").split(",") if t.strip()]


def matches_any(code: Optional[str], name: Optional[str], wanted: Sequence[str]) -> bool:
    """A criterion token matches an exact code (case-insensitive) or any part of
    the name - so 'FLL', 'Lauderdale', 'WN' and 'Wonder' all work."""
    if not wanted:
        return True
    code_u = (code or "").upper()
    name_l = (name or "").lower()
    for w in wanted:
        if w.upper() == code_u or (w.lower() in name_l and len(w) > 1):
            return True
    return False


def server_codes(tokens: Sequence[str], pattern: str) -> Optional[str]:
    """Only push a filter to the server when every token is a bare code; name
    fragments are matched client-side (the graph wants codes)."""
    if tokens and all(re.fullmatch(pattern, t) for t in tokens):
        return ",".join(t.upper() for t in tokens)
    return None


def build_filters(start: date, end: date, nights: Tuple[Optional[int], Optional[int]],
                  ships: Sequence[str], ports: Sequence[str], dests: Sequence[str],
                  adults: int, children: int) -> str:
    parts = [f"startDate:{start.isoformat()}~{end.isoformat()}",
             f"adults:{adults}", f"children:{children}"]
    lo, hi = nights
    if lo is not None or hi is not None:
        # a bare 'nights:7' is ignored by the graph; the range form filters
        parts.append(f"nights:{lo or 1}~{hi or 99}")
    for key, toks, pat in (("ship", ships, r"[A-Za-z]{2}"),
                           ("departurePort", ports, r"[A-Za-z]{3}"),
                           ("destination", dests, r"[A-Z.]{4,6}")):
        codes = server_codes(toks, pat)
        if codes:
            parts.append(f"{key}:{codes}")
    return "|".join(parts)


@dataclass
class Sailing:
    package: str
    sail_date: str                  # YYYY-MM-DD
    nights: int
    name: str
    ship_code: str
    ship_name: str
    port_code: str
    port_name: str
    dest_code: str
    dest_name: str
    ports_seq: str
    link: str
    search_pp: Dict[str, float] = field(default_factory=dict)   # class -> per person
    live: Dict[str, float] = field(default_factory=dict)        # class -> party total
    live_plain: Dict[str, float] = field(default_factory=dict)  # compare: without DP340
    dp340_status: str = ""          # '', 'applied', 'rejected', 'n/a'
    live_error: str = ""
    live_excluded: set = field(default_factory=set)  # classes with only excluded cabins left
    priced: bool = False            # live-priced already (legs are shared between chains)
    legs: List["Sailing"] = field(default_factory=list)   # back-to-back chain: its sailings


def parse_search_results(payload: Dict[str, Any]) -> Tuple[int, List[Sailing]]:
    results = (((payload or {}).get("data") or {}).get("cruiseSearch") or {}).get("results") or {}
    out: List[Sailing] = []
    for cruise in results.get("cruises") or []:
        for s in cruise.get("sailings") or []:
            it = s.get("itinerary") or {}
            sid = s.get("id") or ""
            package = it.get("code") or sid.split("_")[0]
            prices = {}
            for p in s.get("stateroomClassPricing") or []:
                cid = (p.get("stateroomClass") or {}).get("id")
                val = (p.get("price") or {}).get("value")
                if cid and isinstance(val, (int, float)) and val > 0:
                    prices[cid] = float(val)
            out.append(Sailing(
                package=package, sail_date=s.get("sailDate") or "",
                nights=int(it.get("sailingNights") or 0), name=it.get("name") or "",
                ship_code=(it.get("ship") or {}).get("code") or package[:2],
                ship_name=(it.get("ship") or {}).get("name") or "",
                port_code=(it.get("departurePort") or {}).get("code") or "",
                port_name=(it.get("departurePort") or {}).get("name") or "",
                dest_code=(it.get("destination") or {}).get("code") or "",
                dest_name=(it.get("destination") or {}).get("name") or "",
                ports_seq=it.get("portSequence") or "",
                link=s.get("bookingLink") or "", search_pp=prices))
    return int(results.get("total") or 0), out


def sailing_matches(s: Sailing, start: date, end: date,
                    nights: Tuple[Optional[int], Optional[int]],
                    ships: Sequence[str], ports: Sequence[str], dests: Sequence[str],
                    visits: Sequence[str], avoid_ships: Sequence[str]) -> bool:
    try:
        d = date.fromisoformat(s.sail_date)
    except ValueError:
        return False
    if not (start <= d <= end):
        return False
    lo, hi = nights
    if lo is not None and s.nights < lo:
        return False
    if hi is not None and s.nights > hi:
        return False
    if not matches_any(s.ship_code, s.ship_name, ships):
        return False
    if avoid_ships and matches_any(s.ship_code, s.ship_name, avoid_ships):
        return False
    if not matches_any(s.port_code, s.port_name, ports):
        return False
    if not matches_any(s.dest_code, s.dest_name, dests):
        return False
    if visits:
        calls = {c.upper() for c in s.ports_seq.split("_") if c}
        if not any(v.upper() in calls for v in visits):
            return False
    return True


def end_port(s: Sailing) -> str:
    """Where a sailing finishes: last call of its port sequence (one-ways such as
    LAX -> Vancouver end elsewhere), else its departure port."""
    seq = [p for p in (s.ports_seq or "").split("_") if p]
    return (seq[-1] if seq else s.port_code).upper()


def end_date(s: Sailing) -> str:
    return (date.fromisoformat(s.sail_date) + timedelta(days=s.nights)).isoformat()


def make_chain(legs: List[Sailing]) -> Sailing:
    """A back-to-back chain as one Sailing-shaped row, so sorting, budgets and
    the table work unchanged; aggregate_chain() fills in its prices."""
    first = legs[0]
    ships = []
    for leg in legs:
        if leg.ship_name not in ships:
            ships.append(leg.ship_name)
    chain = Sailing(
        package="+".join(l.package for l in legs), sail_date=first.sail_date,
        nights=sum(l.nights for l in legs), name=" + ".join(l.name for l in legs),
        ship_code=first.ship_code, ship_name=" / ".join(ships),
        port_code=first.port_code, port_name=first.port_name,
        dest_code=first.dest_code, dest_name=first.dest_name,
        ports_seq="_".join(l.ports_seq for l in legs), link=first.link, legs=list(legs))
    aggregate_chain(chain, "off")
    return chain


def build_chains(sailings: Sequence[Sailing], start: date, end: date,
                 nights: Tuple[Optional[int], Optional[int]], ships: Sequence[str],
                 avoid_ships: Sequence[str], ports: Sequence[str], dests: Sequence[str],
                 visits: Sequence[str], max_legs: int = 2,
                 ship_change: bool = False) -> List[Sailing]:
    """Back-to-back chains of 2..max_legs sailings where each leg departs the
    port the previous one ended at, on the day it arrives (same ship unless
    ship_change). Leg lengths are free - only the COMBINED nights must meet the
    nights criterion. The first leg starts in the date window from a wanted
    departure port; ship filters apply to every leg; destination / port-of-call
    criteria are met if any leg meets them."""
    by_start: Dict[Tuple[str, str], List[Sailing]] = {}
    for s in sailings:
        if s.nights > 0 and s.search_pp:
            by_start.setdefault((s.port_code.upper(), s.sail_date), []).append(s)

    def leg_ok(s: Sailing) -> bool:
        return matches_any(s.ship_code, s.ship_name, ships) and \
            not (avoid_ships and matches_any(s.ship_code, s.ship_name, avoid_ships))

    lo, hi = nights
    chains: List[Sailing] = []

    def extend(path: List[Sailing]) -> None:
        total = sum(l.nights for l in path)
        if len(path) >= 2 and (lo is None or total >= lo) and (hi is None or total <= hi):
            if (not dests or any(matches_any(l.dest_code, l.dest_name, dests) for l in path)) and \
               (not visits or any(v.upper() in {c.upper() for c in l.ports_seq.split("_") if c}
                                  for l in path for v in visits)):
                chains.append(make_chain(path))
        if len(path) >= max_legs or (hi is not None and total >= hi):
            return
        last = path[-1]
        for nxt in by_start.get((end_port(last), end_date(last)), []):
            if nxt in path or not leg_ok(nxt):
                continue
            if not ship_change and nxt.ship_code != last.ship_code:
                continue
            extend(path + [nxt])

    for first in sailings:
        try:
            d = date.fromisoformat(first.sail_date)
        except ValueError:
            continue
        if not (start <= d <= end) or first.nights <= 0 or not first.search_pp:
            continue
        if not leg_ok(first) or not matches_any(first.port_code, first.port_name, ports):
            continue
        extend([first])
    return chains


def _sum_classes(maps: Sequence[Dict[str, float]]) -> Dict[str, float]:
    """Per class, the sum across legs - only for classes every leg offers."""
    if not maps:
        return {}
    common = set(maps[0]).intersection(*maps[1:])
    return {c: sum(m[c] for m in maps) for c in common}


def aggregate_chain(chain: Sailing, mode: str) -> None:
    """Roll leg prices up into the chain row. Cheapest cabin per class on EACH
    leg - staying put in one cabin can cost more (see FindBackToBackCabins)."""
    legs = chain.legs
    chain.search_pp = _sum_classes([l.search_pp for l in legs])
    chain.live, chain.live_plain, chain.live_error, chain.live_excluded = {}, {}, "", set()
    chain.priced = all(l.priced for l in legs)
    if not chain.priced:
        return
    if any(l.live_error == "sold out" for l in legs):
        chain.live_error = "sold out"
    elif any(l.live_error for l in legs):
        chain.live_error = "a leg's live price failed"
    else:
        chain.live = _sum_classes([l.live for l in legs])
        if not chain.live:
            chain.live_error = "sold out"
        chain.live_excluded = set().union(*(l.live_excluded for l in legs)) - set(chain.live)
        if mode == "compare":
            chain.live_plain = _sum_classes([l.live_plain or l.live for l in legs])
    statuses = [l.dp340_status for l in legs if l.dp340_status]
    if not statuses:
        chain.dp340_status = ""
    elif all(st == "rejected" for st in statuses):
        chain.dp340_status = "rejected"
    elif any(st == "rejected" for st in statuses):
        chain.dp340_status = "partial"
    elif all(st == "no saving" for st in statuses):
        chain.dp340_status = "no saving"
    else:
        chain.dp340_status = "applied"


def reprice_item(item: Sailing, party: "Party", mode: str) -> None:
    """Live-price a sailing, or every not-yet-priced leg of a chain."""
    if item.legs:
        for leg in item.legs:
            if not leg.priced:
                reprice(leg, party, mode)
        aggregate_chain(item, mode)
    elif not item.priced:
        reprice(item, party, mode)


def party_size(adults: int, children: int) -> int:
    return max(1, adults + children)


def best_price(s: Sailing, classes: Sequence[str], party: int) -> Optional[float]:
    """Cheapest party total across the wanted classes: the live total when the
    sailing was repriced, else the search per-person price x party size."""
    wanted = classes or CLASS_ORDER
    if s.live:
        vals = [s.live[c] for c in wanted if c in s.live]
    else:
        vals = [s.search_pp[c] * party for c in wanted if c in s.search_pp]
    return min(vals) if vals else None


def dp340_mode(requested: str, has_loyalty: bool, adults: int, children: int) -> str:
    """Resolve --dp340 to 'off', 'on' or 'compare'. DP340 is a solo-only code:
    any party other than exactly one adult always resolves to 'off'. 'auto'
    compares whenever there is a Crown & Anchor number to send - Royal is the
    authority on who qualifies (it accepted the code for a 337-point account
    in Dec 2026) and answers a non-qualifier with INVALID_COUPON_CODE, which is
    reported per sailing."""
    if adults != 1 or children != 0:
        return "off"
    if requested == "auto":
        return "compare" if has_loyalty else "off"
    return requested


##################################
# Network
##################################
def search(filters: str) -> Tuple[int, List[Sailing]]:
    headers = {"User-Agent": USER_AGENT_WEB, "Accept": "application/json",
               "Content-Type": "application/json", "appkey": crccl.APPKEY_WEB}
    total, sailings, skip = 0, [], 0
    for _ in range(MAX_PAGES):
        body = {"operationName": "cruiseSearch", "query": SEARCH_QUERY,
                "variables": {"filters": filters, "skip": skip, "count": PAGE_SIZE}}
        resp = crccl._execute_api_request(account_info=None, method="POST", url=SEARCH_URL,
                                          data=json.dumps(body), headers=headers,
                                          on_failure="retry")
        if resp is None:
            log(f"{RED}Cruise search request failed{RESET}")
            break
        try:
            payload = resp.json()
        except ValueError:
            log(f"{RED}Cruise search returned an unreadable response{RESET}")
            break
        if payload.get("errors"):
            log(f"{RED}Cruise search error: {payload['errors'][0].get('message')}{RESET}")
            break
        total, page = parse_search_results(payload)
        sailings += page
        cruises = ((payload.get("data") or {}).get("cruiseSearch") or {}) \
            .get("results", {}).get("cruises") or []
        skip += PAGE_SIZE
        if len(cruises) < PAGE_SIZE or skip >= total:
            break
    return total, sailings


@dataclass
class Party:
    adults: int = 1
    children: int = 0
    currency: str = "USD"
    country: str = "USA"
    loyalty: Optional[str] = None
    state: Optional[str] = None
    senior: bool = False
    military: bool = False
    police: bool = False
    fire: bool = False
    exclude_gty: bool = False      # skip guarantee subtypes (the line assigns the cabin)
    exclude_studio: bool = False   # skip Studio (solo) subtypes


RoomsResult = Tuple[Dict[str, float], List[str], Optional[str], set]


def price_rooms(s: Sailing, party: Party, coupon: Optional[str]) -> RoomsResult:
    """({class: cheapest party total}, advisory codes, error, classes whose only
    priced cabins were excluded) from the rooms API."""
    room: Dict[str, Any] = {
        "adultCount": party.adults, "childCount": party.children,
        "accessible": False, "selectionFallbackStrategy": "RECOMMENDATION",
        "editMode": True, "reset": False, "taxesAndFeesBundled": True,
        "qualifiers": {"fireFighter": party.fire, "military": party.military,
                       "police": party.police, "senior": party.senior},
    }
    if party.loyalty:
        room["qualifiers"]["loyaltyNumber"] = str(party.loyalty)
    if party.state:
        room["qualifiers"]["stateCode"] = party.state
    if coupon:
        room["couponCode"] = coupon
    body = {"countryCode": party.country, "packageId": s.package, "sailDate": s.sail_date,
            "currencyCode": party.currency, "language": "en", "options": True,
            "roomNumbers": False, "rooms": [room], "platform": "web"}
    headers = {"user-agent": USER_AGENT_WEB, "accept": "*/*",
               "content-type": "application/json", "brand": "R", "country": party.country}
    resp = crccl._execute_api_request(account_info=None, method="POST", url=ROOMS_URL,
                                      data=json.dumps(body), headers=headers,
                                      on_failure="skip")
    if resp is None:
        return {}, [], "request failed", set()
    try:
        payload = resp.json()
    except ValueError:
        return {}, [], "unreadable response", set()
    return parse_rooms(payload, party.exclude_gty, party.exclude_studio)


STUDIO = re.compile(r"studio", re.I)


def is_excluded(sub: Dict[str, Any], exclude_gty: bool, exclude_studio: bool) -> bool:
    """GTY = the subtype's guarantee flag (ZI/YO/XB/WS, but Royal also flags
    ordinary codes like 4U or 2E as guarantees); Studio = 'Studio' in the name
    (e.g. 'Studio Interior', code W)."""
    if exclude_gty and sub.get("guarantee"):
        return True
    if exclude_studio and STUDIO.search(str(sub.get("name") or "")):
        return True
    return False


def parse_rooms(payload: Dict[str, Any], exclude_gty: bool = False,
                exclude_studio: bool = False) -> RoomsResult:
    rooms = (payload or {}).get("rooms") or []
    if not rooms:
        return {}, [], "no rooms returned", set()
    rm = rooms[0] or {}
    advisories = [a.get("code") for a in (rm.get("advisories") or []) if a.get("code")]
    prices: Dict[str, float] = {}
    excluded_only: set = set()
    for st in ((rm.get("options") or {}).get("stateroomTypes") or []):
        code = st.get("code")
        for sub in st.get("stateroomSubtypes") or []:
            total = (((sub.get("pricing") or {}).get("invoice")) or {}).get("total")
            if not (code and isinstance(total, (int, float)) and total > 0):
                continue
            if is_excluded(sub, exclude_gty, exclude_studio):
                excluded_only.add(code)
                continue
            if code not in prices or total < prices[code]:
                prices[code] = float(total)
    return prices, advisories, None, excluded_only - set(prices)


def reprice(s: Sailing, party: Party, mode: str) -> None:
    coupon = DP340_CODE if mode in ("on", "compare") else None
    s.priced = True
    prices, adv, err, excluded = price_rooms(s, party, coupon)
    if err:
        s.live_error = err
        return
    s.live = prices
    s.live_excluded = excluded
    if not prices:
        s.live_error = "sold out"
    if coupon:
        s.dp340_status = "rejected" if "INVALID_COUPON_CODE" in adv else "applied"
        if mode == "compare":
            if s.dp340_status == "rejected":
                s.live_plain = dict(prices)   # the code was ignored - same quote
            else:
                plain, _, perr, _ = price_rooms(s, party, None)
                if not perr:
                    s.live_plain = plain
                    if not any(plain.get(c, v) - v >= 1 for c, v in prices.items()):
                        s.dp340_status = "no saving"


##################################
# Account
##################################
def profile_fields(payload: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], int]:
    """(residency state, Crown & Anchor number, relationship points) from the
    guestAccounts profile payload - same fields crccl.get_profile() reads."""
    payload = payload or {}
    address = (payload.get("contactInformation") or {}).get("address") or {}
    state = address.get("state") if address.get("residencyCountryCode") in ("USA", "CAN") else None
    loyalty = payload.get("loyaltyInformation") or {}
    points = loyalty.get("crownAndAnchorSocietyLoyaltyRelationshipPoints") or 0
    return state, loyalty.get("crownAndAnchorId"), int(points)


def fetch_profile(account) -> Tuple[Optional[str], Optional[str], int]:
    """One profile GET. Deliberately not crccl.get_profile(): that also pulls
    lifetime nights/trips from the loyalty-history service, which this script
    never uses and which retries for ~12 s whenever Royal's sailing-history
    backend is down (circuit-breaker 503s, seen Dec 2026)."""
    url = (f"https://aws-prd.api.rccl.com/en/{account.api_brand}/web/v3/"
           f"guestAccounts/{account.access.id}")
    resp = crccl._execute_api_request(account, "GET", url, on_failure="skip")
    if resp is None:
        log(f"{YELLOW}Could not read your profile; pricing without loyalty number/state{RESET}")
        return None, None, 0
    try:
        return profile_fields(resp.json().get("payload") or {})
    except ValueError:
        return None, None, 0


def load_account(config_path: str, which: Optional[str]):
    """Login + profile for the chosen accountInfo entry; returns
    (account, state, loyalty, points, config data)."""
    with open(config_path) as f:
        data = crccl.expand_env_vars(yaml.safe_load(f)) or {}
    accounts = data.get("accountInfo") or []
    if not accounts:
        log(f"{RED}No accountInfo in {config_path}{RESET}")
        sys.exit(1)
    chosen = accounts[0]
    if which:
        if which.isdigit() and 1 <= int(which) <= len(accounts):
            chosen = accounts[int(which) - 1]
        else:
            hits = [a for a in accounts if which.lower() in str(a.get("username", "")).lower()]
            if not hits:
                log(f"{RED}No account in {config_path} matches '{which}'{RESET}")
                sys.exit(1)
            chosen = hits[0]
    account = crccl.AccountInfo(username=chosen["username"], password=chosen["password"],
                                cruise_line=chosen.get("cruiseLine", "royalcaribbean"))
    if not account.is_royal:
        log(f"{YELLOW}Account {account.username} is a Celebrity account: cruise search is "
            f"Royal-only and DP340 is a Royal code; using public pricing.{RESET}")
        return None, chosen.get("state"), None, 0, data
    log(f"Logging in as {account.username}")
    account.access = crccl.login(account)
    state, loyalty, points = fetch_profile(account)
    state = chosen.get("state") or state
    loyalty = chosen.get("loyaltyNumber") or loyalty
    return account, state, loyalty, points, data


##################################
# Output
##################################
def money(v: Optional[float]) -> str:
    return f"{v:,.0f}" if isinstance(v, (int, float)) else "-"


def class_cell(s: Sailing, cls: str, party: int, mode: str) -> Tuple[str, str]:
    """(plain text, colored text) for one class column."""
    if s.live:
        v = s.live.get(cls)
        if v is None and cls in s.live_excluded:
            return "excluded", f"{YELLOW}excluded{RESET}"
        if v is None:
            return "sold out", f"{YELLOW}sold out{RESET}"
        txt = money(v)
        if mode == "compare" and s.live_plain:
            base = s.live_plain.get(cls)
            if base is not None and base - v >= 1:
                save = f" (-{money(base - v)})"
                return txt + save, f"{GREEN}{txt}{save}{RESET}"
        return txt, txt
    v = s.search_pp.get(cls)   # not live-priced (or the request failed): search estimate
    if v is None:
        return "-", "-"
    txt = money(v * party) + "*"
    return txt, txt


def render(rows: List[Sailing], classes: Sequence[str], party: int, mode: str,
           show_links: bool) -> None:
    cols = list(classes or CLASS_ORDER)
    headers = ["#", "Sail date", "N", "Ship", "From", "Itinerary"] + \
              [CLASS_LABEL[c] for c in cols] + ["Best/night"]
    if mode in ("on", "compare"):
        headers.append("DP340")
    table: List[Tuple[List[str], List[str]]] = []
    for i, s in enumerate(rows, 1):
        best = best_price(s, classes, party)
        per_night = money(best / s.nights) if best and s.nights else "-"
        if s.legs:
            n_txt = f"{s.nights} ({'+'.join(str(l.nights) for l in s.legs)})"
            itin = " + ".join(l.name.replace(" Cruise", "") for l in s.legs)[:44]
        else:
            n_txt, itin = str(s.nights), s.name[:34]
        plain = [str(i), s.sail_date, n_txt,
                 s.ship_name.replace(" of the Seas", ""), s.port_code, itin]
        color = list(plain)
        for c in cols:
            p, k = class_cell(s, c, party, mode)
            plain.append(p)
            color.append(k)
        plain.append(per_night)
        color.append(per_night)
        if mode in ("on", "compare"):
            status = s.dp340_status or ("not priced" if not s.live else "")
            plain.append(status)
            color.append(f"{GREEN}{status}{RESET}" if status == "applied"
                         else f"{RED}{status}{RESET}" if status == "rejected"
                         else f"{YELLOW}{status}{RESET}" if status == "partial" else status)
        table.append((plain, color))

    widths = [len(h) for h in headers]
    for plain, _ in table:
        widths = [max(w, len(c)) for w, c in zip(widths, plain)]
    right = {0, 2} | set(range(6, 6 + len(cols) + 1))
    def fmt(cells_plain, cells_color):
        out = []
        for j, (p, k) in enumerate(zip(cells_plain, cells_color)):
            pad = " " * (widths[j] - len(p))
            out.append(pad + k if j in right else k + pad)
        return "  ".join(out)
    log(f"{BLUE}{fmt(headers, headers)}{RESET}")
    log("  ".join("-" * w for w in widths))
    for plain, color in table:
        log(fmt(plain, color))
    if any(s.legs for s in rows):
        log("")
        for i, s in enumerate(rows, 1):
            for j, leg in enumerate(s.legs):
                head = f"  {i:>3}." if j == 0 else "      "
                log(f"{head} leg {j + 1}: {leg.sail_date} {leg.ship_name} {leg.nights}n "
                    f"{leg.port_code}->{end_port(leg)} {leg.name}"
                    + (f"  {BOOKING_HOST}{leg.link}" if show_links and leg.link else ""))
    elif show_links:
        log("")
        for i, s in enumerate(rows, 1):
            if s.link:
                log(f"  {i:>3}. {BOOKING_HOST}{s.link}")


##################################
# Main
##################################
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Search Royal Caribbean sailings by criteria and price them "
                    "(optionally with the DP340 single-supplement code)")
    p.add_argument("-c", "--config", default="config.yaml",
                   help="config.yaml with accountInfo (for loyalty number, state and DP340)")
    p.add_argument("--account", help="Which accountInfo entry: 1-based index or part of the username")
    p.add_argument("--public", action="store_true",
                   help="Skip login: public prices only, no loyalty/state discounts or DP340")
    p.add_argument("--start", help="Earliest sail date YYYY-MM-DD (default: tomorrow)")
    p.add_argument("--end", help="Latest sail date YYYY-MM-DD (default: start + 18 months)")
    p.add_argument("--nights", help="7, 6-9, 10+ or -5")
    p.add_argument("--ships", help="Ship codes or names, comma-separated (WN, Utopia, ...)")
    p.add_argument("--avoid-ships", help="Ship codes or names to leave out")
    p.add_argument("--ports", help="Departure port codes or names (FLL, MIA, Galveston, ...)")
    p.add_argument("--destinations", help="Destination codes or names (CARIB, BAHAM, Alaska, ...)")
    p.add_argument("--visits", help="Must call at one of these port codes (e.g. CCY,COZ)")
    p.add_argument("--classes", help="interior, oceanview, balcony, suite (comma-separated; default all)")
    p.add_argument("--exclude-gty", action="store_true",
                   help="Leave out guarantee (GTY) cabins - the line assigns the room")
    p.add_argument("--exclude-studio", action="store_true",
                   help="Leave out Studio (solo) cabins")
    p.add_argument("--adults", type=int, default=1)
    p.add_argument("--children", type=int, default=0)
    p.add_argument("--max-price", type=float, help="Party total ceiling for the cheapest wanted class")
    p.add_argument("--max-per-night", type=float, help="Party total per night ceiling")
    p.add_argument("--sort", choices=("price", "pernight", "date"), default="price")
    p.add_argument("--limit", type=int, default=30, help="Rows shown (default 30)")
    p.add_argument("--reprice", type=int, default=30,
                   help="Live-price this many of the cheapest matches via the booking API "
                        "(0 = search prices only; default 30)")
    p.add_argument("--dp340", choices=("auto", "on", "off", "compare"), default="auto",
                   help="auto/compare: price with and without DP340 (solo + logged in); "
                        "on: price with the code only (half the requests); off: never")
    p.add_argument("--senior", action="store_true", help="Price with the senior (55+) qualifier")
    p.add_argument("--military", action="store_true")
    p.add_argument("--police", action="store_true")
    p.add_argument("--fire", action="store_true")
    p.add_argument("--currency", default="USD")
    p.add_argument("--links", action="store_true", help="List booking links under the table")
    p.add_argument("--b2b", action="store_true",
                   help="Also find back-to-back chains: consecutive sailings (same port, same "
                        "day) whose COMBINED nights meet --nights even when each leg does not")
    p.add_argument("--b2b-legs", type=int, default=2, help="Most sailings in a chain (2-4, default 2)")
    p.add_argument("--b2b-ship-change", action="store_true",
                   help="Allow changing ships between legs (same port, same day)")
    return p


def resolve_dates(start_s: Optional[str], end_s: Optional[str]) -> Tuple[date, date]:
    start = date.fromisoformat(start_s) if start_s else date.today() + timedelta(days=1)
    end = date.fromisoformat(end_s) if end_s else start + timedelta(days=548)
    if end < start:
        start, end = end, start
    return start, end


def main(argv: Optional[List[str]] = None) -> int:
    global log
    args = build_parser().parse_args(argv)
    try:
        start, end = resolve_dates(args.start, args.end)
        nights = parse_nights(args.nights)
        classes = parse_classes(args.classes)
    except ValueError as e:
        print(f"Invalid criteria: {e}", file=sys.stderr)
        return 2
    if args.adults < 1 or args.children < 0:
        print("Need at least one adult", file=sys.stderr)
        return 2

    party = Party(adults=args.adults, children=args.children, currency=args.currency.upper(),
                  senior=args.senior, military=args.military, police=args.police, fire=args.fire,
                  exclude_gty=args.exclude_gty, exclude_studio=args.exclude_studio)
    has_loyalty = False
    if args.public:
        crccl.setup_hybrid_logging(None)
        log = crccl.log
    else:
        try:
            with open(args.config) as f:
                cfg = crccl.expand_env_vars(yaml.safe_load(f)) or {}
        except OSError as e:
            print(f"Cannot read config {args.config}: {e}  (use --public to search without one)",
                  file=sys.stderr)
            return 2
        crccl.setup_hybrid_logging(cfg.get("logFile"))
        crccl.set_bookings_user_agent(cfg.get("bookingsUserAgent"))
        log = crccl.log
        account, state, loyalty, points, _ = load_account(args.config, args.account)
        party.state, party.loyalty = state, loyalty
        has_loyalty = account is not None and bool(loyalty)
        if loyalty:
            log(f"Pricing with loyalty number {loyalty}"
                + (f", residency {state}" if state else "")
                + (f" - {points} relationship points" if points else ""))

    mode = dp340_mode(args.dp340, has_loyalty, party.adults, party.children)
    if args.dp340 in ("on", "compare") and mode == "off":
        log(f"{YELLOW}DP340 is a solo code - ignored for {party.adults} adult(s) "
            f"+ {party.children} child(ren){RESET}")
    elif args.dp340 == "auto" and not has_loyalty and party.adults == 1 and not args.public:
        log("DP340 not tried: no Crown & Anchor number on this account")
    if mode != "off":
        if not party.loyalty:
            log(f"{YELLOW}No loyalty number - Royal rejects DP340 without one{RESET}")
        log(f"DP340 mode: {mode}")

    ships, avoid = split_list(args.ships), split_list(args.avoid_ships)
    ports, dests = split_list(args.ports), split_list(args.destinations)
    visits = split_list(args.visits)
    b2b_legs = max(2, min(4, args.b2b_legs))
    if args.b2b:
        # chain legs can be any length and leave from wherever the previous leg
        # ended, so only ship codes stay server-side; every other criterion is
        # applied client-side (singles) or per chain
        filters = build_filters(start, end + timedelta(days=45), (None, None), ships, [], [],
                                party.adults, party.children)
    else:
        filters = build_filters(start, end, nights, ships, ports, dests,
                                party.adults, party.children)
    log(f"{BLUE}Searching {start:%b %d %Y} - {end:%b %d %Y}"
        + (f", {args.nights} nights" if args.nights else "")
        + (f", ships {args.ships}" if ships else "")
        + (f", from {args.ports}" if ports else "")
        + (f", to {args.destinations}" if dests else "")
        + f", {party.adults} adult(s)" + (f" + {party.children} child(ren)" if party.children else "")
        + (f", plus back-to-backs of up to {b2b_legs} legs" if args.b2b else "")
        + f"{RESET}")

    total, found = search(filters)
    psize = party_size(party.adults, party.children)
    # de-dupe (the same sailing can appear under more than one search group)
    seen, all_sailings = set(), []
    for s in found:
        key = (s.package, s.sail_date)
        if key not in seen:
            seen.add(key)
            all_sailings.append(s)
    matched = [s for s in all_sailings
               if sailing_matches(s, start, end, nights, ships, ports, dests, visits, avoid)
               and best_price(s, classes, psize) is not None]
    log(f"{len(found)} sailing(s) returned, {len(matched)} match all criteria with a price")

    if matched:
        run_table(matched, "sailing", args, party, classes, psize, mode)
    if args.b2b:
        chains = build_chains(all_sailings, start, end, nights, ships, avoid, ports, dests,
                              visits, max_legs=b2b_legs, ship_change=args.b2b_ship_change)
        chains = [c for c in chains if best_price(c, classes, psize) is not None]
        log("")
        log(f"{BLUE}Back-to-back chains:{RESET} {len(chains)} combination(s) of consecutive "
            f"sailings" + (f" totalling {args.nights} nights" if args.nights else "")
            + ("" if args.b2b_ship_change else " on the same ship"))
        if chains:
            run_table(chains, "chain", args, party, classes, psize, mode)
    return 0


def run_table(items: List[Sailing], kind: str, args, party: Party, classes: Sequence[str],
              psize: int, mode: str) -> bool:
    """Sort, budget-filter, live-price and print one table (sailings or chains).
    Returns True when a table was printed."""
    def sort_key(s: Sailing):
        best = best_price(s, classes, psize) or float("inf")
        if args.sort == "date":
            return (s.sail_date, best)
        if args.sort == "pernight":
            return (best / max(1, s.nights), s.sail_date)
        return (best, s.sail_date)

    def within_budget(s: Sailing, slack: float = 1.0) -> bool:
        best = best_price(s, classes, psize)
        if best is None:
            return False
        if args.max_price is not None and best > args.max_price * slack:
            return False
        if args.max_per_night is not None and s.nights and best / s.nights > args.max_per_night * slack:
            return False
        return True

    items = sorted(items, key=sort_key)
    # Live prices can undercut the search estimate (DP340 has run 20-30% off a
    # solo fare; loyalty/residency rates a little), so keep a margin before
    # live-pricing - then the real budget applies to the live price
    slack = 1.0 if (args.max_price is None and args.max_per_night is None) else \
        (1.5 if mode != "off" else 1.15)
    before_budget = len(items)
    items = [s for s in items if within_budget(s, slack)]
    if before_budget and not items:
        log(f"{YELLOW}All {before_budget} matching {kind}(s) are well over your budget "
            f"even at search prices.{RESET}")
        return False

    n_live = min(max(0, args.reprice), len(items))
    if n_live:
        log(f"Live-pricing the {n_live} cheapest {kind}(s)"
            + (" (each leg)" if kind == "chain" else "")
            + (" with and without DP340" if mode == "compare" else
               " with DP340" if mode == "on" else "") + " ...")
        for s in items[:n_live]:
            reprice_item(s, party, mode)
            if s.live_error and s.live_error != "sold out":
                log(f"{YELLOW}  {s.package} {s.sail_date}: live price unavailable "
                    f"({s.live_error}); showing search price{RESET}")
        # sold-out-for-this-party rows drop out; failed requests keep their estimate
        # sold out outright, or nothing left in the classes you want
        sold_out = [s for s in items if s.live_error == "sold out"
                    or best_price(s, classes, psize) is None]
        items = [s for s in items if s not in sold_out]
        over = [s for s in items if not within_budget(s)]
        items = [s for s in items if within_budget(s)]
        items.sort(key=sort_key)
        if sold_out:
            what = " in the cabins you allow" if (party.exclude_gty or party.exclude_studio) else ""
            log(f"{len(sold_out)} live-priced {kind}(s) dropped: sold out for your party{what}"
                + (" on at least one leg" if kind == "chain" else ""))
        if over:
            budget = " / ".join(b for b in (
                f"${args.max_price:,.0f} total" if args.max_price is not None else "",
                f"${args.max_per_night:,.0f}/night" if args.max_per_night is not None else "") if b)
            cheapest = min(over, key=lambda x: best_price(x, classes, psize) or float("inf"))
            cb = best_price(cheapest, classes, psize)
            log(f"{len(over)} live-priced {kind}(s) dropped: over your budget ({budget}) "
                f"once live-priced - closest: {cheapest.ship_name} {cheapest.sail_date} "
                f"at ${cb:,.0f} (${cb / max(1, cheapest.nights):,.0f}/night)")

    if not items:
        log(f"{YELLOW}No {kind}s left to show - see the drop reasons above.{RESET}")
        return False
    rows = items[:max(1, args.limit)]
    log("")
    render(rows, classes, psize, mode, args.links)
    log("")
    note = "Prices are the cheapest cabin per class, party total incl. taxes & fees."
    if kind == "chain":
        note = ("Chain prices add each leg's cheapest cabin per class - staying in ONE cabin "
                "can cost more (Back-to-Back Cabins finds those).")
    if any(not s.live for s in rows):
        note += " * = search price estimate (not live-priced)."
        if party.exclude_gty or party.exclude_studio:
            note += " Estimates can't apply the GTY/Studio exclusion - raise Live-price to cover them."
    log(note)
    excl = [w for w, on in (("GTY", party.exclude_gty), ("Studio", party.exclude_studio)) if on]
    if excl:
        log(f"Live prices exclude {' and '.join(excl)} cabins; 'excluded' = only those were left in that class.")
    if mode == "compare":
        log("(-N) = DP340 saving versus the same request without the code"
            + ("; partial = Royal rejected it on some legs." if kind == "chain" else "."))
    rejected = sum(1 for s in rows if s.dp340_status == "rejected")
    if rejected:
        log(f"{YELLOW}Royal rejected DP340 on {rejected} {kind}(s) shown (INVALID_COUPON_CODE): "
            f"the account may not qualify, or the sailing is excluded.{RESET}")
    if len(items) > len(rows):
        log(f"{len(items) - len(rows)} more {kind}(s) not shown (raise --limit).")
    return True


if __name__ == "__main__":
    sys.exit(main())
