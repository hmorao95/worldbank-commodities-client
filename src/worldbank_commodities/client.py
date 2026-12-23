"""
This module holds the Pink Sheet client: :class:`WorldBankCommodities`.

This module wraps the World Bank Commodity Markets ("Pink Sheet") datasets, which
are published as Excel workbooks rather than a queryable API. The World Bank
distributes monthly and annual price series for crude oil, natural gas, coal,
metals, precious metals, fertilizers and a broad range of agricultural products,
but the download URLs embed a hash that changes every month, and the worksheets
carry several title rows plus a two-row (name and unit) header. This module
hides all of that behind a small, typed client. It is the only module that
makes HTTP requests.

Concretely, :class:`WorldBankCommodities`:

  * scrapes the official Commodity Markets page for the *current* workbook URLs
    (using ``requests``) instead of relying on hardcoded links that expire,
  * downloads the workbooks and parses their awkward multi-row headers into tidy
    ``pandas`` DataFrames, in either long or wide shape,
  * keeps parsed frames in memory for the life of the client (nothing is
    stored on disk; a new client downloads the workbooks again),
  * exposes commodity metadata, name/date filtering, CSV export, and incremental
    "only fetch what changed" helpers.

The module also holds the request limit (:data:`RATE_LIMIT`), the per-host
throttle every client shares, and the retry policy.

Data source (public, no API key required):
    https://www.worldbank.org/en/research/commodity-markets

Example:
    >>> from worldbank_commodities import WorldBankCommodities
    >>> wb = WorldBankCommodities()
    >>> wb.list_commodities()  # names + units
    >>> wb.get_prices(freq="monthly")  # tidy long DataFrame
    >>> wb.get_prices(  # wide, filtered
    ...     freq="monthly",
    ...     commodities=["Crude oil, Brent", "Natural gas, Europe"],
    ...     start="2000-01",
    ...     wide=True,
    ... )
    >>> wb.to_csv("commodities_monthly.csv", freq="monthly")
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For wrapping the workbook bytes as a file for pandas
import logging  # For the package logger that reports downloads and parsing
import random  # For the jitter that spreads retry waits
import re  # For finding workbook links and the "(unit)" header cells
import threading  # For the locks that share one request budget per host
import time  # For request timing and retry waits
from pathlib import Path  # For the output file paths
from typing import (
    TYPE_CHECKING,  # For imports needed only by the type checker
    Any,  # For the keyword arguments passed through
    ClassVar,  # For the class-level sheet name tables
    Literal,  # For the as_polars overload flags
    overload,  # For the pandas or polars return overloads
)
from urllib.parse import urlsplit  # For finding the host a request goes to

import pandas as pd  # For the price and index frames
import requests  # For the HTTP session that scrapes and downloads

from worldbank_commodities.exceptions import RateLimitError  # For refusing fast rates
from worldbank_commodities.frames import (
    _as_polars,  # For converting results to polars
    _key_strings,  # For comparing the keys of fresh and stored rows
    _name_mask,  # For filtering series by name
    _period_end,  # For the inclusive end bound
    _to_numeric,  # For coercing price cells to floats
    _to_tidy,  # For the tidy output shape
)
from worldbank_commodities.models import (
    Commodity,  # For the catalog entries
    RateLimit,  # For the published request limit
)

if TYPE_CHECKING:
    # Imported only for type checking to keep the runtime import graph small;
    # ``Iterable`` is used purely in annotations.
    from collections.abc import Iterable  # For the name filter type hints

    # polars is an optional extra, imported lazily at runtime (``_as_polars``).
    import polars as pl  # For the polars return type hints


# Official Commodity Markets landing page. We scrape it for the current workbook
# links rather than hardcoding URLs, because the World Bank rotates the hash in
# each URL every month, which would otherwise break the client on every update.
_LANDING_PAGE = "https://www.worldbank.org/en/research/commodity-markets"


# Matches the absolute ".xlsx" links to the Pink Sheet workbooks on that page.
# The character class stops the match at the first quote, angle bracket or space
# so surrounding HTML is not captured.
_XLSX_RE = re.compile(r"https://thedocs\.worldbank\.org[^\"'<> ]+\.xlsx")


# Some World Bank endpoints reject requests that lack a browser-like User-Agent,
# so we always send one to avoid being served an error page instead of the file.
_USER_AGENT = (
    "Mozilla/5.0 (compatible; worldbank-commodities-wrapper/1.0; "
    "+https://www.worldbank.org/en/research/commodity-markets)"
)


# Retry policy. Rate limiting (429) and server-side hiccups (5xx gateway and
# availability errors) are retried; every other 4xx means the request itself is
# wrong and fails at once.
_MAX_RETRIES = 4  # retries after the first attempt, so five attempts in all


_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


# Statuses whose numeric ``Retry-After`` header sets the wait.
_RETRY_AFTER_STATUSES = frozenset({429, 503})


_RETRY_BACKOFF = 1.0  # first wait in seconds; doubled for each further retry


_RETRY_MAX_WAIT = 30.0  # cap on any single backoff wait


# Longest server ``Retry-After`` that is waited out in full. A longer one is not
# retried early: the answer is returned (and raised by ``raise_for_status``).
_RETRY_MAX_RETRY_AFTER = 120.0


# Transport failures worth another try (a refused or dropped connection, a
# timeout, a truncated body); anything else, such as a malformed URL, is not.
_RETRY_ERRORS = (
    requests.ConnectionError,
    requests.Timeout,
    requests.exceptions.ChunkedEncodingError,
)


#: The request limit this client keeps to, per host (``www.worldbank.org`` for
#: the landing page, ``thedocs.worldbank.org`` for the workbooks). The World
#: Bank publishes no number; its terms forbid use that "exceeds reasonable
#: request volume", so the client allows at most one request per second.
RATE_LIMIT = RateLimit(
    requests_per_second=1.0,
    source=(
        "no published limit; the World Bank terms "
        "(https://www.worldbank.org/ext/en/legal/terms-conditions, read "
        "2026-12-05) forbid exceeding a reasonable request volume; client default"
    ),
)


class _HostState:
    """This class records when the last request to one host was sent, shared by every client."""

    def __init__(self) -> None:
        """This method starts with no request recorded."""
        self.last: float | None = None
        self.lock = threading.Lock()


# One state per host, so every client in this process (and every thread)
# draws on the same budget for that host.
_HOSTS: dict[str, _HostState] = {}


_HOSTS_LOCK = threading.Lock()


def _throttle_sleep(seconds: float) -> None:
    """
    This function sleeps for the throttle (a seam: tests record throttle waits separately).

    Args:
        seconds (float): How long to sleep.
    """
    time.sleep(seconds)


class _Throttle:
    """
    This class keeps requests to each host at least ``interval`` seconds apart.

    :data:`RATE_LIMIT` is a hard ceiling: a caller's rate may only be slower,
    and ``None`` or ``0`` means the limit's own rate, so the throttle cannot be
    turned off. Requests to the same host share one history in this process,
    across clients and threads. Separate processes are not coordinated.
    """

    def __init__(self, requests_per_second: float | None, limit: RateLimit) -> None:
        """
        This method sets the spacing.

        Args:
            requests_per_second (float | None): The caller's rate; ``None`` or
                ``0`` for the limit's rate.
            limit (RateLimit): The limit, never exceeded.

        Raises:
            RateLimitError: If ``requests_per_second`` is faster than ``limit``
                allows, or negative.
        """
        if requests_per_second is not None and requests_per_second < 0:
            msg = f"requests_per_second must be 0 or more, not {requests_per_second}"
            raise RateLimitError(msg)
        asked = 1.0 / requests_per_second if requests_per_second else 0.0
        if asked and asked < limit.interval - 1e-9:
            msg = (
                f"requests_per_second={requests_per_second} exceeds the "
                f"provider's limit: {limit.describe()}."
            )
            raise RateLimitError(msg)
        self.limit = limit
        self.interval = max(asked, limit.interval)

    def wait(self, url: str) -> None:
        """
        This method sleeps just enough to keep the spacing to ``url``'s host, then records it.

        Args:
            url (str): The URL about to be requested.
        """
        host = urlsplit(url).netloc.lower()
        with _HOSTS_LOCK:
            state = _HOSTS.setdefault(host, _HostState())
        with state.lock:
            if state.last is not None:
                wait = self.interval - (time.monotonic() - state.last)
                if wait > 0:
                    _log.debug("Throttling %s: sleeping %.3fs", host, wait)
                    _throttle_sleep(wait)
            state.last = time.monotonic()


# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI, see ``_configure_logging``)
# attaches a handler, e.g. ``logging.getLogger("worldbank_commodities").setLevel("DEBUG")``.
_log = logging.getLogger("worldbank_commodities")


_log.addHandler(logging.NullHandler())


def _jitter() -> float:
    """
    This function returns a random factor that spreads retry waits by plus or minus 20%.

    Clients that failed together would otherwise retry together; the jitter
    breaks that up. Tests patch this to 1.0 to get exact waits.

    Returns:
        float: A factor between 0.8 and 1.2.
    """
    return random.uniform(0.8, 1.2)  # ruff: ignore[suspicious-non-cryptographic-random-usage] - jitter, not crypto


def _retry_wait(attempt: int, status: int | None, retry_after: str | None) -> float:
    """
    This function returns how long to wait before retrying after failed attempt ``attempt``.

    A numeric ``Retry-After`` header on a 429 or 503 answer wins (HTTP-date
    values are not parsed and fall back to the backoff). Otherwise the wait is
    exponential: about 1s, 2s, 4s, 8s for attempts 1 to 4, jittered, capped at
    ``_RETRY_MAX_WAIT`` seconds. A ``Retry-After`` is honoured in full up to
    ``_RETRY_MAX_RETRY_AFTER`` seconds (a longer one is never retried, see
    :func:`_retry_after_too_long`).

    Args:
        attempt (int): The attempt that just failed, starting at 1.
        status (int | None): Its HTTP status, or ``None`` for a transport error.
        retry_after (str | None): Its ``Retry-After`` header, if any.

    Returns:
        float: Seconds to wait.
    """
    if status in _RETRY_AFTER_STATUSES and retry_after:
        try:
            seconds = float(retry_after.strip())
        except ValueError:
            seconds = -1.0
        if seconds >= 0:  # also False for NaN
            return min(seconds, _RETRY_MAX_RETRY_AFTER)
    return min(_RETRY_BACKOFF * 2.0 ** (attempt - 1) * _jitter(), _RETRY_MAX_WAIT)


def _retry_after_too_long(status: int, retry_after: str | None) -> bool:
    """
    This function tells whether the server asks for a longer wait than the client honours.

    Args:
        status (int): The HTTP status.
        retry_after (str | None): Its ``Retry-After`` header, if any.

    Returns:
        bool: ``True`` for a numeric ``Retry-After`` on a 429 or 503 above
        ``_RETRY_MAX_RETRY_AFTER`` seconds.
    """
    if status not in _RETRY_AFTER_STATUSES or not retry_after:
        return False
    try:
        return float(retry_after.strip()) > _RETRY_MAX_RETRY_AFTER
    except ValueError:
        return False


def _write_excel(
    frame: pd.DataFrame, path: str | Path, *, index: bool, sheet_name: str
) -> None:
    """
    This function writes ``frame`` to one ``.xlsx`` sheet, keeping formula-like text as text.

    The data comes from a third party, and openpyxl stores any string that
    starts with ``=`` as a formula, as does xlsxwriter, which pandas would pick
    instead when it is installed; a value such as ``=HYPERLINK(...)`` would then
    run when the workbook is opened. The engine is fixed to openpyxl, a
    dependency, and every cell it marked as a formula, header row and index
    column included, is turned back into the text it came from.

    Args:
        frame (pd.DataFrame): The data to write.
        path (str | Path): The destination ``.xlsx`` path.
        index (bool): Whether to write the frame's index as the first column.
        sheet_name (str): The worksheet name.

    Raises:
        ValueError: If the extension is not one pandas writes with openpyxl
            (``.xlsx``, ``.xlsm``), with pandas' own message; a fixed engine
            would otherwise write a workbook under a ``.xls`` or ``.csv`` name.
    """
    suffix = Path(path).suffix
    if suffix not in {".xlsx", ".xlsm"}:
        msg = f"No engine for filetype: '{suffix.removeprefix('.')}'"
        raise ValueError(msg)
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        frame.to_excel(writer, index=index, sheet_name=sheet_name)
        for row in writer.sheets[sheet_name].iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"


class WorldBankCommodities:
    """
    This class is the client for downloading and parsing World Bank Pink Sheet price data.

    This class is the main entry point of the package. A single instance can
    discover the current workbook URLs, download the workbooks, parse them into
    tidy DataFrames, and serve incremental "only what changed" updates. Network
    access and in-memory memoisation are handled internally (nothing is stored
    on disk), so most callers only ever touch :meth:`list_commodities`,
    :meth:`get_prices`, :meth:`to_csv`, :meth:`update_csv` and
    :meth:`new_observations`.

    Args:
        timeout (float): Per-request timeout in seconds for both the page scrape
            and the workbook download.
        session (requests.Session | None): Optional pre-configured session, for
            example one already set up to route through a corporate proxy. When
            omitted a fresh session is created.
        max_retries (int): How often a transient failure (HTTP 429, 500, 502,
            503, 504, a connection error or a timeout) is retried, for both the
            page scrape and the workbook download, with exponential backoff
            (about 1s, 2s, 4s, 8s, jittered, capped at 30s; a numeric
            ``Retry-After`` on 429/503 is waited out in full up to 120s, and a
            longer one is not retried). Other 4xx answers are never
            retried. ``0`` disables retries. The retries are done by this
            client, so they also apply to a supplied ``session``; pass 0 if that
            session already retries on its own.
        requests_per_second (float | None): Request rate per host, every
            attempt included. ``None`` (or ``0``) means the fastest rate
            :data:`RATE_LIMIT` allows, one request per second; a slower rate
            is allowed, a faster one raises :class:`RateLimitError`. Clients
            in one process share the budget for each host.
    """

    # The monthly and annual workbooks name their price worksheets differently,
    # so map each supported frequency to the exact sheet holding its price table.
    # Both annual variants (nominal and real) live in the same annual workbook.
    _SHEETS: ClassVar[dict[str, str]] = {
        "monthly": "Monthly Prices",
        "annual": "Annual Prices (Nominal)",
        "annual_real": "Annual Prices (Real)",
    }

    # The corresponding aggregate price-index sheets (base 2010 = 100). These
    # live in the same workbooks as the prices, under a different sheet name.
    _INDEX_SHEETS: ClassVar[dict[str, str]] = {
        "monthly": "Monthly Indices",
        "annual": "Annual Indices (Nominal)",
        "annual_real": "Annual Indices (Real)",
    }

    # The single worksheet holding the free-text series descriptions.
    _DESCRIPTION_SHEET: ClassVar[str] = "Description"

    # The pair of columns that uniquely identifies a single observation. Used by
    # the incremental helpers to decide which rows are new, revised or duplicated.
    _KEY_COLUMNS: ClassVar[list[str]] = ["commodity", "date"]

    def __init__(
        self,
        timeout: float = 60.0,
        session: requests.Session | None = None,
        max_retries: int = _MAX_RETRIES,
        requests_per_second: float | None = None,
    ) -> None:
        """
        This method initialises the client and its session.

        See the class docstring for a description of each argument. The
        constructor performs no network access; it only sets up the HTTP
        session (adding a browser-like User-Agent) and the in-memory memos.

        Args:
            timeout (float): Per-request timeout in seconds.
            session (requests.Session | None): Optional pre-built HTTP session.
                A User-Agent you set on it is kept; the ``requests`` default
                is replaced with the browser-like one.
            max_retries (int): Retries of a transient failure; 0 disables them.
            requests_per_second (float | None): Request rate per host; ``None``
                for the fastest rate :data:`RATE_LIMIT` allows.

        Raises:
            ValueError: If ``max_retries`` is negative.
            RateLimitError: If ``requests_per_second`` is faster than
                :data:`RATE_LIMIT` allows.
        """
        if max_retries < 0:
            msg = f"max_retries must be 0 or more, not {max_retries}"
            raise ValueError(msg)
        self.max_retries = max_retries
        # Every request (each retry included) waits on this throttle first.
        self._throttle = _Throttle(requests_per_second, RATE_LIMIT)
        self.timeout = timeout
        self.session = session or requests.Session()
        # A new Session already names itself "python-requests/x.y.z", so only
        # a missing header or that default is replaced; any other User-Agent
        # is the caller's own and is kept.
        current = self.session.headers.get("User-Agent")
        if current is None or current == requests.utils.default_user_agent():
            self.session.headers["User-Agent"] = _USER_AGENT

        # In-memory memoisation for the life of this client (never on disk):
        # discovered URLs, parsed long frames, and per-frequency commodity lists.
        self._url_cache: dict[str, str] = {}
        self._frame_cache: dict[str, pd.DataFrame] = {}
        self._meta_cache: dict[str, list[Commodity]] = {}

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _get(self, url: str) -> requests.Response:
        """
        This method sends a GET to ``url``, retrying transient failures, and returns the last response.

        HTTP 429/500/502/503/504 and connection errors or timeouts are retried
        up to :attr:`max_retries` times (see :func:`_retry_wait` for the waits),
        each retry logged at WARNING. Every attempt first waits on the client's
        throttle, so the spacing to the host is kept on retries too. Once the
        retries are used up, or the server asks for a ``Retry-After`` longer
        than 120 seconds, the last response is returned, for the caller's
        ``raise_for_status``, or the last transport error is raised as is.

        Args:
            url (str): The absolute request URL.

        Returns:
            requests.Response: The final response, whatever its status.

        Raises:
            requests.RequestException: On a transport error that is not
                retried, or that persists through every retry.
        """
        attempts = self.max_retries + 1
        attempt = 1
        while True:
            self._throttle.wait(url)
            _log.debug("GET %s", url)
            started = time.monotonic()
            try:
                resp = self.session.get(url, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt >= attempts or not isinstance(exc, _RETRY_ERRORS):
                    raise
                reason = type(exc).__name__
                wait = _retry_wait(attempt, None, None)
            else:
                _log.debug(
                    "HTTP %s for %s in %.2fs",
                    resp.status_code,
                    url,
                    time.monotonic() - started,
                )
                if attempt >= attempts or resp.status_code not in _RETRY_STATUSES:
                    return resp
                retry_after = resp.headers.get("Retry-After")
                if _retry_after_too_long(resp.status_code, retry_after):
                    _log.warning(
                        "GET %s: server asks to retry after %ss, longer than "
                        "%.0fs; not retrying",
                        url,
                        retry_after,
                        _RETRY_MAX_RETRY_AFTER,
                    )
                    return resp
                reason = f"HTTP {resp.status_code}"
                wait = _retry_wait(attempt, resp.status_code, retry_after)
            attempt += 1
            _log.warning(
                "Retrying GET %s in %.1fs (attempt %d/%d): %s",
                url,
                wait,
                attempt,
                attempts,
                reason,
            )
            time.sleep(wait)

    # ------------------------------------------------------------------ #
    # URL discovery
    # ------------------------------------------------------------------ #
    def discover_urls(self, force: bool = False) -> dict[str, str]:
        """
        This method finds the current monthly and annual workbook download URLs.

        The URLs change every month, so instead of hardcoding them this method
        fetches the Commodity Markets landing page and extracts the ``.xlsx``
        links from its HTML. Results are memoised for the lifetime of the client
        so subsequent calls do not re-fetch the page.

        Args:
            force (bool): Re-scrape the page even if URLs were already discovered
                during this session.

        Returns:
            dict[str, str]: A mapping such as ``{"monthly": <url>, "annual":
            <url>}``. Either key may be absent if the page only exposes one of
            the two workbooks.

        Raises:
            RuntimeError: If no Pink Sheet ``.xlsx`` links are found at all, which
                usually means the page layout has changed.
        """
        # Serve the memoised result unless the caller explicitly forces a fetch.
        if self._url_cache and not force:
            return self._url_cache

        resp = self._get(_LANDING_PAGE)
        resp.raise_for_status()

        # Sort the matches for determinism: if the page ever lists more than one
        # candidate per frequency we must pick the same one on every run. Links
        # mentioning "historical" (the full back-series workbook) are preferred
        # by sorting them first.
        found = sorted(
            set(_XLSX_RE.findall(resp.text)),
            key=lambda u: (0 if "historical" in u.lower() else 1, u),
        )

        # Bucket each discovered link by frequency using its filename. Thanks to
        # the deterministic ordering above, ``setdefault`` keeps the first (i.e.
        # preferred) match for each frequency.
        urls: dict[str, str] = {}
        for url in found:
            low = url.lower()
            if "monthly" in low:
                urls.setdefault("monthly", url)
            elif "annual" in low:
                urls.setdefault("annual", url)
        if not urls:
            msg = (
                "Could not find any Pink Sheet .xlsx links on "
                f"{_LANDING_PAGE}. The page layout may have changed."
            )
            raise RuntimeError(msg)
        _log.debug("Discovered workbook URLs: %s", urls)
        self._url_cache = urls
        return urls

    def _resolve_url(self, freq: str) -> str:
        """
        This method returns the workbook download URL backing a given frequency.

        Both annual variants (nominal and real) are stored in the same annual
        workbook, so this collapses any ``"annual*"`` frequency onto the single
        annual URL and everything else onto the monthly URL.

        Args:
            freq (str): One of the keys in :attr:`_SHEETS`.

        Returns:
            str: The download URL for the monthly or annual workbook.

        Raises:
            RuntimeError: If the required workbook URL was not discovered.
        """
        urls = self.discover_urls()
        # Collapse "annual" and "annual_real" onto the shared annual workbook.
        key = "annual" if freq.startswith("annual") else "monthly"
        if key not in urls:
            msg = f"No {key!r} workbook URL discovered ({urls})."
            raise RuntimeError(msg)
        return urls[key]

    # ------------------------------------------------------------------ #
    # Download
    # ------------------------------------------------------------------ #
    def _download_workbook(self, freq: str) -> bytes:
        """
        This method downloads the raw workbook bytes for a frequency.

        Every call downloads the workbook; nothing is stored on disk.

        Args:
            freq (str): One of the keys in :attr:`_SHEETS`.

        Returns:
            bytes: The ``.xlsx`` workbook file contents.
        """
        # Monthly and both annual variants share one workbook file each.
        key = "annual" if freq.startswith("annual") else "monthly"
        url = self._resolve_url(freq)
        resp = self._get(url)
        resp.raise_for_status()
        content = resp.content
        _log.info("Downloaded the %s workbook (%d bytes)", key, len(content))
        return content

    # ------------------------------------------------------------------ #
    # Parsing
    # ------------------------------------------------------------------ #
    @staticmethod
    def _find_header_rows(raw: pd.DataFrame) -> tuple[int, int, int]:
        """
        This method locates the header rows within a raw, positionally-indexed worksheet.

        The workbooks begin with a variable number of title and description rows,
        so the header is not at a fixed position. The reliable anchor is the
        *units* row, whose cells look like ``($/bbl)`` or ``($/mt)``. The
        commodity names sit on the row directly above it, and the data starts on
        the row directly below.

        Args:
            raw (pd.DataFrame): The worksheet read with ``header=None`` so every
                cell is addressed positionally.

        Returns:
            tuple[int, int, int]: A ``(names_row, units_row, first_data_row)``
            triple of zero-based row indices.

        Raises:
            RuntimeError: If no plausible units row can be located.
        """
        # A cell counts as a "unit" when it is entirely wrapped in parentheses.
        unit_re = re.compile(r"^\s*\(.*\)\s*$")
        best_row, best_score = None, 0
        # Only the first handful of rows can be headers, so scan those and choose
        # the row containing the most parenthesised cells as the units row. The
        # first column is skipped because it holds the period label, not a unit.
        for i in range(min(15, len(raw))):
            cells = [str(c) for c in raw.iloc[i, 1:] if pd.notna(c)]
            if not cells:
                continue
            score = sum(bool(unit_re.match(c)) for c in cells)
            if score > best_score:
                best_score, best_row = score, i
        if best_row is None:
            msg = "Could not locate the units header row."
            raise RuntimeError(msg)
        # Names are one row above the units, data one row below.
        return best_row - 1, best_row, best_row + 1

    @staticmethod
    def _parse_period(series: pd.Series, freq: str) -> pd.Series:
        """
        This method converts the first-column period labels into period-start Timestamps.

        The label format depends on the frequency: monthly sheets use
        ``"1960M01"`` while annual sheets use a bare four-digit year. Both are
        normalised here to a Timestamp at the start of the period. Labels that do
        not parse (blank or footnote rows) become ``NaT`` so callers can drop
        them.

        Args:
            series (pd.Series): The raw first column of the data block.
            freq (str): ``"monthly"`` selects the ``YYYYMmm`` parser; any other
                value is treated as annual and parses a four-digit year.

        Returns:
            pd.Series: Period-start Timestamps, with unparseable labels as
            ``NaT``.
        """
        # Normalise to trimmed strings before applying a format-specific parser.
        s = series.astype(str).str.strip()
        if freq == "monthly":
            # Monthly labels look like "1960M01"; rewrite the "M" to a dash so
            # the value matches the "%Y-%m" format ("1960-01").
            dt = pd.to_datetime(
                s.str.replace(r"M", "-", regex=True), format="%Y-%m", errors="coerce"
            )
        else:
            # Annual labels are a bare year such as "1960"; pull out the four
            # digits (ignoring any stray footnote characters) and parse the year.
            dt = pd.to_datetime(
                s.str.extract(r"(\d{4})")[0], format="%Y", errors="coerce"
            )
        return dt

    def _load(
        self, freq: str, kind: str = "prices"
    ) -> tuple[pd.DataFrame, list[Commodity]]:
        """
        This method downloads, parses and memoises a price or index table for a frequency.

        This is the workhorse that ties the download, header detection and
        reshaping steps together, then keeps the result in memory so subsequent
        calls on this client for the same frequency and kind are instant.

        Args:
            freq (str): One of the keys in :attr:`_SHEETS`.
            kind (str): ``"prices"`` reads the price sheet; ``"indices"`` reads
                the aggregate price-index sheet.

        Returns:
            tuple[pd.DataFrame, list[Commodity]]: The parsed long DataFrame
            (columns ``[date, commodity, price, unit]``, plus ``mdates`` for the
            monthly frequency) and the list of series metadata.

        Raises:
            ValueError: If ``freq`` is not a supported frequency.
        """
        # Fast path: this (kind, freq) has already been parsed in this process.
        cache_key = f"{kind}:{freq}"
        if cache_key in self._frame_cache:
            _log.debug("Reusing parsed %s %s from memory", freq, kind)
            return self._frame_cache[cache_key], self._meta_cache[cache_key]

        sheets = self._INDEX_SHEETS if kind == "indices" else self._SHEETS
        sheet = sheets.get(freq)
        if sheet is None:
            msg = f"Unknown freq {freq!r}. Choose from {sorted(sheets)}."
            raise ValueError(msg)

        # Read the entire sheet positionally (no header) because the header
        # layout varies and is resolved below.
        content = self._download_workbook(freq)
        raw = pd.read_excel(io.BytesIO(content), sheet_name=sheet, header=None)

        # Index sheets use a hierarchical (staircase) header without a units row;
        # price sheets use a two-row (name, unit) header.
        if kind == "indices":
            series, value_cols, data_row = self._index_header(raw)
        else:
            names_row, units_row, data_row = self._find_header_rows(raw)
            series, value_cols = self._column_metadata(
                raw.iloc[names_row], raw.iloc[units_row]
            )

        # Slice off the data block and turn its first column into real dates.
        data = raw.iloc[data_row:]
        period = self._parse_period(data.iloc[:, 0], freq)
        long = self._assemble_long(
            data, period, series, value_cols, freq, zero_is_missing=kind != "indices"
        )

        _log.info(
            "Parsed %d rows of %d series from sheet %r", len(long), len(series), sheet
        )

        # Memoise both the frame and the metadata for subsequent calls.
        self._frame_cache[cache_key] = long
        self._meta_cache[cache_key] = series
        return long, series

    @staticmethod
    def _index_header(raw: pd.DataFrame) -> tuple[list[Commodity], list[int], int]:
        """
        This method parses the hierarchical header of an aggregate price-index sheet.

        Index sheets have no units row; instead the index names sit in a
        "staircase" spread over several header rows (e.g. ``Total Index`` /
        ``Energy`` / ``Non-energy`` / ``Agriculture`` / ...). The data begins at
        the first row whose first cell is a period label. For each value column
        the name is the deepest (last) non-blank cell in the header block.

        Args:
            raw (pd.DataFrame): The worksheet read with ``header=None``.

        Returns:
            tuple[list[Commodity], list[int], int]: The index metadata (unit
            ``"2010=100"``), the value-column positions, and the first data row.

        Raises:
            RuntimeError: If no data row (a period label) can be located.
        """
        period_re = re.compile(r"^\s*\d{4}(M\d{2})?\s*$")
        data_row = None
        for i in range(min(30, len(raw))):
            if period_re.match(str(raw.iloc[i, 0])):
                data_row = i
                break
        if data_row is None:
            msg = "Could not locate the index data (no period label found)."
            raise RuntimeError(msg)

        header = raw.iloc[:data_row]
        series: list[Commodity] = []
        value_cols: list[int] = []
        for col in range(1, raw.shape[1]):
            # The index name is the deepest non-blank cell in the header column.
            names = [
                str(v).strip()
                for v in header.iloc[:, col]
                if pd.notna(v) and str(v).strip()
            ]
            if not names:
                continue
            series.append(Commodity(name=names[-1], unit="2010=100"))
            value_cols.append(col)
        return series, value_cols, data_row

    @staticmethod
    def _column_metadata(
        names: pd.Series, units: pd.Series
    ) -> tuple[list[Commodity], list[int]]:
        """
        This method extracts commodity metadata and the positions of the value columns.

        Walks the aligned name and unit header rows and records, for every column
        that actually carries a commodity name, a :class:`Commodity` and its
        integer position. Columns with no name (blank spacers) are skipped.

        Args:
            names (pd.Series): The commodity-name header row. Column 0 holds the
                period label rather than a commodity, so it is ignored.
            units (pd.Series): The units header row aligned with ``names``.

        Returns:
            tuple[list[Commodity], list[int]]: The commodity metadata and the
            matching integer column positions (``value_cols``).
        """
        commodities: list[Commodity] = []
        value_cols: list[int] = []
        # Column 0 holds the period label, so start scanning from column 1.
        for col in range(1, len(names)):
            name = names.iloc[col]
            # Skip spacer columns that carry no commodity name.
            if pd.isna(name):
                continue
            # Strip the surrounding parentheses from the unit; a missing unit
            # becomes an empty string rather than the literal "nan".
            unit = units.iloc[col]
            unit_str = "" if pd.isna(unit) else str(unit).strip().strip("()")
            commodities.append(Commodity(name=str(name).strip(), unit=unit_str))
            value_cols.append(col)
        return commodities, value_cols

    @staticmethod
    def _assemble_long(
        data: pd.DataFrame,
        period: pd.Series,
        commodities: list[Commodity],
        value_cols: list[int],
        freq: str,
        *,
        zero_is_missing: bool = False,
    ) -> pd.DataFrame:
        """
        This method builds the tidy long DataFrame from the parsed data block.

        Selects the value columns, coerces their contents to numeric (mapping the
        World Bank's "not available" tokens to NaN), attaches the parsed dates,
        then melts the wide block into one row per observation and joins each
        commodity's unit back on. For the monthly frequency it also adds a
        Stata-style ``mdates`` id; that column is a monthly concept, so it is
        omitted for the annual datasets.

        Args:
            data (pd.DataFrame): The raw rows below the header, addressed
                positionally.
            period (pd.Series): Parsed period-start dates aligned row-for-row
                with ``data``.
            commodities (list[Commodity]): Metadata for each captured column, in
                column order.
            value_cols (list[int]): Positions of the value columns within
                ``data``.
            freq (str): The frequency being parsed; ``"monthly"`` adds the
                ``mdates`` column.
            zero_is_missing (bool): Drop zeros like the "not available" tokens.
                For price sheets, where the World Bank has left some missing
                months as 0 and no price is really 0.

        Returns:
            pd.DataFrame: A long DataFrame with columns
            ``[date, commodity, price, unit]``, plus ``mdates`` (after ``date``)
            for the monthly frequency.
        """
        # Keep only the captured value columns and coerce them to numbers.
        values = data.iloc[:, value_cols].copy()
        values.columns = [c.name for c in commodities]
        values = values.apply(_to_numeric)
        if zero_is_missing:
            values = values.mask(values == 0)

        # Attach the parsed dates as the index, then drop rows whose period label
        # failed to parse (blank or footnote rows at the bottom of the sheet).
        wide = values.set_axis(period, axis=0)
        wide.index.name = "date"
        wide = wide[wide.index.notna()]

        # Melt the wide block into tidy long form (one row per observation),
        # discard missing prices, and sort for a stable, predictable order.
        long = (
            wide.reset_index()
            .melt(id_vars="date", var_name="commodity", value_name="price")
            .dropna(subset=["price"])
            .sort_values(["commodity", "date"])
            .reset_index(drop=True)
        )
        # Join each commodity's unit onto its rows via a name->unit lookup.
        units_map = {c.name: c.unit for c in commodities}
        long["unit"] = long["commodity"].map(units_map)

        if freq != "monthly":
            # ``mdates`` is a monthly id; on annual data every value would be
            # "<year>m1", which is misleading, so leave it out entirely.
            return long[["date", "commodity", "price", "unit"]]

        # Add a Stata-style monthly id, e.g. "1960m1" (lowercase m, no padding),
        # derived from the date, for merging with Stata monthly series.
        long["mdates"] = (
            long["date"].dt.year.astype(str) + "m" + long["date"].dt.month.astype(str)
        )
        # Present a stable column order with the date fields first.
        return long[["date", "mdates", "commodity", "price", "unit"]]

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def list_commodities(self, freq: str = "monthly") -> pd.DataFrame:
        """
        This method lists the commodities available for a frequency, with their units.

        Useful for discovering the exact commodity names accepted by the
        ``commodities`` filter of :meth:`get_prices`.

        Args:
            freq (str): Which workbook to describe (``"monthly"``, ``"annual"``
                or ``"annual_real"``).

        Returns:
            pd.DataFrame: A DataFrame with ``commodity`` and ``unit`` columns.
        """
        _, meta = self._load(freq)
        return pd.DataFrame([{"commodity": c.name, "unit": c.unit} for c in meta])

    def list_indices(self, freq: str = "monthly") -> pd.DataFrame:
        """
        This method lists the available aggregate price indices for a frequency.

        Args:
            freq (str): Which workbook to describe.

        Returns:
            pd.DataFrame: A DataFrame with an ``index`` column (all share the
            unit ``2010=100``).
        """
        _, meta = self._load(freq, "indices")
        return pd.DataFrame([{"index": c.name} for c in meta])

    def describe(self, freq: str = "monthly") -> pd.DataFrame:
        """
        This method returns the World Bank series definitions from the Description sheet.

        The workbook's Description sheet is free-text prose grouped by category
        (Energy, Agriculture, ...), one definition per commodity. This parses it
        into a tidy table. The ``commodity`` column is a best-effort label taken
        from the start of each definition, so treat it as a hint rather than a
        key that necessarily matches :meth:`list_commodities`. The notes below
        the definitions (replaced series, corrections by edition) are left out.

        Args:
            freq (str): Which workbook to read (the Description sheet is shared).

        Returns:
            pd.DataFrame: Columns ``[group, commodity, description]``.
        """
        content = self._download_workbook(freq)
        raw = pd.read_excel(
            io.BytesIO(content), sheet_name=self._DESCRIPTION_SHEET, header=None
        )
        # Title/section rows in column 0 that are not commodity categories.
        skip = {
            "*",
            "world bank commodity price data (the pink sheet)",
            "series description",
        }
        rows: list[dict[str, str | None]] = []
        group: str | None = None
        for i in range(len(raw)):
            label = "" if pd.isna(raw.iloc[i, 0]) else str(raw.iloc[i, 0]).strip()
            text = "" if pd.isna(raw.iloc[i, 1]) else str(raw.iloc[i, 1]).strip()
            if text.lower().startswith("denotes "):
                # The legend ("* denotes forecast series") ends the definitions;
                # the rows below it are notes, not series.
                break
            if not text:
                # A lone category name in column 0 starts a new group.
                if label and label.lower() not in skip:
                    group = label
                continue
            # A description line: the commodity is the text before the first comma.
            commodity = text.split(",")[0].strip()
            rows.append({"group": group, "commodity": commodity, "description": text})
        return pd.DataFrame(rows, columns=["group", "commodity", "description"])

    @overload
    def get_prices(
        self,
        freq: str = ...,
        commodities: str | Iterable[str] | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        wide: bool = ...,
        change: str | None = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def get_prices(
        self,
        freq: str = ...,
        commodities: str | Iterable[str] | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        wide: bool = ...,
        change: str | None = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    @overload
    def get_prices(
        self,
        freq: str = ...,
        commodities: str | Iterable[str] | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        wide: bool = ...,
        change: str | None = ...,
        *,
        tidy: bool = ...,
        as_polars: bool,
    ) -> pd.DataFrame | pl.DataFrame: ...

    def get_prices(
        self,
        freq: str = "monthly",
        commodities: str | Iterable[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        wide: bool = False,
        change: str | None = None,
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches commodity prices, optionally filtered by name and date range.

        Returns the full history for the chosen frequency by default, narrowed by
        any commodity and date filters supplied. Months without a price have no
        row; that includes cells the workbook holds as 0, which the World Bank
        has used by mistake for a missing price. The result is tidy (one row per
        observation) unless ``wide`` is requested, in which case it is pivoted to
        one column per commodity.

        Args:
            freq (str): ``"monthly"``, ``"annual"`` (nominal) or
                ``"annual_real"`` (inflation-adjusted).
            commodities (str | Iterable[str] | None): Commodity name(s) to keep
                (see :meth:`list_commodities`). A single name may be passed as a
                plain string. Matching is case-insensitive. A full series name
                keeps just that series (``"Tin"`` is not also Platinum); any
                other term matches as a substring, so ``"crude oil"`` returns
                all four crude-oil series. ``None`` returns every commodity.
            start (str | None): Inclusive lower date bound in any format pandas
                understands (e.g. ``"2000"``, ``"2000-01"``, ``"2000-01-01"``).
            end (str | None): Inclusive upper date bound, same accepted formats
                as ``start``; a year, quarter or month covers the whole period
                (``"2000"`` runs through December 2000).
            wide (bool): If ``True``, return a wide table indexed by date with
                one column per commodity (plus a leading ``mdates`` column for
                the monthly frequency). Otherwise return a tidy long table with
                columns ``[date, commodity, price, unit]`` (plus ``mdates`` for
                the monthly frequency).
            change (str | None): Return percentage changes instead of levels.
                ``"mom"`` is the period-over-period change; ``"yoy"`` is the
                year-over-year change (12 months for monthly, 1 year for annual).
                A period whose prior period is missing gets no change.
                ``None`` (default) returns price levels.
            tidy (bool): Return a standard long shape instead: exactly
                ``date``, ``commodity`` (the workbook's series name, which is
                its only identifier), ``value`` (float64) and ``unit`` (from the
                workbook's units row, ``"%"`` with ``change``; ``<NA>`` when
                blank), sorted by commodity then date. ``mdates`` is dropped.
                Cannot be combined with ``wide``.
            as_polars (bool): Return a ``polars.DataFrame`` (works with
                ``tidy``; a wide frame's date index becomes a ``date`` column).
                Needs the optional ``polars`` extra.

        Returns:
            pd.DataFrame | pl.DataFrame: The requested prices (or percentage
            changes) in long, wide or tidy shape; polars with ``as_polars``.

        Raises:
            ValueError: If ``commodities`` matches no series, ``change`` is
                not one of ``None``, ``"mom"`` or ``"yoy"``, or both ``wide``
                and ``tidy`` are set.
        """
        if wide and tidy:
            msg = "wide=True and tidy=True are mutually exclusive; pick one shape."
            raise ValueError(msg)
        out = self._query("prices", freq, commodities, start, end, wide, change)
        if tidy:
            out = _to_tidy(out, dim="commodity")
        return _as_polars(out) if as_polars else out

    @overload
    def get_indices(
        self,
        freq: str = ...,
        indices: str | Iterable[str] | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        wide: bool = ...,
        change: str | None = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def get_indices(
        self,
        freq: str = ...,
        indices: str | Iterable[str] | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        wide: bool = ...,
        change: str | None = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    @overload
    def get_indices(
        self,
        freq: str = ...,
        indices: str | Iterable[str] | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        wide: bool = ...,
        change: str | None = ...,
        *,
        tidy: bool = ...,
        as_polars: bool,
    ) -> pd.DataFrame | pl.DataFrame: ...

    def get_indices(
        self,
        freq: str = "monthly",
        indices: str | Iterable[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        wide: bool = False,
        change: str | None = None,
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches the World Bank aggregate price indices (base 2010 = 100).

        These are the composite indices published alongside the prices: a Total
        Index and its Energy / Non-energy / Agriculture / Metals / Fertilizers /
        Precious Metals breakdown. The arguments mirror :meth:`get_prices`.

        Args:
            freq (str): ``"monthly"``, ``"annual"`` (nominal) or
                ``"annual_real"`` (real).
            indices (str | Iterable[str] | None): Index name(s) to keep, matched
                case-insensitively. A full index name keeps just that index
                (``"Energy"`` is not also ``"Non-energy"``); any other term
                matches as a substring (e.g. ``"metal"``). ``None`` returns
                every index.
            start (str | None): Inclusive lower date bound.
            end (str | None): Inclusive upper date bound.
            wide (bool): One column per index when set, otherwise long.
            change (str | None): ``"mom"`` or ``"yoy"`` for percentage changes.
            tidy (bool): Return the standard long shape: exactly ``date``,
                ``index`` (the index name), ``value`` (float64) and ``unit``
                (``"2010=100"``, or ``"%"`` with ``change``), sorted by index
                then date. Cannot be combined with ``wide``.
            as_polars (bool): Return a ``polars.DataFrame`` (works with
                ``tidy``).

        Returns:
            pd.DataFrame | pl.DataFrame: The indices in long form with columns
            ``[date, index, value, unit]`` (plus ``mdates`` for monthly), wide
            (one column per index) or tidy; polars with ``as_polars``.

        Raises:
            ValueError: If ``indices`` matches nothing, ``change`` is invalid,
                or both ``wide`` and ``tidy`` are set.
        """
        if wide and tidy:
            msg = "wide=True and tidy=True are mutually exclusive; pick one shape."
            raise ValueError(msg)
        out = self._query("indices", freq, indices, start, end, wide, change)
        if not wide:
            # Long output: rename the generic price columns to index terminology.
            out = out.rename(columns={"commodity": "index", "price": "value"})
            if tidy:
                out = _to_tidy(out, dim="index")
        return _as_polars(out) if as_polars else out

    def _query(
        self,
        kind: str,
        freq: str,
        commodities: str | Iterable[str] | None,
        start: str | None,
        end: str | None,
        wide: bool,
        change: str | None,
    ) -> pd.DataFrame:
        """
        This method is the shared query engine behind :meth:`get_prices` and :meth:`get_indices`.

        Loads the long table for ``kind`` (``"prices"`` or ``"indices"``),
        applies the optional name filter, the percentage-change transform and the
        date bounds, then returns it long or pivoted wide. See :meth:`get_prices`
        for the argument meanings.

        Args:
            kind (str): ``"prices"`` or ``"indices"``.
            freq (str): Data frequency.
            commodities (str | Iterable[str] | None): Name filter.
            start (str | None): Inclusive lower date bound.
            end (str | None): Inclusive upper date bound.
            wide (bool): Pivot to one column per series when set.
            change (str | None): ``"mom"``/``"yoy"`` percentage-change transform.

        Returns:
            pd.DataFrame: The shaped result.

        Raises:
            ValueError: If the filter matches nothing or ``change`` is invalid.
        """
        long, _ = self._load(freq, kind)
        out = long

        # Optional case-insensitive filter on the commodity name.
        if commodities is not None:
            # Accept a single commodity name given as a plain string, not only an
            # iterable of names. Without this a bare ``"crude oil"`` would be
            # iterated character-by-character and match essentially everything.
            if isinstance(commodities, str):
                commodities = [commodities]
            out = out[_name_mask(out["commodity"], commodities)]
            # An empty result almost always means a typo, so fail loudly with a
            # pointer to the discovery helper rather than returning nothing.
            if out.empty:
                msg = (
                    f"No commodities matched {list(commodities)!r}. "
                    "Use list_commodities() to see valid names."
                )
                raise ValueError(msg)

        # Optionally convert levels to percentage changes. This runs on the full
        # (unbounded) history per commodity so the first in-range value still has
        # a valid change, then the date bounds below trim the result.
        if change is not None:
            allowed = {"mom", "yoy"}
            if change not in allowed:
                msg = (
                    f"Unknown change {change!r}. Choose from {sorted(allowed)} or None."
                )
                raise ValueError(msg)
            # Compare with the calendar period one step back: a month for monthly
            # "mom", a year otherwise (yoy, and every annual change). Matching on
            # the date, not the row position, matters because missing prices are
            # dropped: across a gap the previous row is not the previous period.
            step = (
                pd.DateOffset(months=1)
                if change == "mom" and freq == "monthly"
                else pd.DateOffset(years=1)
            )
            prior = out[["commodity", "date", "price"]].rename(
                columns={"price": "_prior"}
            )
            prior["date"] += step
            out = out.sort_values(["commodity", "date"]).merge(
                prior, on=["commodity", "date"], how="left"
            )
            out["price"] = (out["price"] / out["_prior"] - 1) * 100
            out = out.drop(columns="_prior")
            # The leading period(s) of each series, and any period whose prior
            # is missing, have nothing to compare to.
            out = out.dropna(subset=["price"])
            out["unit"] = "%"

        # Apply the inclusive date bounds; either side may be omitted.
        if start is not None:
            # str(): a bare int such as 1961 would otherwise be read as
            # nanoseconds since the epoch and filter nothing out.
            out = out[out["date"] >= pd.to_datetime(str(start))]
        if end is not None:
            # A year, quarter or month end covers the whole period.
            out = out[out["date"] <= _period_end(end)]

        out = out.reset_index(drop=True)
        if not wide:
            return out

        # Pivot to one column per commodity, ordered chronologically. ``pivot``
        # (not ``pivot_table``) is deliberate: a duplicate (date, commodity) pair
        # then raises loudly instead of being silently averaged away.
        pivoted = out.pivot(  # ruff: ignore[pandas-use-of-dot-pivot-or-unstack]
            index="date", columns="commodity", values="price"
        ).sort_index()
        # Carry the Stata monthly id into the wide layout too, as the first
        # column. Only the long monthly output has ``mdates``, so mirror that
        # here and leave annual wide output without it.
        if "mdates" in out.columns:
            idx = pd.DatetimeIndex(pivoted.index)
            mdates = [f"{d.year}m{d.month}" for d in idx]
            pivoted.insert(0, "mdates", mdates)
        return pivoted

    @staticmethod
    def _coerce_long(
        existing: pd.DataFrame | str | Path, value_col: str = "price"
    ) -> pd.DataFrame:
        """
        This method normalises an "already extracted" source into a validated long DataFrame.

        The incremental helpers accept prior data either as an in-memory frame or
        as a path to a previously written CSV. This centralises reading, column
        validation and date parsing so both entry points behave identically and
        reject wrong-shaped (e.g. wide) inputs early.

        A CSV is read as text, so names keep their exact spelling, and its
        value column is then parsed back into numbers.

        Args:
            existing (pd.DataFrame | str | Path): An in-memory long DataFrame, or
                a path to a long-format CSV previously produced by this wrapper.
            value_col (str): The value column: ``"price"`` in the default long
                shape, ``"value"`` in the tidy shape.

        Returns:
            pd.DataFrame: A copy with a datetime ``date`` column and the required
            key/value columns present.

        Raises:
            ValueError: If the source lacks the expected long-format columns.
        """
        required = {*WorldBankCommodities._KEY_COLUMNS, value_col}
        # Accept a path (read it) or a DataFrame (copy it so callers are not
        # mutated), tracking a human-readable source label for error messages.
        if isinstance(existing, (str, Path)):
            frame = pd.read_csv(existing, dtype=str)
            if value_col in frame.columns:
                frame[value_col] = pd.to_numeric(frame[value_col], errors="coerce")
            source = str(existing)
        else:
            frame = existing.copy()
            source = "the provided DataFrame"

        # Reject wide or otherwise wrong-shaped inputs with a clear message.
        if not required.issubset(frame.columns):
            msg = (
                f"{source} is not a long-format extract (expected columns "
                f"{sorted(required)})."
            )
            raise ValueError(msg)

        # CSV round-trips store dates as strings, so parse them back.
        frame["date"] = pd.to_datetime(frame["date"])
        return frame

    @classmethod
    def _select_new(
        cls,
        fresh: pd.DataFrame,
        existing: pd.DataFrame,
        *,
        include_revisions: bool = True,
        value_col: str = "price",
    ) -> pd.DataFrame:
        """
        This method returns the rows of ``fresh`` that are new (or revised) versus ``existing``.

        A fresh row is selected when its ``(commodity, date)`` key is absent from
        ``existing`` — a brand-new observation, or a commodity never extracted
        before. When ``include_revisions`` is true, rows whose key already exists
        but whose value differs (a World Bank back-revision of a previously
        published value) are also selected; two missing values count as equal.
        Keys are compared as text, so dtype changes from a CSV round-trip do not
        defeat the match.

        Args:
            fresh (pd.DataFrame): A freshly fetched long DataFrame
                (``[date, commodity, ...]``).
            existing (pd.DataFrame): The previously saved long DataFrame.
            include_revisions (bool): Also select rows whose stored value has
                changed, not just entirely new keys.
            value_col (str): The value column (``"price"``, or ``"value"`` in
                the tidy shape).

        Returns:
            pd.DataFrame: The subset of ``fresh`` to add or upsert, preserving
            ``fresh``'s column order.
        """
        # With no prior history every fresh row is, by definition, new.
        if existing.empty:
            return fresh

        # Left-join each fresh row (by its text key) to its stored value; the
        # merge indicator flags keys that were never stored.
        left = _key_strings(fresh, cls._KEY_COLUMNS)
        left["_now"] = fresh[value_col]
        prior = _key_strings(existing, cls._KEY_COLUMNS)
        prior["_prev"] = existing[value_col]
        prior = prior.drop_duplicates(subset=cls._KEY_COLUMNS, keep="last")
        merged = left.merge(prior, on=cls._KEY_COLUMNS, how="left", indicator=True)
        selected = merged["_merge"] == "left_only"
        if include_revisions:
            # A row is revised when a stored value exists but differs.
            same = (merged["_now"] == merged["_prev"]) | (
                merged["_now"].isna() & merged["_prev"].isna()
            )
            selected |= (merged["_merge"] == "both") & ~same
        # Index back into ``fresh`` (via a positional mask) to keep its columns.
        return fresh[selected.to_numpy()].reset_index(drop=True)

    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        freq: str = "monthly",
        commodities: Iterable[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        *,
        include_revisions: bool = True,
        tidy: bool = False,
    ) -> pd.DataFrame:
        """
        This method fetches only the observations missing from an already-extracted set.

        Given what has already been pulled (an in-memory long DataFrame or a path
        to a long CSV), this fetches the latest data and returns only the rows not
        already held: newer dates for tracked commodities and every row of
        commodities never extracted. With ``include_revisions`` (the default) it
        also returns values the World Bank has since revised.

        This is the file-free building block behind :meth:`update_csv`; reach for
        it when the delta should be returned in memory to append to a custom store
        (a database, a different file format, and so on).

        Args:
            existing (pd.DataFrame | str | Path): The prior extract, as a long
                DataFrame or a path to a long CSV.
            freq (str): ``"monthly"``, ``"annual"`` or ``"annual_real"``.
            commodities (Iterable[str] | None): Optional commodity filter (see
                :meth:`get_prices`).
            start (str | None): Optional inclusive lower date bound.
            end (str | None): Optional inclusive upper date bound.
            include_revisions (bool): Also include values the World Bank has
                revised, not just entirely new observations.
            tidy (bool): Fetch, and compare against, the tidy shape (see
                :meth:`get_prices`); ``existing`` must be tidy too.

        Returns:
            pd.DataFrame: A long DataFrame of just the missing (and optionally
            revised) rows; empty when ``existing`` is already up to date.
        """
        # Normalise and validate the prior data, fetch the latest, then diff.
        value_col = "value" if tidy else "price"
        existing_long = self._coerce_long(existing, value_col)
        fresh = self.get_prices(
            freq=freq,
            commodities=commodities,
            start=start,
            end=end,
            wide=False,
            tidy=tidy,
        )
        new = self._select_new(
            fresh,
            existing_long,
            include_revisions=include_revisions,
            value_col=value_col,
        )
        _log.info("%d new/revised rows versus the existing extract", len(new))
        return new

    def update_csv(
        self,
        path: str | Path,
        freq: str = "monthly",
        commodities: Iterable[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        *,
        tidy: bool = False,
    ) -> pd.DataFrame:
        """
        This method incrementally updates a long-format CSV with new and revised rows.

        On the first run (the file does not yet exist) this writes the full
        extract. On later runs it reads what was already saved, fetches the latest
        data, and upserts on ``(commodity, date)`` — appending new observations
        and overwriting any values the World Bank has since revised. Re-running it
        monthly therefore keeps recently published months correct rather than
        frozen at their first, preliminary value.

        A price of 0 stands for a missing price and is never fetched, but files
        written by version 0.11.1 or earlier can hold some. They are kept, with
        a warning in the log: delete those rows.

        Note:
            This operates on the tidy *long* format
            (``[date, commodity, price, unit]``); it is not intended for wide
            CSVs, whose incremental merging is ambiguous.

        Args:
            path (str | Path): Long-format CSV to create or update in place.
            freq (str): ``"monthly"``, ``"annual"`` or ``"annual_real"``.
            commodities (Iterable[str] | None): Optional commodity filter (see
                :meth:`get_prices`).
            start (str | None): Optional inclusive lower date bound.
            end (str | None): Optional inclusive upper date bound.
            tidy (bool): Keep the file in the tidy shape (see
                :meth:`get_prices`); the key is still ``(commodity, date)``. Use
                the same setting on every run.

        Returns:
            pd.DataFrame: The rows that were newly added or revised; empty when
            the file was already up to date.

        Raises:
            ValueError: If the existing file is not in the expected long format.
        """
        path = Path(path)
        value_col = "value" if tidy else "price"
        fresh = self.get_prices(
            freq=freq,
            commodities=commodities,
            start=start,
            end=end,
            wide=False,
            tidy=tidy,
        )

        # First run: nothing on disk yet, so write the whole extract and return
        # it (every row is "new").
        if not path.exists():
            fresh.to_csv(path, index=False)
            _log.info("Created %s with %d rows", path, len(fresh))
            return fresh

        # Load the prior history (this also guards against a wrong-shaped file)
        # and work out which fresh rows are new or revised.
        existing = self._coerce_long(path, value_col)
        zeros = int((existing[value_col] == 0).sum())
        if zeros:
            # Version 0.11.1 and earlier stored the workbook's zeros. Stored
            # history is never removed here, so say what to do about them.
            _log.warning(
                "%s holds %d rows with a price of 0, which are missing prices; delete them",
                path,
                zeros,
            )
        changed = self._select_new(fresh, existing, value_col=value_col)
        if changed.empty:
            # Already up to date; leave the file untouched.
            _log.info("%s is already up to date", path)
            return changed

        # Upsert: concatenate old and fresh, then keep the fresh row wherever a
        # (text) key collides, so revised values overwrite stale ones while
        # history absent from ``fresh`` is retained.
        combined = pd.concat([existing, fresh], ignore_index=True)
        keys = _key_strings(combined, self._KEY_COLUMNS)
        combined = (
            combined[~keys.duplicated(keep="last").to_numpy()]
            .sort_values(self._KEY_COLUMNS, kind="stable")
            .reset_index(drop=True)
        )
        combined.to_csv(path, index=False)
        _log.info(
            "Upserted %d new/revised rows into %s (%d rows total)",
            len(changed),
            path,
            len(combined),
        )
        return changed

    def to_csv(self, path: str | Path, **kwargs: Any) -> Path:
        """
        This method fetches prices and writes them to a CSV file in one step.

        A thin convenience wrapper around :meth:`get_prices` that forwards its
        keyword arguments and persists the result.

        Args:
            path (str | Path): Destination CSV path.
            **kwargs (Any): Forwarded verbatim to :meth:`get_prices`
                (``freq``, ``commodities``, ``start``, ``end``, ``wide``,
                ``tidy``).

        Returns:
            Path: The path that was written.
        """
        frame = self.get_prices(**kwargs)
        path = Path(path)
        # Only wide frames carry a meaningful (date) index worth writing out; the
        # long form uses a throwaway RangeIndex that should not be persisted.
        frame.to_csv(path, index=bool(kwargs.get("wide")))
        _log.info("Wrote %d rows to %s", len(frame), path)
        return path

    def to_excel(self, path: str | Path, **kwargs: Any) -> Path:
        """
        This method fetches prices and writes them to an Excel (.xlsx) workbook in one step.

        The Excel counterpart of :meth:`to_csv`: it forwards its keyword
        arguments to :meth:`get_prices` and writes the result to a single-sheet
        workbook using the bundled ``openpyxl`` engine.

        Args:
            path (str | Path): Destination ``.xlsx`` path.
            **kwargs (Any): Forwarded verbatim to :meth:`get_prices`
                (``freq``, ``commodities``, ``start``, ``end``, ``wide``,
                ``tidy``).

        Returns:
            Path: The path that was written.
        """
        frame = self.get_prices(**kwargs).copy()
        path = Path(path)
        wide = bool(kwargs.get("wide"))
        # Excel renders a datetime cell with a time component ("1960-01-01
        # 00:00:00"); convert the dates to plain ``date`` objects so Excel shows
        # just the day. (CSV already writes date-only for midnight timestamps.)
        if wide:
            dates = pd.DatetimeIndex(frame.index).date
            frame.index = pd.Index(dates, name=frame.index.name)
        else:
            frame["date"] = frame["date"].dt.date
        # Mirror to_csv: keep the date index only for the wide layout, and put the
        # data on a clearly-named sheet.
        _write_excel(frame, path, index=wide, sheet_name="prices")
        _log.info("Wrote %d rows to %s", len(frame), path)
        return path

    def to_parquet(self, path: str | Path, **kwargs: Any) -> Path:
        """
        This method fetches prices and writes them to a Parquet file in one step.

        The Parquet counterpart of :meth:`to_csv`, using the bundled ``pyarrow``
        engine. Handy for dropping extracts straight into a data pipeline.

        Args:
            path (str | Path): Destination ``.parquet`` path.
            **kwargs (Any): Forwarded verbatim to :meth:`get_prices`
                (``freq``, ``commodities``, ``start``, ``end``, ``wide``,
                ``change``, ``tidy``).

        Returns:
            Path: The path that was written.
        """
        frame = self.get_prices(**kwargs)
        path = Path(path)
        # Wide keeps the date index; long uses a throwaway RangeIndex.
        frame.to_parquet(path, index=bool(kwargs.get("wide")))
        _log.info("Wrote %d rows to %s", len(frame), path)
        return path

    def to_json(self, path: str | Path, **kwargs: Any) -> Path:
        """
        This method fetches prices and writes them to a JSON file in one step.

        Writes a list of record objects (one per row). For the wide layout the
        date index is reset into a ``date`` field first so it is not lost.

        Args:
            path (str | Path): Destination ``.json`` path.
            **kwargs (Any): Forwarded verbatim to :meth:`get_prices`
                (``freq``, ``commodities``, ``start``, ``end``, ``wide``,
                ``change``, ``tidy``).

        Returns:
            Path: The path that was written.
        """
        frame = self.get_prices(**kwargs)
        path = Path(path)
        # Move the wide date index into a column so records keep the date.
        if kwargs.get("wide"):
            frame = frame.reset_index()
        frame.to_json(path, orient="records", date_format="iso", indent=2)
        _log.info("Wrote %d rows to %s", len(frame), path)
        return path
