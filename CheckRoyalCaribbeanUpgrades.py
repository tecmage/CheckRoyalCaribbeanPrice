"""
Check what it would cost to upgrade each booked cruise to a better stateroom.

For every booking on the account this reads the real pricing ledger from the
booking's amend page (ORIGINAL_CRUISE_FARE, DISCOUNT with its itemization,
GROSS_TOTALS = the all-in amount you pay, PAYMENTS_APPLIED, BALANCE_DUE), then
prices every stateroom category currently for sale on the same sailing - with
your loyalty number and the booking's guest count - and shows two deltas per
candidate:

    dl-paid    candidate's current all-in total minus what you pay today
               (what a straight repricing would owe)
    dl-rate    candidate minus your booked category's CURRENT price
               (the category-difference math an upgrade/casino desk uses)

Casino-rate bookings (Club Royale comps/GOBO) are detected from the ledger's
discount items ("Casino ...", "ClubR ...") and flagged: their dl-paid is not
what the casino desk would charge - prior CASINO UPGRD charges on this account
billed roughly the category difference, so lean on dl-rate there.

    python3.12 CheckRoyalCaribbeanUpgrades.py -c config.yaml
    python3.12 CheckRoyalCaribbeanUpgrades.py -c config.yaml --reservation 1234567
    python3.12 CheckRoyalCaribbeanUpgrades.py -c config.yaml --alert-below 100

--alert-below N (or upgradeAlertBelow: N in config.yaml) sends one Apprise
notification per run listing every upgrade - a higher class, or a pricier
category within your class - whose category-difference cost is at or below N.
"""
from __future__ import annotations

import argparse
import re
import sys

from typing import Any, Dict, List, Optional, Tuple

import yaml

import CheckRoyalCaribbeanPrice as crccl
from CheckRoyalCaribbeanPrice import RED, GREEN, YELLOW, BLUE, RESET, USER_AGENT_WEB

##################################
# Global Constants & Variables
##################################
# Ledger discount/option descriptions that mark a Club Royale casino-rate booking
CASINO_MARKER = re.compile(r"casino|clubr|club royale", re.I)

# Functional logging hooks, bound from the main module once logging is initialized
log = None
log_warn = None
log_err = None

# reservationFriendlyNames from config.yaml, populated in build_account()
friendly_names: Dict[str, str] = {}


##################################
# Config & Authentication
##################################
def build_account(config_path: str):
    """Login + profile, mirroring the casino tracker's reuse pattern."""
    with open(config_path) as f:
        data = crccl.expand_env_vars(yaml.safe_load(f)) or {}
    crccl.setup_hybrid_logging(data.get("logFile"))
    global log, log_warn, log_err, friendly_names
    log, log_warn, log_err = crccl.log, crccl.log_warn, crccl.log_err
    friendly_names = {str(k): str(v)
                      for k, v in (data.get("reservationFriendlyNames") or {}).items()}

    accounts = data.get("accountInfo") or []
    if not accounts:
        print("No accountInfo in config.", file=sys.stderr)
        sys.exit(1)
    a = accounts[0]
    account = crccl.AccountInfo(username=a["username"], password=a["password"],
                                cruise_line=a.get("cruiseLine", "royalcaribbean"))
    account.access = crccl.login(account)
    state, loyalty, points = crccl.get_profile(account)
    account.access.loyalty_number = loyalty
    # a state set on the account in config.yaml overrides the profile's, same
    # precedence the main checker uses for the residency discount
    state = a.get("state") or state
    return account, state, loyalty, points, data


def _occupancy(booking: Dict[str, Any]) -> Tuple[int, int]:
    """(adults, children) for pricing quotes, from guest birthdates vs the sail
    date (same 12-year threshold as the main checker). The funnel prices child
    berths differently, so quoting every guest as an adult skewed both deltas
    on family bookings. A guest with no birthdate counts as an adult - the
    safer default, and the previous behavior for all-adult bookings."""
    guests = booking.get("passengersInStateroom") or []
    sail = booking.get("sailDate")
    adults = children = 0
    for g in guests:
        birth = g.get("birthdate")
        if birth and sail and not crccl.above_age_on_sail_date(birth, sail, 12):
            children += 1
        else:
            adults += 1
    return max(1, adults), children


