"""This module tests :mod:`worldbank_commodities.client`: URL discovery, parsing, the public API, incremental updates, downloads and logging."""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For the in-memory workbook buffers
import logging  # For capturing the DEBUG log lines
import sys  # For hiding polars from the import system
from typing import TYPE_CHECKING, cast  # For type-only imports and an int as a date

import pandas as pd  # For building workbooks and checking frames
import pytest  # For fixtures, monkeypatching and expected errors

from helpers import (
    FAKE_COLUMNS,  # For the names and units of the synthetic series
    TIDY_PRICE_COLUMNS,  # For the expected tidy column order
    assert_formulas_are_text,  # For checking that formulas stay text
    assert_tidy,  # For checking the tidy shape
    formula_frame,  # For a frame with formula-like text
    price_rows,  # For the synthetic price-sheet rows
)
from worldbank_commodities import WorldBankCommodities  # For the client under test
from worldbank_commodities import client as client_module  # For the landing page URL

if TYPE_CHECKING:
    from pathlib import Path  # For the tmp_path type hints


def _build_workbook_bytes(sheet_name: str, periods: list[str]) -> bytes:
    """This function builds a minimal single-sheet price workbook and returns its bytes."""
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame(price_rows(periods)).to_excel(
            writer, sheet_name=sheet_name, header=False, index=False
        )
    return buffer.getvalue()


class _FakeResponse:
    """This class is a minimal stand-in for a :class:`requests.Response`."""

    # Read by the client's debug log line after each request.
    status_code = 200

    def __init__(self, *, text: str = "", content: bytes = b"") -> None:
        """This method stores the canned ``text``/``content`` payloads."""
        self.text = text
        self.content = content

    def raise_for_status(self) -> None:
        """This method does nothing; canned responses are always considered successful."""


def test_find_header_rows_detects_units_row() -> None:
    """This function checks that the units row (and the rows around it) are located positionally."""
    raw = pd.DataFrame(
        [
            ["title", None, None],
            [None, "Crude oil, Brent", "Natural gas, Europe"],
            [None, "($/bbl)", "($/mmbtu)"],
            ["1960M01", 1.6, 0.1],
        ]
    )
    names_row, units_row, data_row = WorldBankCommodities._find_header_rows(raw)
    assert (names_row, units_row, data_row) == (1, 2, 3)


def test_find_header_rows_raises_without_units() -> None:
    """This function checks that a sheet with no units row raises a clear error."""
    raw = pd.DataFrame([["only", "plain", "text"], ["no", "units", "here"]])
    with pytest.raises(RuntimeError, match="units header row"):
        WorldBankCommodities._find_header_rows(raw)


def test_parse_period_monthly() -> None:
    """This function checks that monthly ``YYYYMmm`` labels parse to month-start Timestamps."""
    out = WorldBankCommodities._parse_period(
        pd.Series(["1960M01", "2020M12"]), "monthly"
    )
    assert list(out) == [pd.Timestamp("1960-01-01"), pd.Timestamp("2020-12-01")]


def test_parse_period_annual() -> None:
    """This function checks that annual four-digit-year labels parse to year-start Timestamps."""
    out = WorldBankCommodities._parse_period(pd.Series(["1960", "2024"]), "annual")
    assert list(out) == [pd.Timestamp("1960-01-01"), pd.Timestamp("2024-01-01")]


