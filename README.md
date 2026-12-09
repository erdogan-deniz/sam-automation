# SAM Automation

Automatically unlock all Steam achievements, farm trading card drops, and boost playtime across your entire game library.

![Python](https://img.shields.io/badge/python-3.12-blue)
![Platform](https://img.shields.io/badge/platform-Windows-lightgrey)
![License](https://img.shields.io/badge/license-MIT-green)

## How it works

SAM Automation drives [Steam Achievement Manager (SAM)](https://github.com/gibbed/SteamAchievementManager)
via [pywinauto](https://github.com/pywinauto/pywinauto) UI automation.
It iterates through your game library, opens each game in SAM, clicks **Unlock All**,
then **Commit Changes**, and moves to the next.

Progress is saved after every game — if interrupted, re-running resumes from where it left off.

## Requirements

- Windows 10 / 11
- Python 3.12
- Steam (must be running and logged in)
- SAM.Game.exe is downloaded from the official GitHub release on first run.
  The installer checks the release SHA-256 and package contents before replacing
  files. It records the version last and recovers interrupted updates on startup.
  If recovery is blocked, close SAM and retry. Keep .sam-rollback.json until
  recovery finishes. Manual installations without a hash manifest are checked
  for the three required binaries only.

## Installation

Use PowerShell in the extracted source folder, or clone the repository first.
Skip the first two lines if you already have the source.

```powershell
git clone https://github.com/erdogan-deniz/sam-automation.git
cd sam-automation
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip check
if (!(Test-Path config.yaml)) { Copy-Item config.example.yaml config.yaml }
```

Edit `config.yaml` and fill in the required fields:

```yaml
steam_api_key: "YOUR_API_KEY"
steam_id:      "YOUR_STEAM_ID"
```

## Upgrading to 1.22.0

Stop older runs and back up config.yaml and data before switching versions.
Install the updated requirements in the environment you will use. Keep the
existing config and progress files. For optional QR sign-in, install Tcl/Tk
with Python and follow the [sign-in instructions](#sign-in-to-steam-cm-with-a-qr-code).

If upgrading from before 1.21.0, rebuild any saved wishlist cleanup list
with a dry run before using --remove --saved.

Windows encrypts existing session files on first use. Returning to an older
version or changing Windows accounts may require signing in again. See
[Security](SECURITY.md) and the [changelog](CHANGELOG.md).

## Usage

Flag names are case-insensitive in every script: `--RESET` is `--reset`.

### Sign in to Steam CM with a QR code

Run this command when you need a new client session. Install the current
requirements first and set `steam_id` in `config.yaml`. The window needs
Python with Tcl/Tk and an interactive Windows desktop.

```bash
python scripts/login_qr.py
```

Scan the code in Steam Guard. Check that the request matches the sign-in you
started on this PC. The program requests a Steam client session under the
device name SAM Automation. Decline unexpected requests. Keep the QR private.
Press Escape or close the window to cancel. The attempt expires after five minutes.

The command checks the configured account, signs in to Steam CM and waits for
the license list before replacing the encrypted client session. Subsequent
runs can reuse it without a saved password. Browser cookies stay separate.
Unattended jobs never open this window.

### Windows scheduled runs

Use the project virtual environment. Check each plan first. The checks verify
the config file exists and read command help without logging in or starting games.

```powershell
python scripts/night_run.py night --check
python scripts/night_run.py recheck --check
```

Removing `--check` runs real operations on the configured account. The night
plan adds demos and free content, farms cards, boosts playtime and fills the
wishlist in sequence. The separate recheck plan runs achievements with
`--retry-done`. Use an interactive Windows session for SAM. Checking the plan
does not verify login, desktop availability or Steam connectivity.

The two plans share a lock. Child processes receive closed standard input
and use saved sessions without opening a browser or requesting a password.
Each run writes a separate directory under `logs/night` or `--log-dir`.
See `result.log` and each step's output and error files. A missing final
`END` line means the runner did not record completion.

The runner returns zero only when all steps succeed. Independent steps continue
after a failure and the first nonzero code reaches Task Scheduler. An interrupt
stops the plan with code 130. Cards, playtime and achievements also return a
nonzero exit code for partial or interrupted runs when started directly.
The demo and free content commands return 2 for deferred IDs or an early
stop due to license limits, rate limits or repeated replies without grants.
An explicit refusal alone is a completed decision. Errors take precedence
over partial results. Other independent night steps can still run.

Installing the project does not create or enable a schedule.

For a daily time limit, pass `--window 02:00-11:00` to the night runner and
set the start time separately in Windows Task Scheduler. The window uses the
Windows local clock. The plan runs once, skips starts outside the window and
reserves the last minute for cleanup. It sends Ctrl+C to the active step in
its own hidden console. At the deadline Windows stops any processes still
in that step's job. A time limit returns 124. Unfinished work can remain in
the queue and later steps may not run. Check the logs before retrying.

For a scheduled night with several long steps, use
`python scripts/night_run.py night --window 02:00-11:00 --share-window`.
This runs demos, free content, wishlist additions, cards and playtime in that
order. Each step gets an equal share of the remaining time, including its
last minute for cleanup. Finishing early leaves more time for later steps.
A step that runs out of its share records 124 and the next step can start.
The overall result is 2 for partial work, unless an error, interruption or
the end of the full window takes precedence. Without this option the original
order and single deadline still apply.

Cards, playtime and achievements check the local Steam account at work
boundaries. Achievements also require an accessible Windows input desktop.
A failed check stops that command so it can be retried after sign-in. These
checks cannot detect every brief disconnect or confirm server-side playtime.

Temporary Steam errors during account checks, store search and catalog reads
get a limited number of retries. Store search waits at least 60, 120 and 240
seconds after successive HTTP 429 responses. If Steam requests a longer wait
than ten minutes, the check stops. A failed account lookup is reported
separately from local configuration errors. These retries apply only to reads.

### Achievements (CLI)

```bash
# 1. Scan your Steam library → writes data/games/ids/all.txt
python scripts/scan_library.py

# 2. Unlock (resumes automatically if previously interrupted)
python scripts/achievements/farm_achievements.py

#    --retry-errors    include errors alongside pending games
#    --only-errors     restrict the queue to previous errors
#    --only APPID      narrow the queue to selected IDs (repeatable)
#    --preview         print the local queue without launching Steam or SAM
#    --reset           wipe all progress and start over
#    --retry-without   re-check ONLY games SAM marked "no achievements" (without.txt)
#    --retry-done      re-run ONLY already-unlocked games (unlocked.txt),
#                      e.g. after new achievements were added to them
```

For a targeted retry, inspect the queue first. Replace the example IDs with
your own. Remove `--preview` to run the same filters against current progress.
Configured exclusions still apply. A global reset cannot be combined with a
preview or a targeted selection.

```bash
python scripts/achievements/farm_achievements.py --only-errors --only 10 --only 20 --preview
```

Scanning keeps previously recorded IDs by default. Run
`python scripts/scan_library.py --dry-run --allow-shrink` to inspect missing IDs
without changing the list or name cache. Omit `--dry-run` only if you want to
remove those IDs. Removal requires all three sources to pass consistency checks
and the list to stay unchanged during the scan. Exit code 2 means a partial
scan. New IDs can still be saved, and old IDs are retained.

### Card farming (CLI)

Discovery checks the signed-in account and follows the badge pages. If Steam
returns a login screen, an incomplete list or no readable counters, the command
reports an error before starting games. An expired session gets one refresh.

```bash
# Start farming (idles games until all remaining card drops are collected)
python scripts/cards/farm_cards.py
```

### Playtime boosting (CLI)

```bash
# Show the games that would be boosted, then exit
python scripts/playtime/boost_playtime.py --list

# Boost every game in all.txt via short SAM sessions (resumable)
python scripts/playtime/boost_playtime.py

#    --reset         re-boost everything (clears playtime/done.txt)
#    --retry-skips   retry games that previously failed to connect (clears skip.txt)
```

### Growing the library (CLI)

All three scripts are **dry-run by default** — they only report what they
found. The account is modified only when you pass `--add`. All are resumable:
state lives in `data/games/ids/` and a re-run picks up where it stopped.

```bash
# Add all free, released Steam content to your library (CM request_free_license).
# Candidates come from the whole Steam catalog; DLC only for games you own.
python scripts/library/add_free_content.py            # dry-run: how many candidates
python scripts/library/add_free_content.py --add      # actually add
python scripts/library/add_free_content.py --add --dlc  # only free DLC for your games

#    --games --dlc --software --videos --hardware
#                    content types, flags combine (default: all)
#    --saved         with --add: use the list from the last search instead of
#                    scanning the catalog again (no type flags)
#    --list          show current candidates and exit
#    --reset         wipe resume state
#    --retry-errors  retry transient failures, retaining unresolved IDs
#    --limit N       cap how many are added per run

# Add every demo to your library (same CM mechanism, separate from add_free_content.py)
python scripts/library/add_demos.py           # dry-run: how many candidates
python scripts/library/add_demos.py --add     # actually add

#    --list          show current candidates and exit
#    --reset         wipe resume state
#    --retry-errors  retry transient failures, retaining unresolved IDs
#    --limit N       cap how many are added per run

# Add paid, released Steam content to your wishlist (IWishlistService/AddToWishlist);
# free content is skipped (add_free_content.py puts it in the library), unreleased too
python scripts/library/fill_wishlist.py         # dry-run: how many candidates
python scripts/library/fill_wishlist.py --add   # actually add

#    --games --dlc --software --videos --hardware
#                    only these types, flags combine (default: all);
#                    no demos (demos go to the library via add_demos.py)
#    --list          show current candidates and exit
#    --reset         wipe resume state
#    --retry-errors  retry transient failures, retaining unresolved IDs
#    --limit N       cap how many are added per run
#    --interval SEC  pause between adds (default 1.0; 0 = full speed)

# Remove free and unreleased items from the wishlist (IWishlistService/RemoveFromWishlist)
python scripts/library/clean_wishlist.py           # dry-run: how many to remove
python scripts/library/clean_wishlist.py --remove  # actually remove
# --remove --saved requires a candidate list for this Steam ID. Regenerate legacy lists with a dry run.

#    --free --unreleased  only this reason, flags combine (default: both)
#    --list               show current removal candidates and exit
#    --limit N            cap how many are removed per run
#    --interval SEC       pause between removals (default 1.0)

# Sell the Steam inventory or grind it into gems, whichever pays more (market/sellitem,
# ajaxgrindintogoo). Never touches booster packs or cards of unfinished badges.
python scripts/library/sell_inventory.py          # dry-run: plan and totals
python scripts/library/sell_inventory.py --list   # one line per item
python scripts/library/sell_inventory.py --sync-preview  # compare local records with Steam
python scripts/library/sell_inventory.py --sync          # update the local journal only
python scripts/library/sell_inventory.py --sell   # list the lots (confirm them in Steam Guard)
python scripts/library/sell_inventory.py --grind  # grind into gems (irreversible)
# Only known cards, backgrounds and emoticons with valid market data qualify.
# After an interrupted or ambiguous request, check the inventory, listings and
# confirmations in Steam. With all runs stopped, remove only reconciled asset IDs
# from data/games/ids/inventory_sale/uncertain.txt. Even --reset preserves this file.

#    --limit N       cap how many operations run (sells and grinds together)
#    --interval SEC  pause between operations (default 3.0)
#    --reset         reset working lists, keeping sold and uncertain IDs
```

All three stop honestly rather than pretending to finish: `add_free_content.py` and
`add_demos.py` stop when the account hits its free-license ceiling, and
`fill_wishlist.py` backs off on Steam's rate limit and stops after five
consecutive throttles. None report success when they stopped early.

When Steam times out and new license packages appear, the demo and free
content commands compare the requested App IDs with those packages before
retrying. Verified IDs count as added. A `reconcile` journal event distinguishes
ownership confirmed this way from a direct reply. If the package catalog is
incomplete, unresolved IDs are deferred.

Long store checks for free content and wishlist additions save each verified
batch in `data/store-us-en-v1.sqlite3`. After interruption, rerun the same
command. It reuses public store results for up to 30 hours, matches them by
App ID and clears completed entries. An incomplete reply stops discovery
before replacing candidates. Wishlist removal always checks the store afresh
unless you explicitly use a saved candidate list.

### Concurrent runs and recovery

Copies of this version share locks under %USERPROFILE%/AppData/Local/sam-automation/locks.
Achievements, playtime and cards share the SAM lock. Adding and removing wishlist
items share a second lock. Free games and demos share a third. Inventory runs
have their own lock. Older copies do not honor these locks.

Each confirmed wishlist change is saved immediately in added.pending beside
added.txt. Readers include pending changes immediately. The sorted list is updated
every 256 changes and at the end of a run. Keep both files in backups. After an
interruption, leave the journal in place for automatic recovery.

### Checking the records against Steam (CLI)

Steam's games list can omit owned demos and free content. The default check
reports those entries as unconfirmed. Use --licenses to check them against
Steam package licenses and the local appcache/packageinfo.vdf as well. This
option uses a saved Steam client session for the configured account. It never
prompts for a password. Neither mode adds or removes content.

The report counts historical wishlist entries still on the list, missing
entries already in your library, and entries found in neither source.
Ownership alone cannot tell you why an item left the wishlist.

```bash
python scripts/verify/verify_state.py
python scripts/verify/verify_state.py --licenses
```

- Exit 0 means all recorded additions were confirmed.
- Exit 1 means a historical wishlist entry is absent and ownership could
  not be confirmed. This takes precedence if another check was incomplete.
- Exit 2 means a check failed or some licenses remain unconfirmed.

## Configuration (`config.yaml`)

| Parameter | Default | Description |
| --- | --- | --- |
| `steam_api_key` | *(required)* | Steam Web API key |
| `steam_id` | *(required)* | Steam ID, vanity name, or full profile URL |
| `sam_game_exe_path` | `./external/SAM/SAM.Game.exe` | Path to SAM.Game.exe; downloaded automatically if missing |
| `steam_path` | *(auto)* | Steam installation directory; auto-detected from the registry if omitted |
| `exclude_ids` | — | App IDs to skip for achievements, playtime and card farming |
| `game_ids_file` | — | Path to a text file with App IDs (one per line); merged (union) on top of `game_ids`, and suppresses the `scan_library.py` list (`all.txt`) |
| `game_ids` | — | Explicit list of App IDs; suppresses the `scan_library.py` list (`all.txt`), but is merged (union, deduped) with `game_ids_file` rather than overriding it |
| `launch_delay` | `3` | Seconds to wait after launching SAM.Picker.exe |
| `load_timeout` | `20` | Max seconds to wait for a game's stats to load in SAM |
| `post_commit_delay` | `0.2` | Pause after Commit Changes (seconds) |
| `between_games_delay` | `0.1` | Pause between games (seconds) |
| `max_consecutive_errors` | `100` | Consecutive error threshold before emergency stop |
| `max_concurrent_games` | `1` | How many games to idle simultaneously (card farming) |
| `card_check_interval` | `10` | Minutes between card drop checks (card farming) |
| `playtime_idle_duration` | `120` | Seconds to idle each game (playtime boost) |
| `playtime_target_minutes` | `3` | Minimum playtime per game; games below this are boosted |
| `playtime_concurrent_games` | `10` | How many games to idle in parallel (playtime boost) |
| `launch_stagger` | `3` | Seconds between staggered game launches within a batch (playtime boost) |
| `telegram_bot_token` | — | Telegram Bot API token; enables remote completion/error notifications (optional) |
| `telegram_chat_id` | — | Telegram chat ID to send notifications to (optional) |

## Getting a Steam API Key and Steam ID

### Steam API Key

1. Go to <https://steamcommunity.com/dev/apikey>
2. Log in and register a key (any domain works, e.g. `localhost`)

### Steam ID

Your Steam ID is the 17-digit number in your profile URL, a vanity name, or the full URL.
All three formats are accepted:

```text
76561198000000000
gabelogannewell
https://steamcommunity.com/id/gabelogannewell
```

Find your Steam ID at <https://www.steamidfinder.com> or in Steam → your username → View Profile.

## Project structure

```text
sam-automation/
├── app/                    # Core library
│   ├── auth/               # Steam authentication (TOTP, JWT, keyring)
│   ├── cards/              # Card drop tracking and farming logic
│   ├── cookies/            # Steam web cookie extraction
│   ├── demos/              # Demo discovery and granting (CM, mirrors free_games/)
│   ├── free_games/         # Free-license discovery and granting (CM)
│   ├── sam/                # SAM process automation (launcher, UI)
│   ├── steam/              # Steam data access (API, CM, local files)
│   ├── wishlist/           # Catalog discovery and wishlist adding (Web API)
│   ├── cache.py            # State file helpers
│   ├── config.py           # config.yaml loader
│   ├── exceptions.py       # Custom exception hierarchy
│   ├── game_list.py        # App ID source merging
│   ├── id_file.py          # Text file ID list helpers
│   ├── logging_setup.py    # File + console logging
│   ├── notify.py           # Local toast + Telegram notifications
│   ├── run_lock.py         # Per-user locks shared across project copies
│   ├── safety.py           # Consecutive-error tracker
│   ├── unlock_result.py    # Achievement unlock result type
│   └── validator.py        # Pre-run config/param validation
├── scripts/
│   ├── login_qr.py               # Sign in to Steam CM with Steam Guard
│   ├── scan_library.py           # Collect App IDs (VDF + API + CM) → data/games/ids/all.txt
│   ├── achievements/
│   │   └── farm_achievements.py  # Main achievement unlock loop
│   ├── cards/
│   │   └── farm_cards.py         # Idle games to collect card drops
│   ├── library/
│   │   ├── add_free_content.py   # Add all free content (games, DLC, …) to the library
│   │   ├── add_demos.py          # Add every demo to the library
│   │   ├── fill_wishlist.py      # Add paid, released Steam content to the wishlist
│   │   ├── clean_wishlist.py     # Remove free and unreleased items from the wishlist
│   │   └── sell_inventory.py     # Sell the inventory on the market or grind it into gems
│   ├── playtime/
│   │   └── boost_playtime.py     # Boost low-playtime games via short SAM sessions
│   └── verify/
│       └── verify_state.py       # Check added.txt records against the Steam account
├── .github/
│   ├── workflows/ci.yml    # CI: version check, pre-commit, tests
│   └── scripts/
│       └── check_version.py  # Release version-invariant gate (run by CI only —
│                              # not a project script, lives outside scripts/)
├── data/                   # Runtime state (gitignored)
│   └── games/
│       ├── names.json      # AppID → game name cache
│       └── ids/
│           ├── all.txt             # Master list of App IDs (from scan_library.py)
│           ├── achievements/       # unlocked, error, without
│           ├── cards/              # done.txt
│           ├── demos/              # candidates, added, refused, error
│           ├── free/               # candidates, added, refused, error
│           ├── playtime/           # done.txt, skip.txt
│           ├── wishlist/           # candidates, added, refused, error
│           ├── wishlist_clean/     # candidates, removed
│           └── inventory_sale/     # listed, pending, ground, refused
├── logs/                   # Session logs (gitignored)
├── external/
│   └── SAM/                # SAM binaries (auto-downloaded on first run)
├── config.example.yaml
└── requirements.txt
```

## State files

All state is stored in `data/games/` (gitignored) as plain-text files — one App ID per line.
Delete or edit them manually if needed.

**Master list** (`data/games/ids/`)

| File | Purpose |
| --- | --- |
| `all.txt` | App IDs collected by `scripts/scan_library.py` (VDF + Steam API + Steam CM) |
| `../names.json` | AppID → game name lookup, populated alongside the scan |

**Achievements** (`data/games/ids/achievements/`)

| File | Purpose |
| --- | --- |
| `unlocked.txt` | Successfully processed games |
| `error.txt` | Games that errored out (retryable) |
| `without.txt` | Games **SAM** confirmed have no achievements (skipped permanently) |
| `not_owned.txt` | Games **SAM** reports as not owned ("You don't own that game": expired licenses, free weekends, demos, family sharing). Skipped permanently; `--reset` clears them |

**Cards** (`data/games/ids/cards/`)

| File | Purpose |
| --- | --- |
| `done.txt` | Games with no remaining card drops |

**Free content** (`data/games/ids/free/`), **Demos** (`data/games/ids/demos/`)
and **Wishlist** (`data/games/ids/wishlist/`) share the same four-file layout:

| File | Purpose |
| --- | --- |
| `candidates.txt` | Discovered App IDs still to process (minus owned/already-added) |
| `added.txt` | Successfully added |
| `refused.txt` | Steam refused permanently (delisted, already owned, not free) — never retried |
| `error.txt` | Transient failures eligible for `--retry-errors` |

For free content and demos, Steam grants a batch in order and cuts it short at
its license quota while still answering `OK`. An App ID counts as refused only
when a later one in the same batch was granted; the rest are not recorded and
are asked for again on the next run. The run stops after 10 answers in a row
that grant nothing.

Both scripts append every request and every server response to
`data/license_journal.jsonl` (one JSON object per line, with the account's
license count at that moment). The file is not rotated and `--reset` keeps it;
it is the raw data for measuring Steam's undocumented license rate limit.

The wishlist keeps candidates of each type selection apart, e.g.
`candidates_games.txt` for `--games` or `candidates_games_software.txt`.

**Wishlist cleanup** (`data/games/ids/wishlist_clean/`) keeps `candidates.txt`
(remaining items from the latest search) and `removed.txt` (history). A removed App ID is
also dropped from the wishlist `added.txt`, so an unreleased game comes back as
a candidate once it is out.

**Inventory sale** keeps asset IDs in `data/games/ids/inventory_sale/`.
Run `--sync-preview` or `--sync` separately with a saved Steam Community login.
Both commands read the account's active listings and sale history. Only
`--sync` updates local files. Run it again after confirming or selling lots.

- `pending.txt` tracks submissions awaiting confirmation. Matching active
  lots move to `listed.txt`. A matching sale moves the ID to `sold.txt`.
- Unmatched IDs keep their previous status. Exit 2 means some still need
  manual review. Exit 1 indicates a failed check. Retry after interruption.
- `ground.txt` tracks items converted to gems and `refused.txt` tracks
  refusals. Both `sold.txt` and `uncertain.txt` survive `--reset`.

The planner checks the minimum fee against the first page of active listings.
If the sample cannot establish a minimum, it warns and uses 83 kopecks per
component for RUB. Conflicting rates stop the run. Check Steam's final quote.

An item stays out of automatic sale and grinding when a bid has no asking
price for comparison, or when its net proceeds are at most half the net
asking price and the gap is at least ₽50. Use `--list` to review these items.
For other items the planner compares the best bid (or lowest ask without a
bid) with the value of gems. It checks market quotes again before acting on
a marketable item and skips changed quotes until the next run.

**Playtime boosting** drives off `all.txt` (the whole library). Games the Steam
API reports playtime for are gated on the **actual** `playtime_forever`: those at
or above `playtime_target_minutes` are skipped, and ones still below are re-boosted
each run until they truly reach the target (they are *not* marked done on a single
pass). Games the API has no playtime for (free/demo/license apps) can't be verified,
so they are idled once and recorded in `playtime/done.txt` to resume. **Unknown**
games that fail to connect go to `playtime/skip.txt`; a **known** game that fails
is *not* buried in skip (a one-off connect glitch shouldn't lose it — the Steam
API stays its source of truth and re-checks it next run). A **blind run** (the
Steam API returned no owned games at all) persists neither `done.txt` nor
`skip.txt`: nothing can be verified, so nothing is buried. Use `--reset` to clear
`done.txt`, or `--retry-skips` to clear `skip.txt` and retry skipped games.

Session logs are written to `logs/` with timestamps (`YYYY-MM-DD_HH-MM-SS.log`).
Each script keeps its last 5 log files; older ones are deleted on start. A log
that grows past 20 MB continues in `YYYY-MM-DD_HH-MM-SS_part02.log` and so on,
and those parts count toward the five.

## Password storage

Steam credentials (if used for the CM login path) are stored securely in the
**Windows Credential Manager** via [keyring](https://github.com/jaraco/keyring) —
never in plain text on disk.

## Limitations

- Windows only (pywinauto requires Win32 API)
- Only processes games that have Steam achievements
- Steam must be running and logged in

## Disclaimer

> **For educational purposes only.**
> Using this tool may violate [Steam's Terms of Service](https://store.steampowered.com/subscriber_agreement/).
> Use at your own risk.

## License

MIT
