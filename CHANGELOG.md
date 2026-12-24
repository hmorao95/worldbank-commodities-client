# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.11.2] - 2026-12-24

### Fixed

- A price the workbook holds as 0 is now treated as missing, on the monthly and
  both annual price sheets. The December 2026 edition has 0 for Thai 25% rice in
  March to June 2008, where other editions have the missing mark.
  `get_prices`, the `to_*` writers and `update_csv` returned them as prices of
  0, and `change` gave falls of 100% and infinite rises. Index sheets are
  unchanged. A CSV that already holds such zeros keeps them, and `update_csv`
  now logs a warning about it: delete the rows with a price of 0 (see
  "Incremental updates" in the README).
- `describe` no longer returns the notes below the definitions (such as
  "denotes forecast series" or "Beef, replacement series from January 2024") as
  series in the Precious Metals group: 26 of 107 rows in the December 2026
  edition.

### Changed

- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".

## [0.11.1] - 2026-12-14

### Security

- Excel exports no longer turn downloaded text into live formulas. A value,
  column name or index name starting with `=` (such as
  `=HYPERLINK("http://...")`) was stored as a formula that ran when the
  workbook was opened; it is now stored as plain text. This covers
  `WorldBankCommodities.to_excel` and every Excel file the CLI writes
  (`to-excel`, and `get-prices` / `get-indices` with an `.xlsx` `--out`).
  Excel files are now always written with openpyxl, even when xlsxwriter is
  installed; the sheet names, the date index of wide output and the plain
  calendar dates are unchanged.

## [0.11.0] - 2026-12-12

### Changed

- Renamed the GitHub repository from `worldbank-commodities-api` to
  `worldbank-commodities-client`, the naming the other wrappers use. The
  project URLs, citation metadata, badges, clone instructions, docs links and
  changelog links point to the new name, and the documentation moves to
  <https://hmorao95.github.io/worldbank-commodities-client/>. The
  distribution name (`pip install worldbank-commodities`), the import name
  (`worldbank_commodities`) and the CLI command are unchanged.
- The documentation moved from Read the Docs to GitHub Pages, at
  <https://hmorao95.github.io/worldbank-commodities-client/>, and from MkDocs to
  Sphinx with the PyData theme and MyST Markdown, like the other wrappers. A
  Docs workflow builds the site with warnings as errors on every push and
  pull request and publishes it from `main`; the docs build left the CI
  workflow and the `docs` dependency group replaces `docs/requirements.txt`.
  The API reference now also covers `frames` and `cli`, and the site gains a
  Layout page, taken from the new Layout section of the README. The package
  metadata links the documentation.
- Code moved to the standard wrapper layout: `core.py` is split into
  `cli.py` (the command line), `client.py` (`WorldBankCommodities`,
  `RATE_LIMIT`, the throttle and retries), `exceptions.py`
  (`RateLimitError`), `models.py` (`RateLimit`, `Commodity`) and `frames.py`
  (reshaping helpers), and `__version__` is now defined in
  `worldbank_commodities`. The console script now targets
  `worldbank_commodities.cli:cli`; the command, its subcommands and options
  are unchanged. Public imports from `worldbank_commodities` are unchanged.
- Contributor tooling: the pre-commit hooks are pinned to commit SHAs and
  now also validate `pyproject.toml`, check that `uv.lock` is current and
  lint the GitHub workflows (zizmor, actionlint, check-github-workflows);
  the mypy hook runs `uv run mypy`, at the locked version.
  `.gitattributes` and `.editorconfig` set line endings and whitespace, a
  pull-request template was added, and `CLAUDE.md` now only points to
  `AGENTS.md`.

### Removed

- The `worldbank_commodities.core` module, whose code moved to the modules
  listed above. It was never documented; import from `worldbank_commodities`
  instead.
- The Codecov upload and badge. The repository never had an upload token, so
  every upload was refused and the badge only ever showed "unknown". Coverage
  is still enforced by `uv run pytest`, which fails below 93%
  (`fail_under` in `[tool.coverage.report]`).

### Security

- The GitHub Actions in the workflows are pinned to commit SHAs, checkouts
  no longer keep the job's token, workflows default to read-only permissions
  (only the jobs that need more get it), and Dependabot waits seven days
  after a release before proposing it.

## [0.10.0] - 2026-12-05

### Removed

