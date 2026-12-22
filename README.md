# CheckRoyalCaribbeanPrice
Checks if you have the cheapest price for your **Royal Caribbean** and **Celebrity Cruises** purchases (beverage packages, excursions, internet, etc.).  Not affiliated with Royal Caribbean Group in any way. 
- ✅ Automatically checks your purchased packages (no need to enter them manually)  
- ✅ Alerts you if a lower price is available (email, ntfy, Home Assistant, etc) 
- ✅ Finds deals specific to each passenger (loyalty or casino status, age-based or room specials) where other "royal price trackers" only find publicly available (often higher) prices
- ✅ ~~Shows currently assigned cabin in Royal's backend system (*likely* the room you will get if purchased a GTY "We choose your room")~~ Reports of being patched by Royal
- ✅ Shows the payment balance Royal's backend system thinks they are owed (does not include TA's take!) and estimated final payment date
- ✅ Supports multiple Royal and Celebrity accounts or linked cruises
- ✅ Handles all currencies (checks each item based on the currency used to purchase it)
- ✅ Can automatically check **cabin prices** for any cruise you booked, using loyalty/senior/resident discounts
- ✅ Can create a "watchlist" to check prices of items you have not purchased (thanks @jhedlund)  
- ✅ Can also watchlist **cabin prices** with just a booking URL (no login required, supports discounts)  
- ✅ Can display active sitewide promotions (flash sales, percentage-off deals) for each sailing
- ✅ Runs on Windows, macOS, Linux, Docker, iOS, Android, and Home Assistant. Also a vibe-coded Android App and Greasemonkey script
- ✅ Completely open source, free to use or modify.
- ✅ Separate `BrowseRoyalCaribbeanPrice.py` script lets you look up any cruise's addon prices, cabin prices, onboard activity schedule, MDR menus, and dress codes. No setup/account required! Runs on Windows, macOS, Linux, Docker, iOS, Android. Also made a vibe-coded Android App and a Web-based version.
   

> ⚠️ This is **not a hack**. All API calls and data are publicly available. The script simply automates what you can do on the Royal Caribbean website.

If the code saved you money or correctly predicted your cabin number, please star the repo or post on your favorite cruise board.

### Installation
- [Install (Windows 10/11 Option) - Python Not Required!](docs/install-windows.md)
- [Install (MacOS Option) - Python Not Required!](docs/install-macos.md)
- [Install (Python Source Code, Recommended Option, any Operating System)](docs/install-python.md)
- [Install (Greasemonkey script, runs in your browser, Python Not Required)](docs/install-greasemonkey.md)
- [Install (iOS / iPhone)](docs/install-ios.md)
- [Install (Android)](docs/install-android.md)
- [Install (Home Assistant Addon/App Option)](docs/install-homeassistant.md)
- [Install (Docker Option - thanks @JDare)](docs/install-docker.md)

### Advanced Configuration & Usage
- [Edit Config File](docs/config.md)
- [Run](docs/run.md)
- [Output](docs/output.md)
- [Get Cruise URL for Watchlist Functionality (Optional - This is only for a cruise you have not booked!)](docs/watchlist-cruise-url.md)
- [Watch List for Beverage Packages/Excursions/etc (Optional)](docs/watchlist-addons.md)
- [Notification Emails/Pushbullet/etc via Apprise (Optional)](docs/apprise.md)
- [Automating](docs/automating.md)

### BrowseRoyalCaribbeanPrice
A separate tool in this repo that browses **any** Royal Caribbean or Celebrity sailing and displays current public prices for every excursion, drink package, and dining package, plus the cheapest cabin in each category, onboard activity schedule (trivia, game shows, theme nights), MDR menus, and dress codes. No account, config file, or setup required.
- [Browse RoyalCaribbean Prices](docs/browse.md)

### Reference
- [Other Notes - Find GTY Early and Other Tips](docs/other-notes.md)
- [Related Tools](docs/related-tools.md)
- [Issues](docs/issues.md)

### Fork-Only Tools

This is the `fork-tools` branch of `tecmage/CheckRoyalCaribbeanPrice`. It tracks jdeath's `main` (merged regularly, so everything above applies unchanged) and adds the scripts below. Full options and behavior for each are in [FORK-TOOLS.md](FORK-TOOLS.md).