def dp340_eligible(account, points) -> bool:
    """Diamond Plus 340+ single-supplement tier - same rule as the main checker
    (the 175-point figure was a corrected Royal PDF typo; 340 stands)."""
    return account.is_royal and (points or 0) >= 340


def should_apply_dp340(eligible: bool, booked_with_code: bool, guest_count: int) -> bool:
    """Quote a solo booking with DP340 when the account qualifies, or when the
    booking already carries the code - repricing keeps the terms it was booked on."""
    return (eligible or booked_with_code) and guest_count == 1


def product_tags(row: Dict[str, Any]) -> List[str]:
    """Display tags for products that are listed but are not an ordinary cabin pick."""
    return (["[GTY]"] if row.get("guarantee") else []) + \
           (["[connecting]"] if row.get("connecting") else [])


def build_apprise(data: Dict[str, Any]):
    """Apprise notifier from any apprise URLs in the configuration (or None)."""
    urls = [i["url"] for i in data.get("apprise", []) if isinstance(i, dict) and "url" in i]
    if not urls:
        return None
    try:
        from apprise import Apprise
    except ImportError:
        log_warn("apprise not installed; console output only")
        return None
    apobj = Apprise()
    for url in urls:
        apobj.add(url)
    return apobj


# Class ladder used to decide what counts as an UPGRADE for alerting
TYPE_RANK = {"INTERIOR": 0, "OUTSIDE": 1, "BALCONY": 2, "CONCIERGE": 3, "AQUA": 3, "DELUXE": 4}


# Within a class, price is the upgrade proxy - but these niche products price
# above regular cabins without being better ones (a Studio is a smaller solo
# cabin; obstructed/partial views are lesser variants). They are only screened
# for SAME-class comparisons: as a class jump (interior -> studio balcony for a
# solo guest) they are still genuine upgrades.
LESSER_PRODUCT = re.compile(r"studio|obstruct|partial view", re.I)


def is_upgrade_candidate(booked_rank: Optional[int], booked_now: Optional[float],
                         row_rank: Optional[int], row_total: float,
                         row_name: str = "") -> bool:
    """
    Whether an inventory row counts as an UPGRADE over the booked category:
    a higher class, or - within the same class - a non-niche category pricing
    above the booked category's current rate.

    booked_rank None means the booked class could not be established (nothing
    from the booked subtype is on sale). Never guess in that case: treating
    "unknown" as "lowest" once alerted a balcony 1B booking to "upgrade" to an
    interior 4U, because every class outranked the -1 fallback.
    """
    if booked_rank is None or row_rank is None:
        return False
    if row_rank > booked_rank:
        return True
    return (row_rank == booked_rank and isinstance(booked_now, (int, float))
            and row_total > booked_now
            and not LESSER_PRODUCT.search(row_name or ""))


def fetch_bookings(account) -> List[Dict[str, Any]]:
    brand_code = "R" if account.is_royal else "C"
    url = f"https://aws-prd.api.rccl.com/v1/profileBookings/enriched/{account.access.id}"
    resp = crccl._execute_api_request(account, "GET", url,
                                      params={"brand": brand_code, "includeCheckin": "true"},
                                      headers=crccl.PROFILE_BOOKINGS_HEADERS)
    if resp is None:
        return []
    try:
        data = resp.json()
    except ValueError:
        return []
    # (x or {}) at each hop: the API can return an explicit null payload
    return ((data or {}).get("payload") or {}).get("profileBookings") or []