- **Breaking:** the on-disk workbook cache is gone. The `cache_dir` and
  `cache_ttl_hours` arguments of `WorldBankCommodities`, its `cache_dir` and
  `cache_ttl_seconds` attributes and the `DEFAULT_CACHE_DIR` constant (also
  from `worldbank_commodities.__all__`) are removed, and the CLI no longer
  caches. Every new client, and every CLI run, now downloads the workbooks
  from the World Bank; one client still keeps the URLs and the sheets it has
  parsed in memory, but no workbook bytes, so a client reading the monthly
  prices and then the monthly indices downloads the monthly workbook twice.
  The request limit (one request per second per host) still applies to every
  request. The package no longer writes World Bank data to disk on its own;
  `to_csv`, `update_csv` and the other exports are unchanged. Old cache
  files in `~/.cache/worldbank_commodities` are no longer read and can be
  deleted by hand.

### Added

- The client now keeps to a stated request limit, `RATE_LIMIT`: at most one
  request per second to each host (`www.worldbank.org`, `thedocs.worldbank.org`),
  every retry included. The World Bank publishes no number; its terms forbid
  exceeding "reasonable request volume", so the rate is the client's choice.
  All clients in one process share the budget for each host, across threads. The README has a new "Request limits" section.
- `requests_per_second` argument of `WorldBankCommodities` (default `None`,
  one request per second). A slower rate is allowed; a faster one raises the
  new `RateLimitError` (a `ValueError`). `RATE_LIMIT`, `RateLimit` and
  `RateLimitError` are exported. The package still has no dependency on
  `wrapkit`, so it stays installable from PyPI.

### Changed

- **Breaking:** Python 3.12 is now the minimum supported version (3.10
  reached end of life in October 2026); 3.10 and 3.11 users keep the last
  release that supports them.
- Lock refreshed for the 3.12 floor (packages needed only on 3.10 and 3.11
  drop out).
- README: the licence section is now "Data and terms". It says the MIT
  License covers the code only, not the data, and gives the provider's
  terms (read 5 December 2026), the credit wording and the restrictions
  that matter.
- Requests used to go out unthrottled; consecutive requests to the same host
  are now at least one second apart.
- A numeric `Retry-After` on a 429 or 503 is honoured in full up to 120s
  (it was cut to 30s). A longer one is not retried early: the answer is
  raised as a `requests.HTTPError` at once, with a WARNING line.

## [0.9.3] - 2026-12-01

### Fixed

- The browser-like User-Agent was never sent: a `requests.Session` already
  carries `python-requests/x.y.z`, so setting it only when absent did
  nothing. It now replaces that default (and fills in a missing header); a
  User-Agent set on a session you pass in is still kept.
- The name filter of `get_prices` and `get_indices` (and every command that
  takes `commodities`) matched on a substring even when you gave a full
  name, so `commodities="Tin"` also returned Platinum and
  `indices="Energy"` also returned Non-energy. A term equal to a series
  name (ignoring case) now keeps just that series; any other term still
  matches as a substring, so `"crude oil"` keeps all four crude-oil series.
- A bare `--wide`, `--tidy` or `--include-revisions` on the command line
  swallowed the next argument: `get-prices --wide annual` took `annual` as
  the value of `--wide` and returned monthly data, and
  `to-csv --wide prices.csv` lost the path. Every boolean flag is now
  pinned to `True` when given bare, wherever it appears.
- `--commodities "Coffee, Arabica"` (or `--indices`) was split at the comma
  into two names that matched nothing. A single name is now kept as typed,
  commas included. To pass several names, use a list as documented, such
  as `--commodities "['Coffee, Arabica', 'Tin']"`; a comma outside a list
  is part of the name, not a separator.
- On Windows, a clone whose path has non-ASCII characters (such as
  `C:\Users\João\...`) left `worldbank_commodities` unimportable when `uv sync`
  built the environment on Python 3.10 or 3.11, which read the editable
  install's `.pth` file in the ANSI code page. The development environment now
  defaults to Python 3.12 (`.python-version`), which reads it as UTF-8. CI
  still runs the checks on 3.10. The README gives workarounds for 3.10 and
  3.11.
- The CLI now prints a one-line `Error: ...` and exits with code 1 for a
  missing output directory (`OSError`), a network failure
  (`requests` errors) or an argument of the wrong type (`TypeError`),
  instead of a Python traceback. Only `ValueError` and `RuntimeError` were
  handled this way before.

