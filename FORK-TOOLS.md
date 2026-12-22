# Fork-Only Tools

Extra standalone scripts that live on this fork (`tecmage/CheckRoyalCaribbeanPrice`,
branch `fork-tools`) alongside the main price checker. The branch tracks jdeath's
`main`, which is merged in regularly. Each script reuses the main script's login /
logging / API plumbing where it needs an account, and all of them need `curl_cffi`
(same as the main script) to get past the cruise line's edge servers – nothing beyond
the upstream `requirements.txt`. Account-based scripts read the same `config.yaml`
as the price checker (`-c`).

- [FindBackToBackCabins.py](#findbacktobackcabinspy) – find cabins you can keep across
  consecutive sailings (no account needed)
- [CheckRoyalCaribbeanUpgrades.py](#checkroyalcaribbeanupgradespy) – what upgrading each
  booked cruise would cost, casino-rate aware (uses your account)
- [CheckRoyalCaribbeanCasinoOffers.py](#checkroyalcaribbeancasinoofferspy) – track Club
  Royale casino offers and their reserve-by deadlines (uses your account)
- [CheckRoyalCaribbeanCruiseHistory.py](#checkroyalcaribbeancruisehistorypy) – past
  cruise history, roommate matching across accounts, C&A tier progress (uses your account)
- [SearchRoyalCaribbeanCruises.py](#searchroyalcaribbeancruisespy) – search sailings by
  your criteria and price them, optionally with the DP340 solo code (uses your account
  for loyalty pricing, or `--public`)
- [CheckRoyalCaribbeanGui.py](#checkroyalcaribbeanguipy) – desktop GUI that wraps all of the scripts:
  config tabs per account, live colored output, HTML reports
- [Changes to the upstream scripts](#changes-to-the-upstream-scripts) – what this branch
  alters in the price checker and the browse script

---

## FindBackToBackCabins.py

Finds available **back-to-back (and back-to-back-to-back...) cabins**: runs of
consecutive sailings on a ship where the same physical cabin stays open across every
leg, so you never have to move. Also works as a plain open-cabin lister for a single
sailing. Everything comes from the public booking funnel – no login required.

```
python FindBackToBackCabins.py                                    # fully interactive
python FindBackToBackCabins.py --ship ovation --category 4d --side port
python FindBackToBackCabins.py --ship EG --type veranda --saildate 2027-01-02
python FindBackToBackCabins.py --ship voyager --type interior,balcony --after 1/1/2027 --before 3/31/2027
```

What it reports:

- **Same-cabin spans** (longest first): cabins open across N consecutive sailings, with
  the summed all-in price for the whole chain
- **Switch-cabin option** when moving cabins would let you stay back-to-back longer
- **Single-sailing mode** (give one date): every open cabin grouped by deck, with the
  category price

Filters and tags:

| Option | Meaning |
| --- | --- |
| `--ship` | code (`OV`) or any part of the name (`ovation`, `celebrity edge`); brand auto-detected |
| `--type` | comma-separated classes: `interior`/`oceanview`/`balcony`/`suite` (or API codes); `all` = every type |
| `--category` | specific category code (`4D`); `all` skips the filter. Royal's category list only advertises each family's cheapest tier, but sister tiers (`2U` alongside `4U`) often exist at a higher price - any code works here even if the menu didn't list it |
| `--side` | `port` / `starboard` / `any`. Sides are derived from measured deck-plan geometry: Royal ships split sides by room number (per-ship split points built in; Voyager/Freedom classes are numbered mirror-image and handled), Celebrity by odd/even (odd = port). `--flip-sides` inverts if a ship reads reversed |
| `--decks` | e.g. `8,9,10`; `all` skips the filter |
| `--saildate` | one date = list that sailing's open cabins instead of hunting chains |
| `--after` / `--before` | date window for the chain hunt (any common date format) |
| `--hide-avoid`, `--hump-only` | Quantum-class extras: a deck-guide quality tag (`[recommended]`/`[caution]`/`[avoid]`) and the hump cabins (bigger balconies at the elevator banks, `[hump]`). Balcony/suite classes only - the guide is balcony geometry, so interiors and ocean-view cabins are never tagged (and `--hump-only` is ignored for them) |
| `--connecting-permitted` | connecting staterooms are excluded by default; this re-includes them (tagged `[connecting]`) |
| `--adults` / `--children`, `--min-legs`, `--limit` | occupancy, minimum chain length, output cap |
| `--brand`, `--sub` | force `R`/`C` when not giving `--ship` (auto-detected otherwise); raw subtype code for power users (usually use `--category`) |
| `--debug-pricing` | dump the raw pricing fields the API returns (to stderr), for troubleshooting a price |
| `--price-chains` | price each consecutive chain leg-by-leg instead of hunting same-cabin runs: cheapest category per class on every leg with per-night breakdowns and per-class chain totals. Cabin moves are allowed, so guarantee (`[GTY]`) rates are included. Type/category/side/deck filters do not apply |

All values are case-insensitive. Prices are the tax-inclusive party total at the public
rate (current promos included, no loyalty/qualifier discounts). Guarantee categories
(line picks your room) are excluded from same-cabin hunts – you can't hold a specific
cabin with one – but `--price-chains` includes their rates (tagged `[GTY]`), since
cabin moves are allowed in that mode.

---

## CheckRoyalCaribbeanUpgrades.py

For every booking on your account, shows **what it would cost to move to a better
stateroom** on the same sailing. Reads the booking's real pricing ledger from the
amend page, then prices every category currently for sale – with your loyalty number,
your residency discount and the booking's guest count – and shows two deltas per candidate:

- **dl-paid** – candidate's current all-in total minus your fare + taxes today
  (what a straight repricing would owe; prepaid gratuities/insurance/packages are
  excluded from the comparison since a reprice keeps them)
- **dl-rate** – candidate minus your booked category's *current* price
  (the category-difference math an upgrade/casino desk uses)

```
python CheckRoyalCaribbeanUpgrades.py -c config.yaml
python CheckRoyalCaribbeanUpgrades.py -c config.yaml --reservation 1234567
python CheckRoyalCaribbeanUpgrades.py -c config.yaml --alert-below 100
```

Casino-rate awareness: bookings made on Club Royale rates (comps / GOBO) are detected
from the ledger's discount itemization and flagged. On those, a straight web reprice
(dl-paid) would forfeit the comp – the casino desk generally bills ~the category
difference, so **dl-rate is the number to use there** (confirm with the desk).

Fare-deposit awareness: the fare's deposit type is read from the ledger and shown
per booking. NRD bookings get Royal's published rules inline: category changes (up
or down) on the same ship/sail date carry no change fee and keep the deposit;
reprices must stay on a non-refundable fare (the quoted prices are NRD rates);
ship/sail-date changes cost $100/person; cancelling forfeits the deposit.
Refundable bookings are warned that the quoted prices are NRD rates - matching one
may mean a one-way switch to NRD. Casino-rate bookings are labeled separately:
Club Royale's own terms govern their deposits and changes (changes/cancellations
can forfeit the offer; canceling within 7 days or no-showing carries a
$200/stateroom charge and can suspend future offers).

Apprise alerts: `--alert-below N` (or `upgradeAlertBelow: N` in `config.yaml`, handy
for cron) sends one notification per run listing every upgrade – a higher class, or a
pricier category within your class – whose category-difference cost is at or below N.
Uses the top-level `apprise:` URLs from your config (per-account apprise entries
are ignored by this tool). Without a threshold set the script is display-only.

Guarantee categories are listed tagged `[GTY]` - often the cheapest way up a class,
but the cruise line assigns the cabin and you can't choose it - and connecting cabins
tagged `[connecting]`. Both alert only as a move to a higher class, never as a
pricier option within your own class, and keep their tag in the alert.

Notes: uses the first `accountInfo` entry in your config. Sailings with no inventory
for sale (sold out / too close to departure) are reported as such rather than priced.
`--limit N` caps how many candidate categories are listed per booking (0 = all).
Each booking's header shows `Reservation #id (name)` using `reservationFriendlyNames`
from your config, same as the main price checker. On a 340+ point account, solo
bookings are priced with the DP340 single-supplement code (same solo/Royal rule as
the main checker; the quote header shows "+ DP340"), and a booking that already
carries the code is called out.

---

## CheckRoyalCaribbeanCasinoOffers.py

Tracks the account's active **Club Royale casino offers** (the bookable offer codes
like `26XXX###`) and alerts when a reserve-by deadline is approaching. Upstream
carries its own version of this script; the one on this branch is the fork's rework.

```
python CheckRoyalCaribbeanCasinoOffers.py -c config.yaml --warn-days 14
```

- Lists every active offer: code, type, reserve-by date, perks (FreePlay etc.)
- **COMP** offers (second guest discounted/comped) are highlighted – generally more
  valuable than **GOBO** ("Get One, Buy One": second guest pays the going rate).
  The API's description text doesn't reliably distinguish them; the offer type code does
- Offers within `--warn-days` of their reserve-by date are flagged and, if `apprise:`
  is configured, sent as a notification

Uses the first `accountInfo` entry in your config; stateless (no history file).
Royal Caribbean only – the offers API is Club Royale's; Celebrity's Blue Chip Club
has no equivalent endpoint here, so a `cruiseLine: celebrity` account won't work.

---

## CheckRoyalCaribbeanCruiseHistory.py

Reports **past cruise history + who shared each stateroom**, plus Crown & Anchor
progress. For every account in `accountInfo` it pulls the per-sailing loyalty ledger
and upcoming bookings, then:

```
python CheckRoyalCaribbeanCruiseHistory.py -c config.yaml
python CheckRoyalCaribbeanCruiseHistory.py -c config.yaml --double-points 123456,789012
python CheckRoyalCaribbeanCruiseHistory.py -c config.yaml --new-double-points 345678
```

- Each person's past sailings: date, ship, nights, cabin, itinerary, points earned
- Roommate matching on past sailings by joining multiple accounts' histories on
  ship + sail date + cabin (the ledger only records the account holder)
- Upcoming bookings with the roommates the API lists per stateroom. A cruise you are
  on right now is tagged `[sailing now]` and one that has ended but not yet posted to
  the loyalty ledger is still listed: both are included in the points projection as
  estimates (same nights x suite/solo math) until Crown & Anchor posts them
- Cruises that have debarked but not posted yet (usually about a week) vanish from
  Royal's profile and are not in the ledger either - no API shows them. So the script
  remembers every booking it sees in `data/sailed-bookings.json` (`sailedBookingsFile`
  in config; guest counts and room type only, no names) and lists a remembered cruise
  that has sailed but not posted under "Points not posted yet", estimated in the
  projection. A cruise it never saw can be entered once with
  `--sailed SHIP:YYYYMMDD:NIGHTS[:GUESTS][:suite]` (e.g. `--sailed AN:20260920:7:solo`;
  first account in the config); it is remembered and drops out by itself once posted.
  To keep the file from being read or written at all, pass `--no-sailed-memory` (GUI:
  *Don't save sailed-bookings file*) or set `sailedBookingsFile: none` in the config;
  a `--sailed` cruise then counts for that run only
- C&A points projection for booked cruises (suite/solo multipliers, crystal-block and
  Diamond-Plus milestone math), with `--double-points` to mark bookings made during the
  original double-points promo ((base + suite + solo) x2) and `--new-double-points` for
  the newer promo shape that doubles only base + suite and pays the solo point single
  ((base + suite) x2 + solo: solo earns 3/night, suite solo 5/night). The API has no
  booking date, so you supply the IDs either way

Output is console-only (plus `logFile` if configured); the only file the script
writes is the sailed-bookings memory described above, and not even that with
`--no-sailed-memory`.
If `historyDb` is set in config.yaml (the main price checker's opt-in SQLite layer),
the report also flags **points that haven't posted yet**: cruises the price checker
snapshotted that have already ended but are missing from the loyalty ledger, with the
estimated points. Without `historyDb` this check is silently skipped - the API alone
cannot reveal an unposted cruise. Either way, `--pending-points N` (also a GUI field) manually adds
known-but-unposted points to the working balance for tier progress and projections,
disclosed as "+N pending"; it applies to every account in the config, so use it with
a single-account config file.
A 5-second cooldown is applied between account logins (same as the main script), and
accounts that fail login or have no sailings are called out in the household/shared-room
sections rather than silently shrinking them.

---

## SearchRoyalCaribbeanCruises.py

Finds Royal Caribbean sailings that match your criteria and prices them for your
party. GUI: **Cruise Search** (form values are remembered per config tab).

```
python SearchRoyalCaribbeanCruises.py -c config.yaml --start 2027-01-01 --end 2027-04-30 \
    --nights 6-9 --ports FLL,MIA --classes balcony --max-price 2500
python SearchRoyalCaribbeanCruises.py --public --ships Utopia,Icon --adults 2 --links
```

| Option | Meaning |
|---|---|
| `--start` / `--end` | sail-date window (default tomorrow → +18 months) |
| `--nights` | `7`, `6-9`, `10+`, `-5` |
| `--ships`, `--avoid-ships` | ship codes or name fragments (`WN`, `Utopia`) |
| `--ports`, `--destinations` | departure port / destination codes or names (`FLL`, `Galveston`, `CARIB`, `Alaska`) |
| `--visits` | must call at one of these port codes (`CCY`) |
| `--classes` | `interior,oceanview,balcony,suite` (default all) |
| `--exclude-gty`, `--exclude-studio` | leave guarantee cabins (Royal's `guarantee` flag) or Studio cabins out of live prices; a class with nothing else left shows `excluded` |
| `--b2b` | also list back-to-back chains whose **combined** nights meet `--nights` (e.g. 3 + 4 for 7) |
| `--b2b-legs N` | most sailings per chain (2-4, default 2) |
| `--b2b-ship-change` | allow switching ships between legs (same port, same day) |
| `--adults`, `--children` | party; prices are party totals incl. taxes & fees |
| `--max-price`, `--max-per-night` | budget on the cheapest wanted class |
| `--sort` | `price` (default), `pernight`, `date` |
| `--limit N` | rows shown (default 30) |
| `--reprice N` | live-price the N cheapest matches (default 30; 0 = search prices only) |
| `--dp340` | `auto` (default) / `compare` / `on` / `off` – see below |
| `--senior`, `--military`, `--police`, `--fire` | pricing qualifiers |
| `--currency` | pricing currency (default `USD`) |
| `--links` | list a booking link for each row under the table |
| `-c` / `--config` | config file to log in with |
| `--account` | which `accountInfo` entry (1-based or part of the username) |
| `--public` | no login: public prices, no loyalty/state/DP340 |

How it works: the public `cruiseSearch` graph behind royalcaribbean.com/cruises
returns the candidates (filtered server-side on dates/nights/ship/port/destination
codes, then re-checked per sailing here – one search "cruise" groups sailings of
different lengths). Its price is the cheapest per-person fare incl. taxes for your
occupancy (`adults:1` is the real solo price). The cheapest N are then live-priced
through the room-selection rooms API – the same POST the price checker uses – with
your Crown & Anchor number, residency state and qualifiers. Search-only prices are
marked `*`.

With a budget set, only matches whose search price is near the budget are live-priced,
and rows whose live price ends up over it are dropped. When that (or a sold-out class)
empties the table, the script says how many were dropped and why, with the closest miss.
The login fetches only your profile, so the search does not depend on Royal's
sailing-history service being up.

**DP340** (Diamond Plus single-supplement code) applies only to 1 adult with no
children and needs a Crown & Anchor number. In `auto`/`compare` each sailing is
priced with and without the code and the saving is shown as `875 (-241)`; `on` sends
only the DP340 request (half the calls). Royal is the authority on eligibility: a
rejected code comes back as an `INVALID_COUPON_CODE` advisory and the DP340 column
says `rejected` (Dec 2026: the code was accepted for a 337-point account, so the
script does not pre-filter on 340 points).

**Back-to-backs** (`--b2b`): a chain's next leg must depart the port where the
previous leg ended (the last call in its itinerary, so one-ways work) on the day
it arrives – same ship unless `--b2b-ship-change`. Leg lengths are unrestricted;
only the combined nights must meet `--nights`. The first leg must start in the
date window from a wanted departure port, ship filters apply to every leg, and
destination / `--visits` are satisfied by any leg. Chains get their own table
(`7 (3+4)` in the N column, legs listed underneath); each leg is live-priced and
the chain price is the sum of each leg's cheapest cabin per class – staying in one
cabin can cost more, which is what FindBackToBackCabins.py checks.

Royal only – the cruiseSearch graph does not index Celebrity (issue #77).

---

## CheckRoyalCaribbeanGui.py

A **desktop GUI (Tkinter, no extra dependencies)** that wraps all seven scripts in
one dark-themed window – Price Checker, Cabin Upgrades, Casino Offers, Cruise History,
Back-to-Back Cabins, Cruise Planner Browser and Cruise Search:

```
python CheckRoyalCaribbeanGui.py
```

- **Bottom tabs, one per config file** (e.g. `config.yaml.alice`, `config.yaml.bob`):
  the `+` tab adds one, right-click removes or opens it in your editor. Each tab keeps
  its own output pane and its own saved form values for the account-based scripts;
  ship-search settings are shared. Tabs show ▶ / ✓ / ✖ while running / after a run.
- **Script picker + options form** generated per script (tooltips on every field).
  Back-to-Back and the Cruise Planner Browser get live dropdowns: the fleet list
  (brand-filtered, new ships' ALL-CAPS API names normalized to display casing) and,
  for the Cruise Planner Browser, a ship's actual sailing dates after picking it.
- **Cruise Planner Browser menu options**: an *MDR menus only* checkbox (`-M`) skips the
  cabin prices, add-ons and activities and prints just the dining room menus; *Menu names
  table* (`-t`) prints one line per day with the menu names instead of the full menus; *MDR meals*
  (`-m`) picks the services and, as a GUI-only default, opens set to `lunch,dinner` (clear
  it for every service); *Exclude kids menus* (`-n`) drops the kids menus. The script's own
  defaults print everything, so command-line and upstream users are unaffected.
- **Run / Refresh, Run All Tabs** (each config sequentially), **Stop**, repeat-every-N-hours
  timer, and per-run **HTML reports** (Export button, or auto-export to `reports/`).
- Output pane: ANSI colors rendered, smart autoscroll, Ctrl+F search, font zoom
  (Ctrl +/−/wheel), right-click copy/export menu.
- Scripts run as child processes, so the GUI never interferes with CLI/cron/Docker
  usage. Settings persist in `gui_settings.json` (gitignored, next to the script/exe).

**Windows exe**: `pyinstaller CheckRoyalCaribbeanGui.spec` (windowed; bundles the seven scripts and
runs them via the exe's internal `--run-script` dispatch). Because the scripts are bundled at
build time, the exe keeps running its built-in copies until you rebuild it - run the `.py`
directly if you want script changes picked up immediately. Unit tests for its helpers
live in `unittests/test_gui_helpers.py`.

---

## Changes to the upstream scripts

Besides the added scripts, this branch changes two of upstream's own:

**CheckRoyalCaribbeanPrice.py**

- *Booking-details fallback.* Royal's bot protection (Akamai) only releases the
  enriched bookings to its own mobile apps. Upstream sends one app identity; here the
  request goes through `fetch_profile_bookings()`, which tries an Android and then an
  iOS app user-agent, remembers the one that worked for the rest of the run, and tells
  a bot-protection block apart from an ordinary failure. If every identity is refused
  it says so plainly and reports how many bookings are being withheld.
  `bookingsUserAgent` in `config.yaml` puts your own user-agent first
  (see [docs/config.md](docs/config.md)). Cabin Upgrades and Cruise History use the same call.
- *Group bookings in the payment summary.* Royal publishes no balance for group
  bookings, and its paid-in-full flag is not reliable for them. In the end-of-run
  check-in / final-payment table a group booking with no reported balance shows
  `(paid - presumed, group booking)` once its final-payment date has passed and
  `(group booking - balance not available)` before that. A balance Royal does report,
  or a `reservationsPaidInFull` entry, always wins.

**BrowseRoyalCaribbeanPrice.py** – Main Dining Room menu options
(see [docs/browse.md](docs/browse.md)):

| Option | Meaning |
| --- | --- |
| `-M`, `--menusonly` | print only the MDR menus; skips cabin prices, add-ons and activities |
| `-t`, `--menutable` | one line per day with the menu names instead of the full menus |
| `-m`, `--meals` | only these services: `breakfast`, `brunch`, `lunch`, `dinner` (comma-separated) |
| `-n`, `--nokidsmenus` | leave the kids menus out |
