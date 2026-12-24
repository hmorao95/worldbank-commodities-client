# worldbank-commodities
*This project is independent and not affiliated with or endorsed by the World Bank.*
*It was built to make research data extraction from the World Bank less burdensome and more reproducible: every request is rate-limited and logged.*

[![PyPI](https://img.shields.io/pypi/v/worldbank-commodities.svg)](https://pypi.org/project/worldbank-commodities/)
[![Downloads](https://static.pepy.tech/badge/worldbank-commodities/month)](https://pepy.tech/projects/worldbank-commodities)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/worldbank-commodities-client)](https://github.com/hmorao95/worldbank-commodities-client/releases)
[![Docs](https://github.com/hmorao95/worldbank-commodities-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/worldbank-commodities-client/actions/workflows/docs.yml)
[![CI](https://github.com/hmorao95/worldbank-commodities-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/worldbank-commodities-client/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit)](https://github.com/pre-commit/pre-commit)
[![zizmor](https://img.shields.io/badge/%F0%9F%8C%88-zizmor-white?labelColor=white)](https://zizmor.sh/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A small, dependency-light Python wrapper around the World Bank "Pink Sheet"
(Commodity Markets) price data.

The World Bank publishes monthly and annual commodity price series (crude oil,
natural gas, coal, metals, fertilizers, and many agricultural products) as Excel
workbooks whose download URLs carry a hash that changes every month. This
wrapper handles that for you:

- Auto-discovers the current Monthly/Annual workbook URLs from the official
  [Commodity Markets page](https://www.worldbank.org/en/research/commodity-markets),
  so there are no hardcoded links that break every month.
- Parses the awkward multi-row-header sheets into tidy `pandas` DataFrames (long
  or wide), detecting the units row automatically.
- Keeps no copy on disk: a new client downloads the workbooks again, and one
  client keeps the sheets it has parsed in memory.
- Keeps to one request per second per host and retries transient failures
  (rate limiting, 5xx, dropped connections) with exponential backoff; see
  [Request limits](#request-limits).
- Exposes commodity metadata (name and unit) and filters by commodity name and
  date range.
- Cleans the World Bank's "not available" tokens (`…`, `..`) to `NaN`.

No API key required; the data is public.

Full documentation: <https://hmorao95.github.io/worldbank-commodities-client/>.

## Coverage

71 monthly series back to 1960, updated monthly. Groups include:

| Group | Examples |
|---|---|
| Energy | Crude oil (average/Brent/Dubai/WTI), coal, natural gas (US/Europe/LNG Japan) |
| Metals & precious | Aluminum, copper, iron ore, nickel, zinc, tin, lead, gold, silver, platinum |
| Fertilizers | Phosphate rock, DAP, TSP, urea, potassium chloride |
| Agriculture | Grains, vegetable oils & oilseeds, cocoa/coffee/tea, meat, sugar, cotton, rubber, timber |

Series flagged `**` by the World Bank have methodology/source breaks; see the
`Description` sheet in the source workbook.

## Quickstart

New to Python tooling? These four steps take you from nothing to a spreadsheet
of commodity prices. You need [git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/) (a fast Python package manager) installed.

Install uv if you do not have it:

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then:

```bash
# 1. Get the code
git clone https://github.com/hmorao95/worldbank-commodities-client.git
cd worldbank-commodities-client

# 2. Install it (uv creates a .venv and pulls dependencies; no manual Python setup)
uv sync

# 3. See what commodities are available
uv run worldbank-commodities list-commodities

# 4. Save every monthly price series to a CSV you can open in Excel
uv run worldbank-commodities to-csv prices.csv --freq monthly
```

A bare output filename is written into the repo's `outputs/` folder
automatically (so `prices.csv` becomes `outputs/prices.csv`). That folder's
contents are gitignored, so extracts stay out of version control. Pass a path
with a directory (e.g. `data/prices.csv` or an absolute path) to write
elsewhere.

From there, the same commands take options to narrow or reshape the data:

```bash
# Save to Excel instead of CSV
uv run worldbank-commodities to-excel prices.xlsx --freq monthly

# Just one commodity (case-insensitive, matches on any part of the name)
uv run worldbank-commodities to-csv brent.csv --freq monthly --commodities "Crude oil, Brent"

# A date range, one column per commodity (wide)
uv run worldbank-commodities to-csv oil.csv --freq monthly \
    --commodities "crude oil" --start 2000-01 --end 2024-12 --wide

# Annual, real (inflation-adjusted) prices instead of nominal monthly
uv run worldbank-commodities to-csv real.csv --freq annual_real

# Keep an existing file current: add only new and revised rows
uv run worldbank-commodities update-csv prices.csv --freq monthly

# See every command and flag
uv run worldbank-commodities --help
```

See [Reference](#reference) for the full list of commands and options.

That is it. `outputs/prices.csv` now holds one row per observation
(`date, mdates, commodity, price, unit`). `mdates` is a Stata-style monthly id
such as `1960m1`, handy for merging with Stata time series; it is added only for
the monthly frequency (in both long and wide output).

> Note: the `worldbank-commodities` command lives inside the project's `.venv`,
> which is why each command starts with `uv run`. If you skip `uv run` and get
> "command not found", that is the reason. To get a global command, see
> [Command line](#command-line) below.

To install the library into your own Python environment instead, use pip:

```bash
pip install worldbank-commodities
```

Requires Python 3.12 or newer (uv installs a suitable Python for you if needed).

## Usage from Python

Once installed you can call the library from your own scripts. Run these with
`uv run python your_script.py` (or `uv run python` for an interactive session).

`get_prices()` returns a [pandas](https://pandas.pydata.org/) DataFrame, the
standard table type for data work in Python.

```python
from worldbank_commodities import WorldBankCommodities

wb = WorldBankCommodities()

# All 71 commodities + their units
wb.list_commodities()

# Tidy long DataFrame: date, mdates, commodity, price, unit
wb.get_prices(freq="monthly")

# Just crude oil + European gas since 2000, wide (one column per commodity)
wb.get_prices(
    freq="monthly",
    commodities=["Crude oil, Brent", "Natural gas, Europe"],
    start="2000-01",
    wide=True,
)

# Annual nominal or real (deflated) prices
wb.get_prices(freq="annual")  # nominal
wb.get_prices(freq="annual_real")  # real

# One-liner to CSV or Excel
wb.to_csv("brent.csv", freq="monthly", commodities=["Crude oil, Brent"], wide=True)
wb.to_excel("brent.xlsx", freq="monthly", commodities=["Crude oil, Brent"], wide=True)

# Incremental update: only append observations newer than what's already saved.
# First run writes the full history; later runs just tack on the new month(s).
wb.update_csv("commodities_monthly.csv", freq="monthly")
```

What the options mean:

- `freq` picks the dataset: `"monthly"`, `"annual"` (nominal prices), or
  `"annual_real"` (inflation-adjusted prices).
- `commodities` filters by name. Matching is case-insensitive and matches on any
  part of the name, so `commodities=["crude oil"]` returns all four crude-oil
  series. Leave it out to get everything.
- `start` and `end` limit the date range, for example `start="2000-01"`. Both
  are inclusive and read as periods: a year, quarter or month `start` begins on
  the period's first day, and the same `end` covers the whole period, so
  `start="2000", end="2000"` is all twelve months of 2000 and `end="2000-Q2"`
  runs through June. A day (`"2000-06-15"`) is that day.
- `wide=False` (the default) gives one row per observation, which is easy to
  filter and plot. `wide=True` gives one column per commodity, which is handy
  for a side-by-side spreadsheet. Run `wb.list_commodities()` to see the exact
  names.

### Downloads and memory

Nothing is stored on disk: the workbooks are downloaded when a client first
needs them, and a new client (or a new CLI run) downloads them again. Within
one client, the workbook URLs and each parsed sheet are kept in memory, so
repeated calls for the same sheet (prices or indices, one frequency) do not
download again.

### Tidy output

The default long frame never changes. Pass `tidy=True` to `get_prices`,
`get_indices`, the `to_*` writers or `update_csv`/`new_observations` (CLI:
`--tidy`) for a standard long shape with exactly these columns:

| Column | Type | Content |
|---|---|---|
| `date` | `datetime64[ns]` | Period start (month → 1st, year → 1 Jan) |
| `commodity` | string | The workbook's series name (`index` for `get_indices`); the Pink Sheet has no codes |
| `value` | float64 | The observation |
| `unit` | string | From the workbook's units row (`2010=100` for indices, `%` with `change`); `<NA>` when blank |

Rows are sorted by the series name, then `date`; `mdates` is dropped. `tidy`
cannot be combined with `wide`.

```python
wb.get_prices(freq="monthly", commodities="crude oil", tidy=True)
```

### Polars

Pass `as_polars=True` (with or without `tidy`) to get a
[polars](https://pola.rs/) DataFrame; a wide frame's date index becomes a `date`
column. polars is an optional extra:

```bash
pip install "worldbank-commodities[polars]"
```

```python
wb.get_prices(freq="monthly", tidy=True, as_polars=True)
```

Type checkers see `pd.DataFrame` by default and `pl.DataFrame` when
`as_polars=True`.

### Parquet

`to_parquet()` (CLI: `to-parquet PATH`, or `get-prices --out file.parquet`)
writes any of the shapes:

```python
wb.to_parquet("prices.parquet", freq="monthly", tidy=True)
```

### Retries

The client retries transient failures, for both the landing-page scrape and the
workbook download: HTTP 429, 500, 502, 503 and 504, connection errors and
timeouts. It waits about 1s, 2s, 4s and 8s between attempts (jittered by up to
20%, at most 30s each), or the number of seconds in a `Retry-After` header on a
429 or 503 (honoured in full up to 120s; a longer one is not retried), for up
to five attempts in all. Other 4xx
answers fail at once. When the retries run out, the same `requests.HTTPError`
(or connection error) as before is raised. Each retry is logged at `WARNING` on the `worldbank_commodities` logger:

```text
Retrying GET https://thedocs.worldbank.org/.../CMO-Historical-Data-Monthly.xlsx in 2.0s (attempt 3/5): HTTP 503
```

`max_retries` (default 4) sets the number of retries; `0` turns them off. The
retries are done by the client itself, so they also apply to a `session` you
pass in; use `max_retries=0` if that session already retries on its own.

```python
wb = WorldBankCommodities(max_retries=2)  # three attempts at most
```

## Request limits

The World Bank publishes no request limit for these pages. Its
[terms and conditions](https://www.worldbank.org/ext/en/legal/terms-conditions)
(read 5 December 2026) forbid use that "exceeds reasonable request volume",
without a number. This client therefore sends at most one request per second
to each host (`www.worldbank.org` for the landing page,
`thedocs.worldbank.org` for the workbooks). The limit is `RATE_LIMIT`:

```python
from worldbank_commodities import RATE_LIMIT

RATE_LIMIT.describe()  # '1 request every 1 s (no published limit; ...)'
```

Every request waits its turn, retries included. All clients in one process share the budget for each host, across
threads. Separate processes are not coordinated, so two scripts running at
once can send twice as many requests.

To go slower, pass a lower rate. `None` (the default) or `0` means one request
per second; the throttle cannot be turned off. Asking for more raises
`RateLimitError` when the client is built:

```python
wb = WorldBankCommodities(requests_per_second=0.2)  # one request every 5s
WorldBankCommodities(requests_per_second=5)  # RateLimitError
```

A server's `Retry-After` on a 429 or 503 is waited out in full, up to 120s.
When the server asks for longer, the client does not retry early: it raises
the `requests.HTTPError` for that answer at once.

## Command line

The CLI is generated from the library with
[python-fire](https://github.com/google/python-fire): each method becomes a
subcommand and each parameter becomes a flag, so there is no separate set of
options to learn. Run `worldbank-commodities --help` to see them all.

Inside a uv project the console script lives in `.venv`, so call it with `uv run`
(or activate the venv first). `python -m worldbank_commodities` works too:

```bash
uv run worldbank-commodities list-commodities
```

To make the command available everywhere (outside this project, on your PATH),
install it as a uv tool once:

```bash
uv tool install .
worldbank-commodities list-commodities
```

The examples below use the bare command; prefix them with `uv run` if you have
not installed the tool globally.

```bash
# List every commodity and its unit
worldbank-commodities list-commodities

# Print a table to the terminal
worldbank-commodities get-prices --freq monthly

# Extract to a CSV
worldbank-commodities to-csv prices.csv --freq monthly

# Extract to an Excel workbook
worldbank-commodities to-excel prices.xlsx --freq monthly

# Filtered by one commodity (quote the name so the shell keeps it together)
worldbank-commodities get-prices --freq monthly \
    --commodities "Crude oil, Brent" --start 2010-01 --wide --out brent.csv

# Several commodities: pass a list. On Windows cmd wrap it in double quotes
# and use single quotes inside: --commodities "['Crude oil, Brent', 'Gold']"
worldbank-commodities get-prices --freq monthly \
    --commodities "['Crude oil, Brent', 'Natural gas, Europe']" --wide

# Incremental: add new and revised rows to an existing long CSV
worldbank-commodities update-csv commodities_monthly.csv --freq monthly

# Show what is missing from a CSV without writing it
worldbank-commodities new-observations commodities_monthly.csv --freq monthly

# Aggregate price indices (Energy, Agriculture, Metals, ...; base 2010=100)
worldbank-commodities get-indices --freq monthly --indices energy

# Full series definitions from the workbook's Description sheet
worldbank-commodities describe
```

## Reference

Run `worldbank-commodities --help`, or `worldbank-commodities <command> --help`
for a single command, to see this from the CLI.

### CLI commands

| Command | Positional | Options |
|---|---|---|
| `list-commodities` | (none) | `--freq` |
| `list-indices` | (none) | `--freq` |
| `describe` | (none) | `--freq` |
| `get-prices` | (none) | `--freq --commodities --start --end --wide --change --out --tidy` |
| `get-indices` | (none) | `--freq --indices --start --end --wide --change --out --tidy` |
| `to-csv` | `PATH` | `--freq --commodities --start --end --wide --change --tidy` |
| `to-excel` | `PATH` | `--freq --commodities --start --end --wide --change --tidy` |
| `to-parquet` | `PATH` | `--freq --commodities --start --end --wide --change --tidy` |
| `to-json` | `PATH` | `--freq --commodities --start --end --wide --change --tidy` |
| `update-csv` | `PATH` | `--freq --commodities --start --end --tidy` |
| `new-observations` | `EXISTING` | `--freq --commodities --start --end --include-revisions --tidy` |

For `get-prices`, `--out` picks the format by extension (`.xlsx`/`.xls` Excel,
`.parquet` Parquet, `.json` JSON, otherwise CSV); without `--out` it prints a
table. A bare output filename (no directory) is written into the `outputs/`
folder; pass a path with a directory to write elsewhere.

### Options

| Option | Values | Meaning |
|---|---|---|
| `--freq` | `monthly` (default), `annual`, `annual_real` | Dataset: nominal monthly, nominal annual, or real (deflated) annual. |
| `--commodities` | name or list of names | Case-insensitive filter: a full series name keeps just that series, any other term matches as a substring. Omit for all. A single name is a plain string, commas included (`"Coffee, Arabica"` is one name); several use a list (see Windows quoting above). |
| `--start`, `--end` | e.g. `2000-01`, `2000`, `2000-Q2` | Inclusive date bounds; a year, quarter or month `--end` covers the whole period. |
| `--wide` | flag | One column per commodity indexed by date (plus a leading `mdates` column for monthly). Default is long: one row per observation. |
| `--change` | `mom`, `yoy` | Return percentage changes instead of levels: month-over-month, or year-over-year (12 months for monthly, 1 step for annual). |
| `--tidy` | flag | Use the [tidy shape](#tidy-output) (`date`, series name, `value`, `unit`). |
| `--include-revisions` | flag (default on) | For `new-observations`: also return values the World Bank has since revised, not only unseen rows. |
| `--log-level` | `debug`, `info`, `warning`, `error` | Console log threshold (default `warning`); log lines go to stderr. Works with any command. |
| `--log-file` | path | Append a full DEBUG log with timestamps (a bare name goes to `outputs/`). Works with any command. |

### Python API

```python
WorldBankCommodities(
    timeout=60.0,
    session=None,
    max_retries=4,
    requests_per_second=None,  # one request per second per host; slower allowed
)
```

| Method | Returns |
|---|---|
| `list_commodities(freq="monthly")` | DataFrame of `commodity`, `unit` |
| `list_indices(freq="monthly")` | DataFrame of index names |
| `describe(freq="monthly")` | Definitions: `group`, `commodity`, `description` |
| `get_prices(freq="monthly", commodities=None, start=None, end=None, wide=False, change=None, *, tidy=False, as_polars=False)` | Long, wide or tidy DataFrame (polars with `as_polars=True`) |
| `get_indices(freq="monthly", indices=None, start=None, end=None, wide=False, change=None, *, tidy=False, as_polars=False)` | Aggregate price indices (base 2010=100) |
| `to_csv(path, **kwargs)` | Writes CSV; returns the `Path` |
| `to_excel(path, **kwargs)` | Writes `.xlsx`; returns the `Path` |
| `to_parquet(path, **kwargs)` | Writes `.parquet`; returns the `Path` |
| `to_json(path, **kwargs)` | Writes JSON records; returns the `Path` |
| `update_csv(path, freq="monthly", commodities=None, start=None, end=None, *, tidy=False)` | Upserts the CSV; returns the added/revised rows |
| `new_observations(existing, freq="monthly", commodities=None, start=None, end=None, include_revisions=True, tidy=False)` | Rows missing from `existing` (DataFrame or CSV path) |

The `to_*` writers forward `**kwargs` to `get_prices` (`freq`, `commodities`,
`start`, `end`, `wide`, `change`, `tidy`). The long output columns are `[date, commodity,
price, unit]`, plus `mdates` for the monthly frequency. With `change="mom"` or
`"yoy"` the values are percentage changes and the unit is `%`.

A period without a price has no row. That includes prices the workbook holds as
0: the World Bank has published some missing prices that way (Thai 25% rice,
March to June 2008, in the December 2026 edition). Index values are kept as they
are.

## Incremental updates

`update_csv()` (CLI: `update-csv`) keeps a long-format CSV current without
rewriting the whole file each run:

- First run (file missing) writes the full extract.
- Later runs read what's already saved and upsert on `(commodity, date)`: they
  append new observations and overwrite any values the World Bank has since
  revised. That covers newer months for commodities already present and
  commodities that were not extracted before.
- If nothing changed, the file is left untouched and an empty frame is returned.

```python
new_rows = wb.update_csv("commodities_monthly.csv", freq="monthly")
print(f"added {len(new_rows)} observations")
```

This works on the tidy long format (`[date, commodity, price, unit]`); wide CSVs
are not supported for incremental merging.

With `tidy=True` the file is kept in the [tidy shape](#tidy-output) (same
`(commodity, date)` key); use the same setting on every run. Keys are
compared as text, so the CSV round-trip never makes stored rows look new.

Files written by version 0.11.1 or earlier can hold missing prices as 0.
`update_csv()` keeps stored rows, so it logs a warning instead of removing them.
Delete them once (the column is `value` in a tidy file):

```python
import pandas as pd

prices = pd.read_csv("commodities_monthly.csv", dtype=str)
prices = prices[pd.to_numeric(prices["price"]) != 0]
prices.to_csv("commodities_monthly.csv", index=False)
```

### Just the delta, in memory

If you keep your data somewhere other than a CSV, `new_observations()` is the
file-free building block. Give it what you already have (a long DataFrame or a
long-CSV path) and it returns only the rows you are missing: newer dates for
commodities you track, plus every row of commodities you have never extracted.

```python
have = my_store.load()  # any long DataFrame with [date, commodity, price]
missing = wb.new_observations(have, freq="monthly")
my_store.append(missing)

# Strictly-new rows only (ignore World Bank back-revisions):
missing = wb.new_observations(have, freq="monthly", include_revisions=False)
```

It handles the cases you would expect:

```python
full = wb.get_prices("monthly")

# Already have everything -> nothing to fetch
wb.new_observations(full, freq="monthly")  # empty

# Missing the latest months -> only those rows come back
wb.new_observations(full.iloc[:-100], freq="monthly")

# A commodity never extracted -> its whole history is returned
wb.new_observations(full[full["commodity"] != "Gold"], freq="monthly")

# Accepts a CSV path too, not just a DataFrame
wb.new_observations("commodities_monthly.csv", freq="monthly")
```

## Logging

The library logs to the `worldbank_commodities` logger and stays silent until
you attach a handler. The landing-page scrape and each workbook download (URL,
HTTP status, timing) go out at `DEBUG`; one
summary line per download, parsed sheet, export or incremental update goes out
at `INFO`. The World Bank files need no key, so there is nothing to redact.

```python
import logging

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("worldbank_commodities").setLevel(logging.INFO)
```

On the command line, two flags work with any command (before or after it):

```bash
# Colored log lines on stderr; stdout keeps only the command's output
worldbank-commodities get-prices --commodities "Crude oil, Brent" --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
worldbank-commodities update-csv prices.csv --freq monthly --log-file wb.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the short error is printed as before
and the full traceback goes to the log (visible with `--log-level debug`, always
kept in `--log-file`).

## Layout

<!-- docs-layout-start -->

The package does not depend on wrapkit but follows the [layout of the
wrapkit-based wrappers](https://github.com/hmorao95/wrapkit#wrapper-layout):
`client.py` is the only module that makes HTTP requests and `cli.py` holds the
command line and its entry point `worldbank_commodities.cli:cli`.

```text
src/worldbank_commodities/
  __init__.py         Public package interface for `worldbank_commodities`.
  __main__.py         Module entry point enabling
                      `python -m worldbank_commodities`.
  cli.py              Command-line interface: the `worldbank-commodities`
                      console script.
  client.py           The Pink Sheet client: `WorldBankCommodities`.
  exceptions.py       Exceptions raised by `worldbank_commodities`.
  frames.py           Reshaping helpers for the parsed Pink Sheet frames.
  models.py           Value types: `RateLimit` and `Commodity`.
tests/
  conftest.py         Shared fixtures: no real throttle waits, a fresh package
                      logger, and a client on the synthetic workbook.
  helpers.py          Shared test helpers: a synthetic Pink Sheet workbook and
                      a fake response.
  test_cli.py         Tests for `worldbank_commodities.cli`, the command-line
                      interface.
  test_client.py      Tests for `worldbank_commodities.client`: URL discovery,
                      parsing, the public API, incremental updates, downloads
                      and logging.
  test_frames.py      Tests for `worldbank_commodities.frames`: period bounds,
                      names, tidy shape and numbers.
  test_init.py        Tests for the package interface: exports and version.
  test_main.py        Tests for `python -m worldbank_commodities` and the
                      console-script entry point.
  test_models.py      Tests for `worldbank_commodities.models`.
  test_rate_limit.py  Tests for the request limit of `WorldBankCommodities`.
  test_retries.py     Tests for the retry policy of `WorldBankCommodities`.
  test_user_agent.py  Tests for the User-Agent that `WorldBankCommodities`
                      sends.
docs/                 Sphinx site.
```

<!-- docs-layout-end -->

## Development

Managed with [uv](https://docs.astral.sh/uv/). The package lives under a `src/`
layout (`src/worldbank_commodities/`) and tests under `tests/`.

```bash
uv sync                     # create .venv and install deps (dev + typing groups)
uv run ruff check .         # lint
uv run ruff format .        # format
uv run mypy                 # strict type checking
uv run pytest               # tests + coverage (network-mocked, no downloads)
```

Full quality gate (mirrors CI):

```bash
uv run ruff check . && uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests   # docstring coverage >= 95%
uv run mypy
uv run pytest
```

[pre-commit](https://pre-commit.com/) runs ruff, codespell, and mypy on every
commit:

```bash
uvx pre-commit install       # one-time, enables the git hook
uvx pre-commit run --all-files
```

CI (`.github/workflows/ci.yml`) runs the same gate on every push and pull
request.

### Build and publish

Build the sdist and wheel with uv:

```bash
uv build
```

Publishing a GitHub release triggers `.github/workflows/publish.yml`, which runs
`uv build` and `uv publish` to PyPI using Trusted Publishing, so no API token is
stored in the repo. To publish by hand instead, run `uv publish` with your own
credentials.

In a clone, `uv sync` uses Python 3.12, set in `.python-version` (uv downloads
it if needed).

## Changelog

See [CHANGELOG.md](CHANGELOG.md) (Keep a Changelog format) or the
[GitHub releases](https://github.com/hmorao95/worldbank-commodities-client/releases)
for per-version notes.

## Citation

If you use this wrapper in your work, please cite it (see
[CITATION.cff](CITATION.cff); GitHub renders a "Cite this repository" button):

> Morão, H. (2026). *worldbank-commodities* (v0.11.2) [Software].
> https://pypi.org/project/worldbank-commodities/

Please also credit the underlying data source, the World Bank Commodity Price
Data (The Pink Sheet).

## Data and terms

The MIT License covers this code only, not the data.

Data: The World Bank, Commodity Price Data (The Pink Sheet),
<https://www.worldbank.org/en/research/commodity-markets>. That page links the
data to the World Bank's
[CC BY 4.0](https://datacatalog.worldbank.org/public-licenses#cc-by) licence
(read 5 December 2026).

- Credit it in the form of the World Bank's
  [Terms of Use for Datasets](https://www.worldbank.org/en/about/legal/terms-of-use-for-datasets):
  "The World Bank: World Bank Commodity Price Data (The Pink Sheet)", adding
  the series' original source where known.
- Indicate any changes you made.
- Do not suggest that the World Bank endorses your use.
- The workbook's `Description` sheet names the source of each series. Where
  that is another provider, its own terms may also apply.

This wrapper is not affiliated with or endorsed by the World Bank.