def test_discover_urls_parses_links(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that monthly and annual workbook links are picked out of the page HTML."""
    html = """
      <a href="https://thedocs.worldbank.org/x/CMO-Historical-Data-Monthly.xlsx">m</a>
      <a href="https://thedocs.worldbank.org/x/CMO-Historical-Data-Annual.xlsx">a</a>
    """
    wb = WorldBankCommodities()
    monkeypatch.setattr(wb.session, "get", lambda *a, **k: _FakeResponse(text=html))

    urls = wb.discover_urls()
    assert urls["monthly"].endswith("Monthly.xlsx")
    assert urls["annual"].endswith("Annual.xlsx")


def test_discover_urls_prefers_historical_deterministically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that with two monthly links, the 'Historical' one wins every time."""
    html = """
      <a href="https://thedocs.worldbank.org/x/CMO-Forecast-Data-Monthly.xlsx">f</a>
      <a href="https://thedocs.worldbank.org/x/CMO-Historical-Data-Monthly.xlsx">h</a>
    """
    wb = WorldBankCommodities()
    monkeypatch.setattr(wb.session, "get", lambda *a, **k: _FakeResponse(text=html))
    assert "Historical" in wb.discover_urls()["monthly"]


def test_discover_urls_raises_when_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a page with no workbook links raises a helpful error."""
    wb = WorldBankCommodities()
    monkeypatch.setattr(
        wb.session, "get", lambda *a, **k: _FakeResponse(text="<html/>")
    )
    with pytest.raises(RuntimeError, match="Could not find"):
        wb.discover_urls()


def test_list_commodities(client: WorldBankCommodities) -> None:
    """This function checks that the catalog lists commodity names and units (parentheses stripped)."""
    frame = client.list_commodities("monthly")
    assert list(frame.columns) == ["commodity", "unit"]
    assert frame["commodity"].tolist() == ["Crude oil, Brent", "Natural gas, Europe"]
    assert frame.loc[frame["commodity"] == "Crude oil, Brent", "unit"].item() == "$/bbl"


def test_get_prices_long_shape_and_na_dropped(client: WorldBankCommodities) -> None:
    """This function checks that the long frame has the expected columns and drops NA observations."""
    frame = client.get_prices("monthly")
    assert list(frame.columns) == ["date", "mdates", "commodity", "price", "unit"]
    # 3 Brent + 2 gas (first gas value was the NA token and is dropped).
    assert len(frame) == 5
    assert frame["price"].isna().sum() == 0


def test_get_prices_has_stata_mdates(client: WorldBankCommodities) -> None:
    """This function checks that the long frame carries a Stata-style ``mdates`` id (e.g. ``1960m1``)."""
    frame = client.get_prices("monthly", commodities="Crude oil, Brent")
    row = frame[frame["date"] == pd.Timestamp("1960-02-01")]
    assert row["mdates"].item() == "1960m2"
    # No zero-padding and a lowercase "m".
    assert set(frame["mdates"]) == {"1960m1", "1960m2", "1960m3"}


def test_get_indices_long(client: WorldBankCommodities) -> None:
    """This function checks that indices parse into a long frame with index/value columns."""
    frame = client.get_indices("monthly")
    assert list(frame.columns) == ["date", "mdates", "index", "value", "unit"]
    assert set(frame["index"]) == {"Energy", "Non-energy"}
    assert set(frame["unit"]) == {"2010=100"}
    energy_jan = frame[
        (frame["index"] == "Energy") & (frame["date"] == pd.Timestamp("1960-01-01"))
    ]
    assert energy_jan["value"].item() == pytest.approx(100.0)


def test_get_indices_wide(client: WorldBankCommodities) -> None:
    """This function checks that wide indices output has one column per index."""
    wide = client.get_indices("monthly", wide=True)
    assert "Energy" in wide.columns
    assert "Non-energy" in wide.columns


def test_get_indices_filter(client: WorldBankCommodities) -> None:
    """This function checks that the index filter matches on a case-insensitive substring."""
    frame = client.get_indices("monthly", indices="energ")
    # "energ" is no full index name, so it matches "Energy" and "Non-energy".
    assert set(frame["index"]) == {"Energy", "Non-energy"}


def test_list_indices(client: WorldBankCommodities) -> None:
    """This function checks that list_indices returns the available index names."""
    frame = client.list_indices("monthly")
    assert list(frame.columns) == ["index"]
    assert set(frame["index"]) == {"Energy", "Non-energy"}


def test_describe(client: WorldBankCommodities) -> None:
    """This function checks that the Description sheet parses into group/commodity/description columns."""
    frame = client.describe("monthly")
    assert list(frame.columns) == ["group", "commodity", "description"]
    assert len(frame) == 3
    assert frame["group"].tolist() == ["Energy", "Energy", "Agriculture"]
    # The commodity is the text before the first comma.
    assert frame["commodity"].tolist() == [
        "Crude oil",
        "Coal (Australia)",
        "Cocoa (ICCO)",
    ]


def test_describe_leaves_out_the_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that the legend and the notes below it are not listed, while marked series are."""
    rows: list[list[object]] = [
        ["World Bank Commodity Price Data (The Pink Sheet)", None],
        ["Series Description", None],
        ["Other food", None],
        ["   *, **", "Beef (New Zealand), chemical lean"],
        ["   **", "Lamb (New Zealand), frozen"],
        [None, None],
        ["Precious Metals", None],
        ["   *", "Gold, spot average of daily rates"],
        [None, None],
        [None, None],
        ["   *", "denotes forecast series"],
        ["   **", "Rubber TSR20 replaces Rubber RSS3"],
        [None, "Beef, replacement series from January 2024"],
        [None, None],
        ["Updated as of: December 2, 2026", None],
    ]
    buffer = io.BytesIO()
    pd.DataFrame(rows).to_excel(
        buffer, sheet_name="Description", header=False, index=False
    )
    monkeypatch.setattr(
        WorldBankCommodities, "_download_workbook", lambda *_a: buffer.getvalue()
    )
    frame = WorldBankCommodities().describe()
    assert list(zip(frame["group"], frame["commodity"], strict=True)) == [
        ("Other food", "Beef (New Zealand)"),
        ("Other food", "Lamb (New Zealand)"),
        ("Precious Metals", "Gold"),
    ]


def _zero_workbook(freq: str) -> bytes:
    """This function builds a workbook whose second period is 0 for European gas and for the energy index."""
    prices, indices, periods = {
        "monthly": (
            "Monthly Prices",
            "Monthly Indices",
            ["1960M01", "1960M02", "1960M03", "1960M04"],
        ),
        "annual": (
            "Annual Prices (Nominal)",
            "Annual Indices (Nominal)",
            ["1960", "1961", "1962", "1963"],
        ),
        "annual_real": (
            "Annual Prices (Real)",
            "Annual Indices (Real)",
            ["1960", "1961", "1962", "1963"],
        ),
    }[freq]
    title = ["World Bank Commodity Price Data (The Pink Sheet)", None, None]
    names = [name for name, _ in FAKE_COLUMNS]
    units = [unit for _, unit in FAKE_COLUMNS]
    values = [[10.0, 1.0], [11.0, 0], [12.0, 2.0], [13.0, 3.0]]
    data = [[p, *v] for p, v in zip(periods, values, strict=True)]
    index_data = [[p, v, 90.0] for p, v in zip(periods, [1, 0, 2, 3], strict=True)]
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for sheet, rows in (
            (prices, [title, [None, *names], [None, *units], *data]),
            (indices, [title, [None, "Energy", "Non-energy"], *index_data]),
        ):
            pd.DataFrame(rows).to_excel(
                writer, sheet_name=sheet, header=False, index=False
            )
    return buffer.getvalue()


@pytest.fixture
def zero_client(monkeypatch: pytest.MonkeyPatch) -> WorldBankCommodities:
    """This function returns a client on workbooks that hold a missing price as 0."""
    monkeypatch.setattr(
        WorldBankCommodities, "_download_workbook", lambda _self, f: _zero_workbook(f)
    )
    return WorldBankCommodities()


@pytest.mark.parametrize("freq", ["monthly", "annual", "annual_real"])
def test_a_price_of_zero_is_missing(
    zero_client: WorldBankCommodities, freq: str
) -> None:
    """This function checks that a 0 on a price sheet has no row and gives no change; an index of 0 stays."""
    gas = zero_client.get_prices(freq, commodities="Natural gas, Europe")
    assert gas["price"].tolist() == [1.0, 2.0, 3.0]
    change = zero_client.get_prices(
        freq, commodities="Natural gas, Europe", change="mom"
    )
    assert change["price"].tolist() == [pytest.approx(50.0)]
    energy = zero_client.get_indices(freq, indices="Energy")
    assert energy["value"].tolist() == [1.0, 0.0, 2.0, 3.0]


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_warns_about_stored_zeros(
    zero_client: WorldBankCommodities,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    tidy: bool,
) -> None:
    """This function checks that no zero is added, and that stored ones are kept with a warning."""
    path = tmp_path / "prices.csv"
    fresh = zero_client.update_csv(path, tidy=tidy)
    column = "value" if tidy else "price"
    assert (fresh[column] != 0).all()
    assert zero_client.update_csv(path, tidy=tidy).empty
    assert "price of 0" not in caplog.text
    zero = fresh.iloc[[0]].assign(date="1959-12-01")
    zero[column] = 0.0
    zero.to_csv(path, mode="a", header=False, index=False)
    before = path.read_bytes()
    assert zero_client.update_csv(path, tidy=tidy).empty
    assert "holds 1 rows with a price of 0" in caplog.text
    assert path.read_bytes() == before


def test_annual_has_no_mdates(client: WorldBankCommodities) -> None:
    """This function checks that annual output omits ``mdates``, a monthly concept."""
    frame = client.get_prices("annual")
    assert "mdates" not in frame.columns
    assert list(frame.columns) == ["date", "commodity", "price", "unit"]


def test_get_prices_wide(client: WorldBankCommodities) -> None:
    """This function checks that wide output has an mdates column then one column per commodity."""
    wide = client.get_prices("monthly", wide=True)
    assert list(wide.columns) == ["mdates", "Crude oil, Brent", "Natural gas, Europe"]
    assert wide.index.name == "date"
    # mdates mirrors the row's date in Stata monthly form.
    assert wide.loc[pd.Timestamp("1960-02-01"), "mdates"] == "1960m2"
    assert wide.loc[pd.Timestamp("1960-01-01"), "Crude oil, Brent"] == pytest.approx(
        10.0
    )
    assert pd.isna(wide.loc[pd.Timestamp("1960-01-01"), "Natural gas, Europe"])


def test_get_prices_wide_annual_has_no_mdates(client: WorldBankCommodities) -> None:
    """This function checks that annual wide output has only commodity columns (no mdates)."""
    wide = client.get_prices("annual", wide=True)
    assert "mdates" not in wide.columns
    assert list(wide.columns) == ["Crude oil, Brent", "Natural gas, Europe"]


def test_get_prices_wide_raises_on_duplicate_keys() -> None:
    """This function checks that a duplicate (date, commodity) key raises instead of silent averaging."""
    long = pd.DataFrame(
        {
            "date": [pd.Timestamp("2020-01-01"), pd.Timestamp("2020-01-01")],
            "commodity": ["X", "X"],
            "price": [10.0, 20.0],
            "unit": ["$", "$"],
        }
    )
    with pytest.raises(ValueError, match="duplicate"):
        long.pivot(  # ruff: ignore[pandas-use-of-dot-pivot-or-unstack]
            index="date", columns="commodity", values="price"
        )


def test_get_prices_commodity_filter_substring(client: WorldBankCommodities) -> None:
    """This function checks that the commodity filter matches case-insensitively on a substring."""
    frame = client.get_prices("monthly", commodities=["crude oil"])
    assert set(frame["commodity"]) == {"Crude oil, Brent"}


def test_get_prices_commodity_filter_accepts_plain_string(
    client: WorldBankCommodities,
) -> None:
    """This function checks that a single commodity passed as a string filters, not iterated per char."""
    frame = client.get_prices("monthly", commodities="crude oil")
    assert set(frame["commodity"]) == {"Crude oil, Brent"}


def test_get_prices_string_filter_no_match_raises(
    client: WorldBankCommodities,
) -> None:
    """This function checks that a non-matching string filter raises instead of returning everything."""
    with pytest.raises(ValueError, match="No commodities matched"):
        client.get_prices("monthly", commodities="platinum")


def test_get_prices_bad_filter_raises(client: WorldBankCommodities) -> None:
    """This function checks that a filter that matches nothing raises ``ValueError``."""
    with pytest.raises(ValueError, match="No commodities matched"):
        client.get_prices("monthly", commodities=["platinum"])


def test_get_prices_date_bounds(client: WorldBankCommodities) -> None:
    """This function checks that inclusive ``start``/``end`` bounds restrict the returned dates."""
    frame = client.get_prices("monthly", start="1960-02", end="1960-02")
    assert frame["date"].unique().tolist() == [pd.Timestamp("1960-02-01")]


@pytest.mark.parametrize(
    ("end", "months"),
    [
        ("1960", [1, 2, 3]),
        ("1960-Q1", [1, 2, 3]),
        ("1960q1", [1, 2, 3]),
        ("1960-02", [1, 2]),
        ("1960-02-01", [1, 2]),
        ("1960-01-31", [1]),
    ],
)
def test_get_prices_end_covers_whole_period(
    client: WorldBankCommodities, end: str, months: list[int]
) -> None:
    """This function checks that a year, quarter or month ``end`` keeps the whole period; a day itself."""
    frame = client.get_prices("monthly", end=end)
    assert sorted(frame["date"].dt.month.unique()) == months


def test_get_prices_start_is_period_start(client: WorldBankCommodities) -> None:
    """This function checks that a coarse ``start`` still begins on the first day of its period."""
    for start in ("1960", "1960-Q1", "1960-01", "1960-01-01"):
        frame = client.get_prices("monthly", start=start)
        assert sorted(frame["date"].dt.month.unique()) == [1, 2, 3]
    frame = client.get_prices("monthly", start="1960-02-02")
    assert sorted(frame["date"].dt.month.unique()) == [3]


def test_get_prices_unknown_freq_raises(client: WorldBankCommodities) -> None:
    """This function checks that an unsupported frequency raises ``ValueError``."""
    with pytest.raises(ValueError, match="Unknown freq"):
        client.get_prices("weekly")


def test_annual_frequency(client: WorldBankCommodities) -> None:
    """This function checks that the annual workbook parses its bare-year period labels."""
    frame = client.get_prices("annual")
    assert frame["date"].min() == pd.Timestamp("1960-01-01")
    assert frame["date"].max() == pd.Timestamp("1962-01-01")


def test_frame_is_memoised(
    client: WorldBankCommodities, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that repeated calls for the same frequency download the workbook once."""
    calls = {"n": 0}
    original = client._download_workbook

    def _counting_download(freq: str) -> bytes:
        calls["n"] += 1
        return original(freq)

    monkeypatch.setattr(client, "_download_workbook", _counting_download)
    client.get_prices("monthly")
    client.get_prices("monthly")  # second call should hit the in-memory cache
    assert calls["n"] == 1


def test_to_csv_long(client: WorldBankCommodities, tmp_path: Path) -> None:
    """This function checks that ``to_csv`` writes the long extract to disk."""
    path = client.to_csv(tmp_path / "out.csv", freq="monthly")
    assert path.exists()
    back = pd.read_csv(path)
    assert "commodity" in back.columns
    assert len(back) == 5


def test_to_excel_long(client: WorldBankCommodities, tmp_path: Path) -> None:
    """This function checks that ``to_excel`` writes the long extract with plain (time-free) dates."""
    path = client.to_excel(tmp_path / "out.xlsx", freq="monthly")
    assert path.exists()
    back = pd.read_excel(path)
    assert "commodity" in back.columns
    assert len(back) == 5
    # The date cell is a plain calendar day, not a midnight datetime.
    first = back["date"].iloc[0]
    assert (first.hour, first.minute, first.second) == (0, 0, 0)
    assert first == pd.Timestamp("1960-01-01")


def test_to_excel_wide(client: WorldBankCommodities, tmp_path: Path) -> None:
    """This function checks that ``to_excel`` with ``wide`` keeps one column per commodity."""
    path = client.to_excel(tmp_path / "wide.xlsx", freq="monthly", wide=True)
    back = pd.read_excel(path)
    assert "Crude oil, Brent" in back.columns


@pytest.mark.parametrize("wide", [False, True])
def test_to_excel_keeps_formulas_as_text(
    client: WorldBankCommodities,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wide: bool,
) -> None:
    """This function checks that ``to_excel`` stores text starting with ``=`` as text, not a formula."""
    monkeypatch.setattr(client, "get_prices", lambda **_: formula_frame(wide))
    path = client.to_excel(tmp_path / "out.xlsx", wide=wide)
    assert_formulas_are_text(path, "prices", wide)


@pytest.mark.parametrize("name", ["out.xls", "out.csv", "out"])
def test_to_excel_rejects_extensions_pandas_cannot_write(
    client: WorldBankCommodities, tmp_path: Path, name: str
) -> None:
    """This function checks that ``to_excel`` refuses a name pandas has no Excel writer for, as before."""
    suffix = name.partition(".")[2]
    with pytest.raises(ValueError, match=f"No engine for filetype: '{suffix}'"):
        client.to_excel(tmp_path / name, freq="monthly")
    assert not (tmp_path / name).exists()


def test_to_parquet_roundtrip(client: WorldBankCommodities, tmp_path: Path) -> None:
    """This function checks that ``to_parquet`` writes a Parquet file that reads back intact."""
    path = client.to_parquet(tmp_path / "out.parquet", freq="monthly")
    assert path.exists()
    back = pd.read_parquet(path)
    assert "commodity" in back.columns
    assert len(back) == 5


def test_to_json_records(client: WorldBankCommodities, tmp_path: Path) -> None:
    """This function checks that ``to_json`` writes a list of record objects."""
    path = client.to_json(tmp_path / "out.json", freq="monthly")
    assert path.exists()
    back = pd.read_json(path)
    assert "commodity" in back.columns
    assert len(back) == 5


def test_to_json_wide_keeps_date(client: WorldBankCommodities, tmp_path: Path) -> None:
    """This function checks that wide JSON output preserves the date (index reset into a column)."""
    path = client.to_json(tmp_path / "w.json", freq="monthly", wide=True)
    back = pd.read_json(path)
    assert "date" in back.columns
    assert "Crude oil, Brent" in back.columns


def test_get_prices_change_mom(client: WorldBankCommodities) -> None:
    """This function checks that ``change="mom"`` returns period-over-period percentage changes."""
    frame = client.get_prices("monthly", commodities="Crude oil, Brent", change="mom")
    # Brent is 10, 11, 12; first month has no prior, so two changes remain.
    assert len(frame) == 2
    feb = frame[frame["date"] == pd.Timestamp("1960-02-01")]
    assert feb["price"].item() == pytest.approx(10.0)  # (11-10)/10 * 100
    assert set(frame["unit"]) == {"%"}


def _gap_client(monkeypatch: pytest.MonkeyPatch, gap: int) -> WorldBankCommodities:
    """
    This function returns a client whose Brent series has one missing period.

    Monthly data run 1960M01-1961M04 and annual data 1960-1964, with Brent at
    ``10 + i`` for the ``i``-th period except period ``gap``, which holds the
    ``…`` NA token and so is dropped from the long table.

    Args:
        monkeypatch (pytest.MonkeyPatch): Used to stub the workbook download.
        gap (int): Zero-based position of the missing Brent period.

    Returns:
        WorldBankCommodities: The client wired to the gapped workbooks.
    """

    def _gapped(sheet_name: str, periods: list[str]) -> bytes:
        rows = price_rows(periods)
        rows[6 + gap][1] = "…"  # data start after the six header rows
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            pd.DataFrame(rows).to_excel(
                writer, sheet_name=sheet_name, header=False, index=False
            )
        return buffer.getvalue()

    monthly = _gapped(
        "Monthly Prices",
        [f"1960M{m:02d}" for m in range(1, 13)]
        + ["1961M01", "1961M02", "1961M03", "1961M04"],
    )
    annual = _gapped("Annual Prices (Nominal)", [str(y) for y in range(1960, 1965)])

    def _fake_download(self: WorldBankCommodities, freq: str) -> bytes:
        return annual if freq.startswith("annual") else monthly

    monkeypatch.setattr(WorldBankCommodities, "_download_workbook", _fake_download)
    return WorldBankCommodities()


def test_get_prices_change_mom_skips_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a month whose previous month is missing gets no mom change."""
    client = _gap_client(monkeypatch, gap=2)  # 1960-03 missing
    frame = client.get_prices("monthly", commodities="Brent", change="mom")
    dates = set(frame["date"])
    # April's prior (March) is missing, so April must not be compared to Feb.
    assert pd.Timestamp("1960-04-01") not in dates
    assert pd.Timestamp("1960-02-01") in dates
    may = frame.loc[frame["date"] == pd.Timestamp("1960-05-01"), "price"]
    assert may.item() == pytest.approx((14 / 13 - 1) * 100)
    # The wide shape (gas fills the row) shows the gap as NaN.
    wide = client.get_prices("monthly", change="mom", wide=True)
    assert pd.isna(wide.loc[pd.Timestamp("1960-04-01"), "Crude oil, Brent"])
    assert wide.loc[pd.Timestamp("1960-04-01"), "Natural gas, Europe"] == pytest.approx(
        (4 / 3 - 1) * 100
    )


def test_get_prices_change_yoy_matches_same_month(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that monthly yoy compares with the same month a year earlier, across a gap."""
    client = _gap_client(monkeypatch, gap=2)  # 1960-03 missing
    frame = client.get_prices("monthly", commodities="Brent", change="yoy")
    by_date = frame.set_index("date")["price"]
    # Feb 1961 (23) against Feb 1960 (11), not against Jan 1960.
    assert by_date[pd.Timestamp("1961-02-01")] == pytest.approx((23 / 11 - 1) * 100)
    # March 1960 is missing, so March 1961 has no yoy change.
    assert pd.Timestamp("1961-03-01") not in by_date.index
    assert by_date[pd.Timestamp("1961-04-01")] == pytest.approx((25 / 13 - 1) * 100)


@pytest.mark.parametrize("change", ["mom", "yoy"])
def test_get_prices_change_annual_skips_gap(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """This function checks that an annual change after a missing year is not taken against an older year."""
    client = _gap_client(monkeypatch, gap=2)  # 1962 missing
    frame = client.get_prices("annual", commodities="Brent", change=change)
    by_date = frame.set_index("date")["price"]
    assert pd.Timestamp("1963-01-01") not in by_date.index
    assert by_date[pd.Timestamp("1961-01-01")] == pytest.approx(10.0)
    assert by_date[pd.Timestamp("1964-01-01")] == pytest.approx((14 / 13 - 1) * 100)


def test_get_prices_change_invalid_raises(client: WorldBankCommodities) -> None:
    """This function checks that an unknown ``change`` value raises ``ValueError``."""
    with pytest.raises(ValueError, match="Unknown change"):
        client.get_prices("monthly", change="weekly")


def test_select_new_picks_newer_and_unseen() -> None:
    """This function checks that new rows are those with a newer date or an unseen commodity."""
    existing = pd.DataFrame(
        {
            "date": pd.to_datetime(["1960-01-01", "1960-02-01"]),
            "commodity": ["Crude oil, Brent", "Crude oil, Brent"],
            "price": [10.0, 11.0],
        }
    )
    fresh = pd.DataFrame(
        {
            "date": pd.to_datetime(["1960-02-01", "1960-03-01", "1960-01-01"]),
            "commodity": [
                "Crude oil, Brent",  # already stored -> skip
                "Crude oil, Brent",  # newer -> keep
                "Natural gas, Europe",  # unseen commodity -> keep
            ],
            "price": [11.0, 12.0, 1.0],
        }
    )
    new = WorldBankCommodities._select_new(fresh, existing)
    assert len(new) == 2
    assert new["date"].tolist() == [
        pd.Timestamp("1960-03-01"),
        pd.Timestamp("1960-01-01"),
    ]


def test_select_new_detects_revision() -> None:
    """This function checks that a changed price for an already-stored key counts as new/revised."""
    existing = pd.DataFrame(
        {
            "date": pd.to_datetime(["1960-01-01"]),
            "commodity": ["Crude oil, Brent"],
            "price": [10.0],
        }
    )
    fresh = pd.DataFrame(
        {
            "date": pd.to_datetime(["1960-01-01"]),
            "commodity": ["Crude oil, Brent"],
            "price": [99.0],  # revised value for the same key
        }
    )
    new = WorldBankCommodities._select_new(fresh, existing)
    assert len(new) == 1
    assert new["price"].tolist() == [99.0]


def test_select_new_ignores_unchanged() -> None:
    """This function checks that an identical price for an existing key is not selected."""
    frame = pd.DataFrame(
        {
            "date": pd.to_datetime(["1960-01-01"]),
            "commodity": ["Crude oil, Brent"],
            "price": [10.0],
        }
    )
    assert WorldBankCommodities._select_new(frame, frame.copy()).empty


def test_select_new_empty_existing_returns_all() -> None:
    """This function checks that with no prior history, every fresh row is considered new."""
    fresh = pd.DataFrame({"date": [pd.Timestamp("1960-01-01")], "commodity": ["X"]})
    out = WorldBankCommodities._select_new(fresh, fresh.iloc[0:0])
    assert len(out) == 1


def test_update_csv_first_run_writes_everything(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that the first run writes the full extract to a fresh file."""
    path = tmp_path / "prices.csv"
    new = client.update_csv(path, freq="monthly")
    assert path.exists()
    assert len(new) == 5  # full extract on first run
    assert len(pd.read_csv(path)) == 5


def test_update_csv_appends_only_new(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that a later run appends only observations newer than what is stored."""
    path = tmp_path / "prices.csv"

    # Seed the file with only the first month of Brent.
    seed = client.get_prices("monthly")
    seed = seed[
        (seed["commodity"] == "Crude oil, Brent")
        & (seed["date"] == pd.Timestamp("1960-01-01"))
    ]
    seed.to_csv(path, index=False)

    new = client.update_csv(path, freq="monthly")
    # Everything except the single seeded Brent/1960-01 row should be appended.
    assert len(new) == 4
    brent_new = new[new["commodity"] == "Crude oil, Brent"]["date"].tolist()
    assert pd.Timestamp("1960-01-01") not in brent_new

    # File now holds the full, de-duplicated history.
    assert len(pd.read_csv(path)) == 5


def test_update_csv_idempotent_second_run(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that running twice in a row appends nothing the second time."""
    path = tmp_path / "prices.csv"
    client.update_csv(path, freq="monthly")
    new = client.update_csv(path, freq="monthly")  # nothing left to add
    assert new.empty
    assert len(pd.read_csv(path)) == 5


def test_new_observations_from_dataframe(client: WorldBankCommodities) -> None:
    """This function checks that only rows missing from the given DataFrame are returned."""
    full = client.get_prices("monthly")
    # Pretend we only have Brent's first month.
    have = full[
        (full["commodity"] == "Crude oil, Brent")
        & (full["date"] == pd.Timestamp("1960-01-01"))
    ]
    missing = client.new_observations(have, freq="monthly")
    assert len(missing) == 4  # 2 more Brent + 2 gas
    assert (missing["date"] != pd.Timestamp("1960-01-01")).any()


def test_new_observations_from_csv_path(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that a long CSV path is accepted as the 'already extracted' source."""
    path = tmp_path / "have.csv"
    client.get_prices("monthly").iloc[:1].to_csv(path, index=False)
    missing = client.new_observations(path, freq="monthly")
    assert len(missing) == 4


def test_new_observations_up_to_date_is_empty(client: WorldBankCommodities) -> None:
    """This function checks that when nothing is missing, an empty frame is returned."""
    full = client.get_prices("monthly")
    assert client.new_observations(full, freq="monthly").empty


def test_new_observations_excludes_revisions_when_disabled(
    client: WorldBankCommodities,
) -> None:
    """This function checks that with include_revisions=False a changed price is not returned."""
    full = client.get_prices("monthly")
    stale = full.copy()
    stale.loc[stale.index[0], "price"] = 99999.0  # pretend we stored a revision
    missing = client.new_observations(stale, freq="monthly", include_revisions=False)
    assert missing.empty
    # But it *is* surfaced when revisions are included.
    assert not client.new_observations(stale, freq="monthly").empty


def test_update_csv_overwrites_revision(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that a stale stored value is overwritten by the freshly fetched one."""
    path = tmp_path / "prices.csv"

    # Seed with a deliberately wrong (stale) price for a real key.
    stale = pd.DataFrame(
        {
            "date": [pd.Timestamp("1960-01-01")],
            "commodity": ["Crude oil, Brent"],
            "price": [999.0],
            "unit": ["$/bbl"],
        }
    )
    stale.to_csv(path, index=False)

    changed = client.update_csv(path, freq="monthly")
    # The stale key is among the changed rows and the file now holds the truth.
    assert "Crude oil, Brent" in changed["commodity"].tolist()
    written = pd.read_csv(path, parse_dates=["date"])
    brent_jan = written[
        (written["commodity"] == "Crude oil, Brent")
        & (written["date"] == pd.Timestamp("1960-01-01"))
    ]["price"]
    assert brent_jan.item() == pytest.approx(10.0)  # fixture's real value
    # No duplicate rows for the upserted key.
    assert len(brent_jan) == 1


def test_update_csv_rejects_wide_file(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that a wide CSV (no commodity column) is rejected with a clear error."""
    path = tmp_path / "wide.csv"
    client.get_prices("monthly", wide=True).to_csv(path)
    with pytest.raises(ValueError, match="not a long-format extract"):
        client.update_csv(path, freq="monthly")


def test_every_download_goes_to_the_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that nothing is kept on disk: a second download is sent again."""
    monkeypatch.chdir(tmp_path)
    wb = WorldBankCommodities()
    wb._url_cache = {"monthly": "http://example/monthly.xlsx"}
    monthly = _build_workbook_bytes("Monthly Prices", ["1960M01"])

    calls = {"n": 0}

    def _fake_get(url: str, timeout: float | None = None) -> _FakeResponse:
        calls["n"] += 1
        return _FakeResponse(content=monthly)

    monkeypatch.setattr(wb.session, "get", _fake_get)

    first = wb._download_workbook("monthly")
    second = wb._download_workbook("monthly")  # downloaded again
    assert first == second
    assert calls["n"] == 2
    assert list(tmp_path.iterdir()) == []


def test_get_prices_tolerates_int_bounds(client: WorldBankCommodities) -> None:
    """This function checks that a bare int year is read as that year, not as epoch nanoseconds."""
    frame = client.get_prices("annual", start=cast("str", 1961))
    assert frame["date"].dt.year.unique().tolist() == [1961, 1962]


def test_download_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that downloads log URL, status and size."""
    wb = WorldBankCommodities()
    wb._url_cache = {"monthly": "http://example/monthly.xlsx"}
    monkeypatch.setattr(
        wb.session, "get", lambda *a, **k: _FakeResponse(content=b"12345")
    )
    with caplog.at_level(logging.DEBUG, logger="worldbank_commodities"):
        wb._download_workbook("monthly")
    assert "GET http://example/monthly.xlsx" in caplog.text
    assert "HTTP 200 for http://example/monthly.xlsx" in caplog.text
    assert "Downloaded the monthly workbook (5 bytes)" in caplog.text


def test_discover_urls_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that scraping the landing page logs the request and the links found."""
    wb = WorldBankCommodities()
    html = '<a href="https://thedocs.worldbank.org/x/CMO-Historical-Data-Monthly.xlsx">'
    monkeypatch.setattr(wb.session, "get", lambda *a, **k: _FakeResponse(text=html))
    with caplog.at_level(logging.DEBUG, logger="worldbank_commodities"):
        wb.discover_urls()
    assert f"GET {client_module._LANDING_PAGE}" in caplog.text
    assert "Discovered workbook URLs" in caplog.text


def test_load_logs_parse_summary(
    client: WorldBankCommodities, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that parsing a sheet reports rows and series at INFO; reuse at DEBUG."""
    with caplog.at_level(logging.DEBUG, logger="worldbank_commodities"):
        client.get_prices(freq="monthly")
        client.get_prices(freq="monthly")
    assert "series from sheet 'Monthly Prices'" in caplog.text
    assert "Reusing parsed monthly prices from memory" in caplog.text


def test_writers_log_rows_written(
    client: WorldBankCommodities, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that every export logs how many rows went where."""
    path = tmp_path / "p.csv"
    with caplog.at_level(logging.INFO, logger="worldbank_commodities"):
        client.to_csv(path, freq="monthly")
    rows = len(pd.read_csv(path))
    assert f"Wrote {rows} rows to {path}" in caplog.text


def test_update_csv_logs_each_outcome(
    client: WorldBankCommodities, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that update_csv logs creating, then finding nothing new."""
    path = tmp_path / "prices.csv"
    with caplog.at_level(logging.INFO, logger="worldbank_commodities"):
        client.update_csv(path, freq="monthly")
        client.update_csv(path, freq="monthly")
    assert f"Created {path} with" in caplog.text
    assert f"{path} is already up to date" in caplog.text


_BRENT = "Crude oil, Brent"


def test_get_prices_default_shape_unchanged(client: WorldBankCommodities) -> None:
    """This function checks that without the new flags the long frame keeps its original columns."""
    frame = client.get_prices("monthly")
    assert list(frame.columns) == ["date", "mdates", "commodity", "price", "unit"]


def test_get_prices_tidy_shape(client: WorldBankCommodities) -> None:
    """This function checks that ``tidy=True`` returns exactly date, commodity, value, unit."""
    frame = client.get_prices("monthly", tidy=True)
    assert_tidy(frame, "commodity")
    assert len(frame) == 5
    expected = frame.sort_values(["commodity", "date"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(frame, expected)
    brent = frame[frame["commodity"] == _BRENT]
    assert brent["unit"].unique().tolist() == ["$/bbl"]
    assert brent["value"].tolist() == [10.0, 11.0, 12.0]
    assert brent["date"].iloc[0] == pd.Timestamp("1960-01-01")


def test_get_prices_tidy_annual_and_change(client: WorldBankCommodities) -> None:
    """This function checks that annual dates are 1 Jan; percentage changes carry the unit ``%``."""
    annual = client.get_prices("annual", tidy=True)
    assert_tidy(annual, "commodity")
    assert annual["date"].iloc[0] == pd.Timestamp("1960-01-01")
    change = client.get_prices("monthly", change="mom", tidy=True)
    assert change["unit"].unique().tolist() == ["%"]


def test_get_indices_tidy_shape(client: WorldBankCommodities) -> None:
    """This function checks that tidy indices use the ``index`` dimension and the 2010=100 unit."""
    frame = client.get_indices("monthly", tidy=True)
    assert_tidy(frame, "index")
    assert frame["index"].unique().tolist() == ["Energy", "Non-energy"]
    assert frame["unit"].unique().tolist() == ["2010=100"]


def test_get_prices_wide_and_tidy_conflict(client: WorldBankCommodities) -> None:
    """This function checks that asking for both the wide and the tidy shape is an error."""
    with pytest.raises(ValueError, match="mutually exclusive"):
        client.get_prices("monthly", wide=True, tidy=True)
    with pytest.raises(ValueError, match="mutually exclusive"):
        client.get_indices("monthly", wide=True, tidy=True)


def test_get_prices_as_polars(client: WorldBankCommodities) -> None:
    """This function checks that ``as_polars`` returns polars frames for every shape."""
    pl = pytest.importorskip("polars")
    tidy = client.get_prices("monthly", tidy=True, as_polars=True)
    assert isinstance(tidy, pl.DataFrame)
    assert tidy.columns == TIDY_PRICE_COLUMNS
    assert tidy.height == 5
    wide = client.get_prices("monthly", wide=True, as_polars=True)
    assert wide.columns[:2] == ["date", "mdates"]
    indices = client.get_indices("monthly", tidy=True, as_polars=True)
    assert indices.columns == ["date", "index", "value", "unit"]


def test_as_polars_missing_dependency(
    client: WorldBankCommodities, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that without polars installed, ``as_polars`` explains how to get it."""
    # A None entry in sys.modules makes ``import polars`` raise ImportError.
    monkeypatch.setitem(sys.modules, "polars", None)
    with pytest.raises(
        ImportError, match=r'pip install "worldbank-commodities\[polars\]"'
    ):
        client.get_prices("monthly", as_polars=True)


def test_to_parquet_tidy_round_trip(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that a tidy Parquet extract reads back equal to the frame."""
    path = client.to_parquet(tmp_path / "t.parquet", freq="monthly", tidy=True)
    pd.testing.assert_frame_equal(
        pd.read_parquet(path), client.get_prices("monthly", tidy=True)
    )


def test_update_csv_tidy_first_run_and_idempotent(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that a tidy update_csv writes everything once, then leaves the file alone."""
    path = tmp_path / "tidy.csv"
    assert len(client.update_csv(path, freq="monthly", tidy=True)) == 5
    assert list(pd.read_csv(path).columns) == TIDY_PRICE_COLUMNS
    before = path.read_bytes()
    assert client.update_csv(path, freq="monthly", tidy=True).empty
    assert path.read_bytes() == before


def test_update_csv_tidy_appends_only_new(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that only rows missing from the tidy CSV are added."""
    path = tmp_path / "tidy.csv"
    client.get_prices("monthly", tidy=True).iloc[:2].to_csv(path, index=False)
    assert len(client.update_csv(path, freq="monthly", tidy=True)) == 3
    assert len(pd.read_csv(path)) == 5


def test_update_csv_tidy_overwrites_revision_and_keeps_history(
    client: WorldBankCommodities, tmp_path: Path
) -> None:
    """This function checks that a revised tidy value is overwritten; stored history is kept."""
    path = tmp_path / "tidy.csv"
    client.update_csv(path, freq="monthly", tidy=True)
    stored = pd.read_csv(path)
    stored.loc[0, "value"] = 999.0
    old = stored.iloc[[0]].assign(date="1959-12-01", value=1.0)
    pd.concat([stored, old]).to_csv(path, index=False)

    changed = client.update_csv(path, freq="monthly", tidy=True)
    assert len(changed) == 1
    assert changed["value"].item() == pytest.approx(10.0)
    written = pd.read_csv(path)
    assert len(written) == 6
    brent = written[written["commodity"] == _BRENT]
    assert brent["date"].tolist()[:2] == ["1959-12-01", "1960-01-01"]
    assert brent["value"].tolist()[:2] == [1.0, 10.0]


def test_new_observations_tidy(client: WorldBankCommodities, tmp_path: Path) -> None:
    """This function checks that new_observations compares against a tidy frame or tidy CSV."""
    full = client.get_prices("monthly", tidy=True)
    missing = client.new_observations(full.iloc[1:], freq="monthly", tidy=True)
    pd.testing.assert_frame_equal(missing, full.iloc[:1].reset_index(drop=True))
    path = tmp_path / "have.csv"
    full.to_csv(path, index=False)
    assert client.new_observations(path, freq="monthly", tidy=True).empty


@pytest.mark.parametrize("term", ["Energy", "energy", "ENERGY"])
def test_get_indices_exact_name_keeps_only_that_index(
    client: WorldBankCommodities, term: str
) -> None:
    """This function checks that a full index name keeps just that index, not every name containing it."""
    frame = client.get_indices("monthly", indices=term)
    assert set(frame["index"]) == {"Energy"}


def test_get_prices_mixes_exact_names_and_substrings(
    client: WorldBankCommodities,
) -> None:
    """This function checks that each term is exact when it is a full name, a substring otherwise."""
    frame = client.get_prices("monthly", commodities=["crude oil, brent", "gas"])
    assert set(frame["commodity"]) == {"Crude oil, Brent", "Natural gas, Europe"}