```
git clone -b fork-tools https://github.com/tecmage/CheckRoyalCaribbeanPrice
pip install -r requirements.txt
python CheckRoyalCaribbeanGui.py        # or run any script directly
```

| Script | What it does | Account needed? |
| --- | --- | --- |
| `SearchRoyalCaribbeanCruises.py` | Search Royal Caribbean sailings by date window, nights, ship, departure port, destination, port of call and cabin class, then live-price the cheapest matches for your party with your loyalty number, residency and senior/military/police/fire qualifiers. Can price solo sailings with the DP340 Diamond Plus code and show the saving, skip guarantee (GTY) or Studio cabins, apply a total or per-night budget, and build back-to-back chains whose combined nights meet your target. Royal only. | Optional (`--public` for public prices) |
| `FindBackToBackCabins.py` | Find cabins that stay open across consecutive sailings so you never move (back-to-back), list a single sailing's open cabins with prices, or price chains leg-by-leg. Port/starboard, deck, category, hump and deck-quality filters. Royal and Celebrity. | No |
| `CheckRoyalCaribbeanUpgrades.py` | What moving each booked cruise to a better stateroom would cost, as two deltas: against what you paid, and against your category's current rate. Detects Club Royale casino rates and the fare's deposit type, and can send Apprise alerts below a threshold. | Yes |
| `CheckRoyalCaribbeanCasinoOffers.py` | List active Club Royale offers with reserve-by dates, highlight COMP over GOBO, and warn (optionally via Apprise) as deadlines approach. Upstream ships its own version of this script; the one here is this fork's rework. Royal only. | Yes |
| `CheckRoyalCaribbeanCruiseHistory.py` | Past cruises per account with roommate matching across household accounts, upcoming bookings, and Crown & Anchor points, tier and milestone projections (suite/solo multipliers, double-points promos, points not posted yet). It remembers the bookings it has seen in `data/sailed-bookings.json` (guest counts and room type, no names) so a cruise that has ended but not posted is still counted; to turn that off so the file is never read or written, run it with `--no-sailed-memory`, tick *Don't save sailed-bookings file* in the GUI, or set `sailedBookingsFile: none` in `config.yaml`. | Yes |
| `CheckRoyalCaribbeanGui.py` | Tkinter desktop GUI for all seven scripts (the five above plus the price checker and the browser): one tab per config file, an options form per script, live colored output, ship and sail-date dropdowns, HTML reports, Run All Tabs and a repeat timer. `pyinstaller CheckRoyalCaribbeanGui.spec` builds a windowed Windows exe. | Per script |

The branch also carries a few changes to the upstream scripts ([details](FORK-TOOLS.md#changes-to-the-upstream-scripts)):

- **Price checker** – the booking-details request falls back through several mobile-app identities when Royal's bot protection refuses one (`bookingsUserAgent` in the config adds your own), and group bookings, for which Royal publishes no balance, are shown as presumed paid once their final-payment date has passed.
- **Browse script** – `-M` (MDR menus only), `-t` (menu-names table), `-m` (pick meal services) and `-n` (no kids menus).

Tests for all of it run with `python -m pytest unittests/`.

### Credits

Thanks to contributors:
- Anonymous (Retrieve AccountID programmatically)
- @cyntil8 (Celebrity support, per-day pricing, various bug fixes)  
- @tecmage (UDP, Coffee Card, Evian Water logic, and a ton of fixes)  
- @iareanthony (fixed "The Key")  
- @jipis (internet pricing & passenger specials)  
- @ProxesOnBoxes (date display options, config improvements)
- @JDare (Docker support and documentation, github workflow)
- @jhedlund (Watchlist)
- @chblan (fix for iPhone script)
- @AESternberg (Formatting and updates to below Browse script, refactoring, and many fixes)
- @C2Tech-sys (A bunch of fixes, sql output, etc)
- @RoyalCaribbeanBlog.com for featuring in an [article](https://www.royalcaribbeanblog.com/2025/04/19/cruise-price-trackers)
- Frommers.com for featuring in an [article](https://www.frommers.com/tips/cruise/how-to-save-hundreds-on-royal-caribbeans-packages-and-excursions/)