##################################
# Booking ledger (what you paid)
##################################
def read_ledger(account, booking: Dict[str, Any]) -> Dict[str, Any]:
    """Digest the amend-page prices[] into the fields the upgrade math needs."""
    result = crccl.get_dining_and_prices(account, booking)
    by_code: Dict[str, Dict[str, Any]] = {}
    for p in result.get("prices", []) or []:
        code = p.get("priceTypeCode")
        if code and code not in by_code:
            by_code[code] = p

    def amt(code):
        rec = by_code.get(code)
        return rec.get("amount") if rec else None

    casino_items, promo_items = [], []
    refundabilities = set()
    for code in ("DISCOUNT", "OPTIONS"):
        for item in (by_code.get(code, {}).get("priceItems") or []):
            desc = item.get("description") or ""
            entry = {"code": item.get("code"), "desc": desc,
                     "amount": item.get("amount"), "promo": item.get("promoCd")}
            (casino_items if CASINO_MARKER.search(desc) else promo_items).append(entry)
            if item.get("refundability"):
                refundabilities.add(item["refundability"])

    # Fare deposit type: the DISCOUNT items carry the fare's refundability
    # (DEPOSIT_NOT_REFUNDABLE = the 'NRD' fares, REFUNDABLE = refundable deposit)
    if "DEPOSIT_NOT_REFUNDABLE" in refundabilities:
        deposit_type = "NRD"
    elif "REFUNDABLE" in refundabilities:
        deposit_type = "REFUNDABLE"
    else:
        deposit_type = None

    return {
        "gross": amt("GROSS_TOTALS"),
        "original_fare": amt("ORIGINAL_CRUISE_FARE"),
        "discounted_fare": amt("DISCOUNTED_CRUISE_FARE"),
        "discount": amt("DISCOUNT"),
        "taxes": amt("TAXES_AND_FEES"),
        "payments_applied": amt("PAYMENTS_APPLIED"),
        "balance_due": amt("BALANCE_DUE"),
        "deposit_type": deposit_type,
        "casino_items": casino_items,
        "promo_items": [i for i in promo_items if i.get("amount")],
        "is_casino": bool(casino_items),
    }


##################################
# Current prices for the sailing
##################################
def _rsc_get(account, url: str, params: Dict[str, Any]):
    headers = {"user-agent": USER_AGENT_WEB, "accept": "text/x-component", "RSC": "1"}
    try:
        return account.access.session.get(url, params=params, headers=headers)
    except Exception as e:
        log(f"{RED}Request failed: {e}{RESET}")
        return None