## [0.9.2] - 2026-11-04

### Fixed

- `change="mom"` and `change="yoy"` no longer compare across gaps in a series.
  The change was taken against the previous row after missing prices had been
  dropped, so after a gap it used the wrong period: Sawnwood, Cameroon showed
  an annual change of +126% for 1980, against 1970. Each change is now taken
  against the period one month (monthly `mom`) or one year (`yoy`, and all
  annual changes) earlier, and a period whose prior is missing gets no change,
  like the first period of a series. Series without gaps are unaffected.

## [0.9.1] - 2026-11-04

### Changed

- `pre-commit` is no longer a dev dependency: run the hooks with
  `uvx pre-commit` (for example `uvx pre-commit install`). This drops
  `virtualenv` and `filelock` from `uv.lock`; filelock has no patched release
  for Python 3.10.
- `.gitignore` now also ignores LaTeX build files (`*.aux`, `*.log`,
  `*.synctex.gz`, `*.fdb_latexmk` and the like) and Jupyter checkpoints
  (`.ipynb_checkpoints/`). No change to the package.

## [0.9.0] - 2026-11-01

### Added

- Retries with exponential backoff, for the landing-page scrape and the
  workbook download: HTTP 429, 500, 502, 503 and 504, connection errors and
  timeouts are retried after about 1s, 2s, 4s and 8s (jittered, capped at 30s; a
  numeric `Retry-After` on 429/503 is honoured, also capped), for up to five
  attempts. Other 4xx answers are never retried, and exhausted retries raise the
  same `requests.HTTPError` (or connection error) as before. New `max_retries`
  argument on `WorldBankCommodities` (default 4; 0 disables). Each retry is
  logged at WARNING on the `worldbank_commodities` logger, and only successful
  downloads are cached.