def get_sailing_inventory(account, booking: Dict[str, Any], loyalty: Optional[str],
                          dp340: bool = False,
                          state: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every stateroom subtype currently for sale on the booking's sailing, with the
    subtype-level all-in total (taxes included) priced for this booking's guest count
    and the account's loyalty number. One RSC call (two when a DP340-priced request
    returns nothing and the coupon is dropped, mirroring the main checker)."""
    sd = str(booking.get("sailDate") or "")
    sail = f"{sd[0:4]}-{sd[4:6]}-{sd[6:8]}" if len(sd) == 8 else sd
    adults, children = _occupancy(booking)
    params = {
        "packageCode": booking.get("packageCode"), "sailDate": sail,
        "country": booking.get("bookingOfficeCountryCode") or "USA",
        "selectedCurrencyCode": booking.get("bookingCurrency") or "USD",
        "shipCode": (booking.get("packageCode") or "")[0:2],
        "cabinClassType": "INTERIOR", "roomIndex": "0",
        "r0a": str(adults), "r0c": str(children),
        "r0b": "n", "r0r": "n", "r0s": "n", "r0q": "n", "r0t": "n",
        "r0d": "INTERIOR", "r0D": "y", "rgVisited": "true", "r0C": "y",
    }
    if loyalty:
        params["r0l"] = str(loyalty)
    if dp340:
        params["r0i"] = "DP340"   # single-supplement code, same param as the main checker
    if state:
        # The funnel's own residency parameter. This sweep never sent it while
        # the per-category request and the main checker's checkout POST did, so
        # every OTHER family's price lacked the residency discount - verified
        # live: adding it dropped those rows ~7% and closed a gap between a
        # family's sweep price and its per-category price.
        params["r0k"] = state

    def fetch() -> List[Dict[str, Any]]:
        r = _rsc_get(account, f"https://www.{account.url_brand}.com/room-selection/type-and-subtype",
                     params)
        if not r or r.status_code != 200:
            return []
        rooms = crccl._extract_json_array(r.text, "rooms")
        if not rooms:
            return []
        out = []
        try:
            stateroom_types = rooms[0]["options"]["stateroomTypes"]
        except (KeyError, IndexError, TypeError):
            return []
        for t in stateroom_types:
            for s in t.get("stateroomSubtypes", []) or []:
                total = ((s.get("pricing") or {}).get("invoice") or {}).get("total")
                out.append({
                    "type": t.get("code"), "subtype": s.get("code"),
                    "category": s.get("categoryCode"), "name": s.get("name") or "",
                    "guarantee": bool(s.get("guarantee")),
                    "connecting": "connect" in (s.get("name") or "").lower(),
                    "total": float(total) if isinstance(total, (int, float)) else None,
                    "refundability": (s.get("pricing") or {}).get("refundability"),
                })
        return out

    out = fetch()
    if dp340 and not out:
        # Same fallback the main checker uses: a coupon-priced request that comes
        # back empty may mean the coupon failed, not that the sailing is sold out
        log(f"{YELLOW}DP340-priced request returned nothing; retrying without the code{RESET}")
        params.pop("r0i", None)
        out = fetch()
    if state and not out:
        # same defensive shape: never let an added qualifier blank the table
        log(f"{YELLOW}Residency-priced request returned nothing; retrying without it{RESET}")
        params.pop("r0k", None)
        out = fetch()
    return out


def get_category_prices(account, booking: Dict[str, Any], subtype: str, stype: str,
                        loyalty: Optional[str], dp340: bool = False,
                        state: Optional[str] = None) -> Dict[str, float]:
    """Per-CATEGORY all-in totals inside one subtype (e.g. 2D vs 4D), via the
    room-selection JSON API with the loyalty qualifier."""
    sd = str(booking.get("sailDate") or "")
    sail = f"{sd[0:4]}-{sd[4:6]}-{sd[6:8]}" if len(sd) == 8 else sd
    guests = booking.get("passengersInStateroom") or []
    adults, children = _occupancy(booking)
    room: Dict[str, Any] = {
        "adultCount": adults, "childCount": children,
        "stateroomTypeCode": stype, "stateroomSubtypeCode": subtype,
        "accessible": False, "selectionFallbackStrategy": "RECOMMENDATION",
        "editMode": True, "reset": False, "taxesAndFeesBundled": True,
    }
    qualifiers: Dict[str, Any] = {}
    if loyalty:
        qualifiers["loyaltyNumber"] = str(loyalty)
    if state:
        qualifiers["stateCode"] = state        # as the main checker's checkout POST sends
    if qualifiers:
        room["qualifiers"] = qualifiers
    if dp340:
        room["couponCode"] = "DP340"   # same field the main checker sets on this API
    flt = {"countryCode": booking.get("bookingOfficeCountryCode") or "USA",
           "packageId": booking.get("packageCode"), "sailDate": sail,
           "currencyCode": booking.get("bookingCurrency") or "USD",
           "language": "en", "options": True, "roomNumbers": True,
           "rooms": [room], "platform": "web"}
    headers = {"user-agent": USER_AGENT_WEB, "accept": "*/*",
               "content-type": "application/json",
               "brand": "R" if account.is_royal else "C", "country": "USA"}
    def _dp340_fallback() -> Dict[str, float]:
        # A coupon-priced request can fail as a 4xx or an empty body when the
        # coupon is rejected - retry once without the code (same fallback
        # get_sailing_inventory has) instead of silently losing dl-rate
        if not dp340:
            return {}
        if log:   # bound in build_account(); unit tests may call without it
            log(f"{YELLOW}DP340-priced category request failed; retrying without the code{RESET}")
        return get_category_prices(account, booking, subtype, stype, loyalty,
                                   dp340=False, state=state)

    try:
        # Sept 2026: Royal switched this endpoint to POST-with-JSON-body; the old
        # GET-with-filter-param form now gets a blanket Akamai 403
        r = account.access.session.post(
            f"https://www.{account.url_brand}.com/room-selection/api/v1/rooms",
            json=flt, headers=headers)
    except Exception:
        return _dp340_fallback()
    if not r or r.status_code != 200:
        return _dp340_fallback()
    try:
        data = r.json()
    except Exception:
        return _dp340_fallback()
    out: Dict[str, float] = {}
    for rm in data.get("rooms", []) or []:
        for cat in (rm.get("roomNumbers", {}) or {}).get("categories", []) or []:
            code = cat.get("categoryCode") or cat.get("code")
            total = ((cat.get("pricing") or {}).get("invoice") or {}).get("total")
            if code and isinstance(total, (int, float)):
                out[code] = float(total)
    if not out:
        return _dp340_fallback()
    return out


##################################
# Reporting
##################################
def reservation_header(bid: Any) -> str:
    """'Reservation #id (friendly name)' - same header format as the main price checker."""
    display = f"Reservation #{bid}"
    if str(bid) in friendly_names:
        display += f" ({friendly_names[str(bid)]})"
    return display


def money(v: Optional[float]) -> str:
    return f"${v:,.2f}" if isinstance(v, (int, float)) else "-"


def delta(v: Optional[float], width: int = 12) -> str:
    """Signed money, right-padded to a fixed VISIBLE width, green when <= 0 (a saving).
    Colour codes are applied after padding so columns stay aligned."""
    if not isinstance(v, (int, float)):
        return "-".rjust(width)
    if abs(v) < 0.005:
        return f"{GREEN}{'$0.00'.rjust(width)}{RESET}"
    text = f"{'+' if v > 0 else '-'}${abs(v):,.2f}".rjust(width)
    return f"{GREEN}{text}{RESET}" if v <= 0 else text


def report_booking(account, booking: Dict[str, Any], loyalty: Optional[str],
                   limit: int,
                   alert_below: Optional[float] = None,
                   dp340_ok: bool = False,
                   state: Optional[str] = None) -> List[str]:
    bid = booking.get("bookingId")
    guests = booking.get("passengersInStateroom") or []
    booked_cat = next((g.get("stateroomCategoryCode") for g in guests
                       if g.get("stateroomCategoryCode")), None)
    booked_sub = booking.get("stateroomSubtype")
    sd = str(booking.get("sailDate") or "")
    sail_disp = f"{sd[0:4]}-{sd[4:6]}-{sd[6:8]}" if len(sd) == 8 else sd

    log(f"\n{BLUE}{'=' * 72}{RESET}")
    log(f"{BLUE}{reservation_header(bid)}{RESET}  {booking.get('shipCode')} {sail_disp}  "
        f"room {booking.get('stateroomNumber')}  cat {booked_cat}  {len(guests)} guest(s)")

    ledger = read_ledger(account, booking)
    # A reprice keeps your prepaid add-ons, so candidates (quoted as fare + taxes)
    # must be compared against the booking's fare + taxes - NOT GROSS_TOTALS, which
    # bundles prepaid gratuities/insurance/packages and understates every dl-paid
    # by the prepaid amount (and could fire false upgrade alerts on the fallback).
    fare_and_taxes = None
    if isinstance(ledger["discounted_fare"], (int, float)) and isinstance(ledger["taxes"], (int, float)):
        fare_and_taxes = round(ledger["discounted_fare"] + ledger["taxes"], 2)
    paid = fare_and_taxes if fare_and_taxes is not None else ledger["gross"]
    log(f"  You pay (gross): {money(ledger['gross'])}   original fare {money(ledger['original_fare'])} "
        f"- discounts {money(abs(ledger['discount'] or 0))} + taxes/fees {money(ledger['taxes'])}")
    if (fare_and_taxes is not None and isinstance(ledger["gross"], (int, float))
            and abs(ledger["gross"] - fare_and_taxes) >= 0.01):
        log(f"  Reprice basis (fare + taxes): {money(fare_and_taxes)}   "
            f"({money(ledger['gross'] - fare_and_taxes)} of prepaid add-ons excluded from dl-paid)")
    if ledger["is_casino"]:
        # The promo item's refundability field describes the promo, not the deposit -
        # Club Royale's own terms govern casino-rate deposits and changes
        log(f"  Fare: {YELLOW}casino rate{RESET} (Club Royale terms govern deposit/changes)")
    elif ledger["deposit_type"] == "NRD":
        log(f"  Fare: {YELLOW}non-refundable deposit (NRD){RESET}")
    elif ledger["deposit_type"] == "REFUNDABLE":
        log(f"  Fare: refundable deposit")
    if ledger["balance_due"]:
        log(f"  {YELLOW}Payments applied {money(ledger['payments_applied'])}; "
            f"balance due {money(ledger['balance_due'])}{RESET}")
    if ledger["is_casino"]:
        items = "; ".join(f"{i['desc']} {money(i['amount'])}" +
                          (f" ({i['promo']})" if i.get("promo") else "")
                          for i in ledger["casino_items"])
        log(f"  {YELLOW}CASINO RATE booking:{RESET} {items}")

    # DP340 single-supplement: note when the booking already carries the code, and
    # apply it to the quotes under the same gate as the main checker (solo, Royal)
    booked_with_dp340 = any(i.get("promo") == "DP340"
                            for i in ledger["promo_items"] + ledger["casino_items"])
    if booked_with_dp340:
        log("  DP340 single-supplement discount is applied on this booking")
    apply_dp340 = should_apply_dp340(dp340_ok, booked_with_dp340, len(guests))

    inventory = get_sailing_inventory(account, booking, loyalty, dp340=apply_dp340,
                                      state=state)
    if not inventory:
        log(f"  {YELLOW}No categories currently for sale on this sailing "
            f"(sold out or too close to departure) - cannot price upgrades.{RESET}")
        return []

    # Per-category prices for the booked subtype (booked category may not be its lead-in)
    booked_now: Optional[float] = None
    booked_type: Optional[str] = None
    if booked_sub:
        booked_type = next((r["type"] for r in inventory if r["subtype"] == booked_sub), None)
        if booked_type is None:
            # Royal renames funnel subtype codes (OV interiors U -> V, NV balconies
            # D -> DW): a booking-era code that no longer exists resolves via the
            # subtype whose lead-in category shares its letters, same fallback the
            # main checker's availability gate uses
            wanted = re.sub(r"[^A-Za-z]", "", booked_sub).upper()
            renamed = next((r for r in inventory
                            if not r["guarantee"] and not r["connecting"] and wanted
                            and re.sub(r"[^A-Za-z]", "", r["category"] or "").upper() == wanted), None)
            if renamed:
                log(f"  Subtype code {booked_sub} no longer offered under that name; "
                    f"using current code {renamed['subtype']}")
                booked_sub = renamed["subtype"]
                booked_type = renamed["type"]
        if booked_type:
            cat_prices = get_category_prices(account, booking, booked_sub, booked_type, loyalty,
                                             dp340=apply_dp340, state=state)
            booked_now = cat_prices.get(booked_cat)

    if booked_now is not None:
        log(f"  Booked category {booked_cat} at today's rate: {money(booked_now)}  "
            f"(vs paid: {delta(booked_now - paid, 0).strip() if isinstance(paid, (int, float)) else '-'})")
    else:
        log(f"  Booked category {booked_cat} is not currently for sale "
            f"(dl-rate column unavailable).")

    # Guarantee and connecting rows ARE listed (tagged): a guarantee is often the
    # cheapest way up a class, and a connecting cabin is a real bookable cabin.
    rows = [r for r in inventory if r["total"] is not None]
    # The table rows are each subtype's lead-in category; if the booked category is a
    # different tier of its subtype (e.g. booked 2D when 4D is the lead-in), add it as
    # its own row so it appears starred in the list.
    if booked_now is not None and not any(r["category"] == booked_cat for r in rows):
        base = next((r for r in inventory if r["subtype"] == booked_sub), None)
        rows.append({"type": base["type"] if base else "?", "subtype": booked_sub,
                     "category": booked_cat, "name": (base["name"] if base else "") + " (booked)",
                     "guarantee": False, "connecting": False, "total": booked_now})
    rows.sort(key=lambda r: r["total"])
    if not rows:
        log(f"  {YELLOW}No priced categories returned for this sailing.{RESET}")
        return []

    loyalty_note = "loyalty applied" if loyalty else "loyalty UNAVAILABLE - rack rates"
    if state:
        loyalty_note += f", {state} residency applied"
    if apply_dp340:
        loyalty_note += " + DP340"
    log(f"\n  Current prices for {max(1, len(guests))} guest(s), {loyalty_note} "
        f"(all-in, taxes included):")
    header = f"    {'':1} {'cat':5} {'type':8} {'now':>12} {'dl-paid':>12} {'dl-rate':>12}  description"
    log(header)
    log("    " + "-" * (len(header) - 4))
    shown = 0
    # The booked class comes from the booking's own subtype (resolved against
    # inventory above), so it stays known even when the exact category is sold
    # out; the rows scan is only a fallback. None = genuinely unknown.
    if booked_type is None:
        booked_type = next((x["type"] for x in rows if x["category"] == booked_cat), None)
    booked_rank = TYPE_RANK.get(booked_type) if booked_type else None
    if booked_rank is None and alert_below is not None:
        log(f"  {YELLOW}Booked class unknown - upgrade alerts skipped for this booking.{RESET}")
    hits: List[str] = []
    for r in rows:
        d_paid = (r["total"] - paid) if isinstance(paid, (int, float)) else None
        d_rate = (r["total"] - booked_now) if isinstance(booked_now, (int, float)) else None

        product = product_tags(r)
        if not limit or shown < limit:
            mark = "*" if (r["category"] == booked_cat or
                           (booked_now is None and r["subtype"] == booked_sub)) else " "
            log(f"    {mark} {str(r['category'] or r['subtype']):5} {str(r['type']):8} "
                f"{money(r['total']):>12} {delta(d_paid)} {delta(d_rate)}  {r['name']}"
                + "".join(f"  {t}" for t in product))
            shown += 1

        # Alerting scans EVERY row regardless of the display --limit: a HIGHER-class
        # category whose category-difference cost (dl-rate, falling back to dl-paid
        # when the booked category isn't priced) is at or below the threshold
        if alert_below is not None and r["category"] != booked_cat:
            basis = d_rate if d_rate is not None else d_paid
            # An upgrade is a higher CLASS, or a pricier category within the same class
            # (e.g. Balcony 2D -> Spacious Balcony 4B). Within the booked class
            # "pricier" is no proxy for "better" on a guarantee (no cabin choice) or
            # a connecting cabin (same cabin with a door): those alert only as a move
            # UP a class, which withholding the same-class anchor enforces
            is_upgrade = is_upgrade_candidate(booked_rank, None if product else booked_now,
                                              TYPE_RANK.get(r["type"]), r["total"],
                                              r.get("name") or "")
            if basis is not None and basis <= alert_below and is_upgrade:
                sign = "+" if basis > 0 else "-" if basis < 0 else ""
                via = "" if d_rate is not None else " (vs fare+taxes paid)"
                hits.append(f"{booking.get('shipCode')} {sail_disp} #{bid}: "
                            f"{booked_cat} -> {r['category']} {r['name']}"
                            + "".join(f" {t}" for t in product) +
                            f" for {sign}${abs(basis):,.2f}{via} "
                            f"(now ${r['total']:,.2f})")
    if limit and len(rows) > limit:
        log(f"    ... and {len(rows) - limit} more (use --limit 0 to show all)")

    shown_rows = rows[:limit] if limit else rows
    tag_notes = []
    if any(r.get("guarantee") for r in shown_rows):
        tag_notes.append("[GTY] = guarantee fare: the cruise line assigns the cabin and "
                         "its location - you can't choose it")
    if any(r.get("connecting") for r in shown_rows):
        tag_notes.append("[connecting] = has a door to the adjoining cabin")
    if tag_notes:
        log("  " + "; ".join(tag_notes) + ".")

    if ledger["is_casino"]:
        log(f"  {YELLOW}Note: casino-rate booking - a straight repricing (dl-paid) would forfeit "
            f"the comp. Prior CASINO UPGRD charges on this account billed ~the category "
            f"difference, so dl-rate is the better estimate; confirm with the casino desk. "
            f"Club Royale terms: changes or cancellations can forfeit the offer; cancelling "
            f"within 7 days of sailing or no-showing carries a $200/stateroom charge and can "
            f"suspend future offers.{RESET}")

    # Deposit-policy notes (Royal's published NRD rules): category changes - up OR down -
    # on the SAME ship and sail date carry no change fee and keep the deposit; the $100pp
    # fee is only for ship/sail-date changes; cancelling forfeits the deposit; and NRD
    # reprices must stay on a non-refundable fare.
    quotes_nrd = any(r.get("refundability") == "DEPOSIT_NOT_REFUNDABLE" for r in rows)
    if ledger["deposit_type"] == "NRD" and not ledger["is_casino"]:
        log(f"  {YELLOW}NRD fare notes:{RESET} category changes on this same ship/sail date "
            f"(including downgrades) have no change fee and keep your deposit. Reprices must "
            f"stay on a non-refundable fare{' (the prices above are NRD rates)' if quotes_nrd else ''}. "
            f"Changing ship or sail date costs $100/person; cancelling forfeits the deposit.")
    elif (ledger["deposit_type"] == "REFUNDABLE" and quotes_nrd
          and not ledger["is_casino"]):
        log(f"  Note: the prices above are non-refundable-deposit rates - matching one may "
            f"require switching this refundable booking to NRD (allowed before final "
            f"payment; the switch is one-way).")
    return hits


##################################
# Main execution path
##################################
def main() -> None:
    parser = argparse.ArgumentParser(description="Check Royal Caribbean room upgrade costs")
    parser.add_argument("-c", "--config", type=str, default="config.yaml",
                        help="Path to configuration YAML file (default: config.yaml)")
    parser.add_argument("--reservation", type=str,
                        help="Only these reservation/booking ids (comma-separated)")
    parser.add_argument("--limit", type=int, default=0,
                        help="Max categories listed per booking (0 = all)")
    parser.add_argument("--alert-below", type=float, default=None,
                        help="Send an Apprise alert when a higher-class category's "
                             "dl-rate is at or below this amount (also settable as "
                             "upgradeAlertBelow in config.yaml)")
    args = parser.parse_args()

    account, state, loyalty, points, data = build_account(args.config)
    dp340_ok = dp340_eligible(account, points)
    if dp340_ok:
        log(f"Diamond Plus 340+: solo bookings will be priced with the DP340 code")
    alert_below = args.alert_below
    if alert_below is None and data.get("upgradeAlertBelow") is not None:
        try:
            alert_below = float(data["upgradeAlertBelow"])
        except (TypeError, ValueError):
            log_warn(f"Ignoring invalid upgradeAlertBelow in config: "
                     f"{data['upgradeAlertBelow']!r} (not a number)")
            alert_below = None
    apobj = build_apprise(data) if alert_below is not None else None
    bookings = fetch_bookings(account)
    if args.reservation:
        wanted = {r.strip() for r in str(args.reservation).split(",") if r.strip()}
        bookings = [b for b in bookings if str(b.get("bookingId")) in wanted]
        missing = wanted - {str(b.get("bookingId")) for b in bookings}
        if missing:
            log(f"{YELLOW}Not found on this account: {', '.join(sorted(missing))}{RESET}")
        if not bookings:
            return
    log(f"\n{len(bookings)} booking(s) to check.")

    all_hits: List[str] = []
    for booking in bookings:
        if not booking.get("sailDate") or not booking.get("amendToken"):
            log(f"\n{YELLOW}Skipping booking {booking.get('bookingId')} "
                f"(no sail date or amend token).{RESET}")
            continue
        all_hits += report_booking(account, booking, loyalty, args.limit,
                                   alert_below=alert_below, dp340_ok=dp340_ok,
                                   state=state)

    if alert_below is not None:
        if all_hits:
            body = (f"{len(all_hits)} upgrade(s) at or below ${alert_below:,.2f} "
                    f"(category-difference basis unless noted):\n"
                    + "\n".join(f"- {h}" for h in all_hits))
            log(f"\n{GREEN}{body}{RESET}")
            if apobj is not None:
                apobj.notify(body=body, title="Cruise Upgrade Opportunity", body_format=crccl.NotifyFormat.TEXT)
        else:
            log(f"\n No upgrades at or below ${alert_below:,.2f}.")

    log(f"\n{GREEN}Done.{RESET} dl-paid = category total minus your fare + taxes today "
        f"(prepaid add-ons excluded - a reprice keeps them); "
        f"dl-rate = minus your booked category at today's rate.")


if __name__ == "__main__":
    main()