- Opt-in tidy output: `get_prices(..., tidy=True)` and
  `get_indices(..., tidy=True)` (also through the `to_*` writers,
  `update_csv`/`new_observations` and `--tidy` on the CLI's data commands)
  return exactly `date`, the series name (`commodity` / `index`), `value`
  (float64) and `unit` (from the workbook header, `%` with `change`, `<NA>` when
  blank), sorted by name then date. The default output is unchanged.
- Opt-in polars output: `as_polars=True` on `get_prices`/`get_indices` returns a
  `polars.DataFrame`, with `@overload`ed return types. polars is an optional
  extra: `pip install "worldbank-commodities[polars]"`.

- Logging: the library now logs to the `worldbank_commodities` logger (silent by
  default via a `NullHandler`). The landing-page scrape and workbook downloads
  (URL, status, timing) and cache hits and expiries are logged at DEBUG; a
  summary per download, parsed sheet, export and incremental update at INFO.
- CLI flags `--log-level` (colored console output on stderr, via `colorlog`) and
  `--log-file` (appends a full DEBUG log with timestamps), accepted with any
  command. On a failed command the traceback goes to the log.

### Changed

- **Behaviour change:** `cache_dir=None` now disables the on-disk cache (it
  used to mean the default `~/.cache/worldbank_commodities` directory); omit the argument or
  pass the new `DEFAULT_CACHE_DIR` (exported from `worldbank_commodities`) for the default.
  `""` still disables the cache, and calling `WorldBankCommodities()` with no argument, as
  the CLI does, still caches in `~/.cache/worldbank_commodities`, now resolved when the client
  is built rather than at import.
- Renamed the GitHub repository from `worldbank-commodities` to
  `worldbank-commodities-api`; the project URLs, citation metadata, CI badge,
  clone instructions and changelog links now point to the new name. The
  distribution name is unchanged (`pip install worldbank-commodities` still
  works), as are the import name (`worldbank_commodities`) and the CLI command
  (`worldbank-commodities`). GitHub redirects the old URLs.
- CI fails when test coverage drops below 93%: `fail_under = 93` in
  `[tool.coverage.report]`, which `uv run pytest` enforces (coverage was
  95.96% when the threshold was set).

### Fixed

- A year or quarter `end` now covers the whole period, as a bound is a period
  and both bounds are inclusive. **Behaviour change:** monthly data with
  `end="2005"` (or CLI `--end 2005`) used to stop at January 2005, because the
  bound was read as 2005-01-01; it now runs through December 2005.
  `end="2005-Q2"` used to stop at April and now runs through June. Month and
  day ends, and all `start` bounds, are unchanged.

- `update_csv`/`new_observations` read a stored CSV as text and compare the
  `(commodity, date)` keys as strings, so dtype changes from the CSV round-trip
  cannot make stored rows look new.

- CLI date bounds given as a bare year (`--start 1990`, `--end 2024`) now
  filter by that year. Python Fire passes such values as ints, which
  `pandas.to_datetime` read as nanoseconds since 1970, so the filter kept every
  row. Every CLI command now hands `--start`/`--end` on as text, and the
  library also converts its bounds with `str()` before parsing.

## [0.8.2] - 2026-09-13

### Added

- Documentation site built with MkDocs Material + mkdocstrings and hosted on
  [Read the Docs](https://worldbank-commodities.readthedocs.io/): a home page,
  a usage guide, and an API reference generated from the docstrings. CI builds
  the docs with `--strict` on every run.

## [0.8.1] - 2026-08-01

### Changed

- Internal cleanup: removed the `scripts/` and `examples/` folders. The version
  check moved into a pytest test (plus an inline release-tag check in CI), and
  the incremental-extraction walkthrough moved into the README. No functional or
  API changes.

## [0.8.0] - 2026-08-01

### Added

- CLI write commands (`to-csv`, `to-excel`, `to-parquet`, `to-json`,
  `update-csv`, and `get-prices`/`get-indices --out`) now default a bare output
  filename into the `outputs/` folder; paths that include a directory are left
  unchanged ([#19](https://github.com/hmorao95/worldbank-commodities-client/issues/19)).

## [0.7.1] - 2026-08-01

### Changed

- Stricter internal linting: enabled the ruff `PT` (flake8-pytest-style), `T10`
  (flake8-debugger) and `DOC` (pydoclint) rule groups. Documentation-only; no
  functional or API changes.

## [0.7.0] - 2026-08-01

### Added

- `get_indices()` (CLI `get-indices`) and `list_indices()` (CLI `list-indices`)
  expose the workbook's aggregate price indices (Total Index, Energy,
  Non-energy, Agriculture, Metals, Fertilizers, Precious Metals, ...; base
  2010=100), parsed from the hierarchical index-sheet header
  ([#14](https://github.com/hmorao95/worldbank-commodities-client/issues/14)).
- `describe()` (CLI `describe`) returns the workbook's Description sheet as a
  tidy `[group, commodity, description]` table
  ([#14](https://github.com/hmorao95/worldbank-commodities-client/issues/14)).

## [0.6.0] - 2026-08-01

### Added

- Parquet and JSON export: `to_parquet()` / `to_json()` methods and the CLI
  `to-parquet` / `to-json` commands. `get-prices --out` now also routes
  `.parquet` and `.json` by extension
  ([#13](https://github.com/hmorao95/worldbank-commodities-client/issues/13)).
- `get_prices(change=...)` (`--change`) returns percentage changes: `"mom"`
  (period-over-period) or `"yoy"` (year-over-year)
  ([#13](https://github.com/hmorao95/worldbank-commodities-client/issues/13)).

## [0.5.0] - 2026-08-01

### Added

- Wide output now includes a leading `mdates` column (monthly frequency only),
  so wide CSV/Excel extracts also carry the Stata monthly id
  ([#11](https://github.com/hmorao95/worldbank-commodities-client/issues/11)).

## [0.4.1] - 2026-08-01

### Fixed

- `mdates` is now added only for the monthly frequency. On annual data it was a
  misleading `<year>m1` for every row; annual output omits the column
  ([#9](https://github.com/hmorao95/worldbank-commodities-client/issues/9)).
- CLI `get-prices --out` routes by file extension, so `--out data.xlsx` writes a
  real Excel workbook instead of CSV content under an `.xlsx` name
  ([#9](https://github.com/hmorao95/worldbank-commodities-client/issues/9)).

## [0.4.0] - 2026-08-01

### Added

- Long output now includes an `mdates` column, a Stata-style monthly id such as
  `1960m1` (lowercase `m`, no zero-padding), for merging with Stata series
  ([#7](https://github.com/hmorao95/worldbank-commodities-client/issues/7)).

### Fixed

- `to_excel` writes dates without a time component, so Excel shows `1960-01-01`
  rather than `1960-01-01 00:00:00`
  ([#7](https://github.com/hmorao95/worldbank-commodities-client/issues/7)).

## [0.3.0] - 2026-08-01

### Added

- `to_excel()` and the CLI `to-excel` subcommand write prices to an Excel
  (`.xlsx`) workbook, mirroring `to_csv`
  ([#3](https://github.com/hmorao95/worldbank-commodities-client/issues/3)).

## [0.2.1] - 2026-08-01

### Fixed

- `get_prices` now accepts a single commodity name as a plain string. Previously
  a string filter was iterated character-by-character and matched essentially
  every commodity; a non-matching string now raises `ValueError` as expected
  ([#1](https://github.com/hmorao95/worldbank-commodities-client/issues/1)).
- The CLI prints a concise `Error: ...` line and exits 1 for expected errors
  (unknown commodity or frequency, changed page layout, malformed CSV) instead
  of dumping a full Python traceback.

## [0.2.0] - 2026-08-01

### Changed

- The command-line interface is now generated from the library with
  [python-fire](https://github.com/google/python-fire): each operation is a
  subcommand (`list-commodities`, `get-prices`, `to-csv`, `update-csv`,
  `new-observations`) with flags derived from the method signatures, replacing
  the hand-written argparse flags. **Breaking**: `--list`, `--out`, `--update`
  and the other old flags are gone; see the README for the new syntax.

### Fixed

- Removed the fixed mypy `python_version = "3.10"` so recent numpy/pandas stubs
  that use PEP 695 `type` syntax type-check on Python 3.12+.

### Documentation

- Rewrote module, class, method and inline docstrings/comments in a fuller,
  fully-explained style (typed Args/Returns/Raises and per-step commentary).

## [0.1.0] - 2026-08-01

### Added

- `WorldBankCommodities` client for the World Bank "Pink Sheet" (Commodity
  Markets) price data, with automatic discovery of the current monthly/annual
  workbook URLs (which carry a monthly-changing hash).
- `get_prices()` — tidy long or wide DataFrames, with case-insensitive
  substring filtering by commodity and inclusive `start`/`end` date bounds.
- `list_commodities()` — catalog of the 71 available series and their units.
- `to_csv()` — one-liner extract to a CSV file.
- `update_csv()` — incremental updates that upsert on `(commodity, date)`,
  appending new observations and overwriting values the World Bank later
  revises.
- `new_observations()` — file-free incremental helper: given an already-extracted
  long DataFrame (or long-CSV path), returns only the rows you are missing
  (newer dates and never-seen commodities), with an `include_revisions` toggle.
  It is the shared building block behind `update_csv()`.
- `examples/incremental.py` — runnable, inline-commented walkthrough of the
  incremental extraction scenarios.
- On-disk caching of the downloaded workbooks (24 h TTL) plus in-process
  memoisation.
- Command-line interface (`worldbank-commodities` / `python -m
  worldbank_commodities`) with `--list`, `--freq`, `--commodity`, `--start`,
  `--end`, `--wide`, `--out`, `--update` and `--no-cache`.
- `src/` package layout, `py.typed` marker, and a network-mocked pytest suite
  (38 tests, 96% coverage).
- Tooling: uv project config, strict ruff lint/format, mypy `--strict`,
  deptry, interrogate (docstring coverage), codespell, pre-commit hooks, and a
  GitHub Actions CI workflow.

### Fixed

- `update_csv` now detects and applies World Bank **revisions** to
  already-stored months instead of only appending strictly-newer rows.
- `get_prices(wide=True)` uses `pivot` so a duplicate `(date, commodity)` key
  raises loudly instead of being silently averaged.
- `discover_urls` selects workbook links deterministically (prefers the
  `Historical` workbook) rather than relying on set iteration order.
- `update_csv` validates that the target file is in the long format and raises
  a clear error for wide CSVs.

[Unreleased]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.11.2...HEAD
[0.11.2]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.11.1...v0.11.2
[0.11.1]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.11.0...v0.11.1
[0.11.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.9.3...v0.10.0
[0.9.3]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.9.2...v0.9.3
[0.9.2]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.8.2...v0.9.0
[0.8.2]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/hmorao95/worldbank-commodities-client/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/hmorao95/worldbank-commodities-client/releases/tag/v0.1.0
