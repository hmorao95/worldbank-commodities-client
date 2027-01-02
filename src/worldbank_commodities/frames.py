"""
This module holds reshaping helpers for the parsed Pink Sheet frames.

Pure functions, no HTTP: period bounds, name matching, the tidy shape,
polars output, key columns and numeric conversion.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For matching coarse period bounds such as "2005-Q2"
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For the frames, timestamps and numeric coercion

if TYPE_CHECKING:
    # Imported only for type checking to keep the runtime import graph small;
    # ``Iterable`` is used purely in annotations.
    from collections.abc import Iterable  # For the key column type hints

    # polars is an optional extra, imported lazily at runtime (``_as_polars``).
    import polars as pl  # For the polars return type hint


# Tokens the World Bank uses in the sheets to mean "not available"; each must be
# converted to NaN. The ellipsis shows up both as the proper Unicode character
# and as a mojibake replacement byte, depending on the workbook's encoding, so
# both are listed here.
# Coarse end bounds read as whole periods by _period_end: "2005", "2005-06",
# "2005-Q2" (also "2005Q2").
_PERIOD_RE = re.compile(
    r"(?P<year>\d{4})(?:-(?P<month>0[1-9]|1[0-2])|-?[Qq](?P<quarter>[1-4]))?"
)


_NA_TOKENS = {"", "..", "...", "…", "�", "n/a", "na", "-"}


def _period_end(value: object) -> pd.Timestamp:
    """
    This function returns the last day of the period an inclusive ``end`` bound names.

    A bound is a period: ``"2005"`` runs through 2005-12-31, ``"2005-06"``
    through 2005-06-30 and ``"2005-Q2"`` (or ``"2005Q2"``) through 2005-06-30.
    Anything else (a day such as ``"2005-06-15"``, or another format pandas
    understands) is parsed by :func:`pandas.to_datetime` and kept as is. A start
    bound needs no helper: pandas already reads ``"2005"`` as its first day.

    Args:
        value (object): The bound; a bare int such as ``2005`` (as python-fire
            passes it) is read as text, i.e. as that year.

    Returns:
        pd.Timestamp: Midnight of the period's last day.
    """
    text = str(value).strip()
    match = _PERIOD_RE.fullmatch(text)
    if match is None:
        return pd.Timestamp(pd.to_datetime(text))
    if match["quarter"]:
        freq = "Q"
    elif match["month"]:
        freq = "M"
    else:
        freq = "Y"
    period = pd.Period(text.upper().replace("-Q", "Q"), freq=freq)
    return period.end_time.normalize()


def _to_tidy(long: pd.DataFrame, *, dim: str) -> pd.DataFrame:
    """
    This function reshapes a long prices/indices frame into the standard tidy shape.

    The Pink Sheet has no series codes, so the workbook's series name is the
    one dimension (``commodity`` or ``index``). ``value`` is the observation
    and ``unit`` the unit from the workbook header (``"%"`` for percentage
    changes); the monthly ``mdates`` label is dropped.

    Args:
        long (pd.DataFrame): A long frame with ``date``, ``dim``, a value
            column (``price`` or ``value``) and ``unit``.
        dim (str): The series-name column, kept as the dimension.

    Returns:
        pd.DataFrame: Columns ``date``, ``dim``, ``value`` (float64) and
        ``unit`` (string, ``<NA>`` when blank), sorted by ``dim`` then date.
    """
    value_col = "price" if "price" in long.columns else "value"
    unit = long["unit"].astype("string")
    tidy = pd.DataFrame(
        {
            "date": pd.to_datetime(long["date"]).astype("datetime64[ns]"),
            dim: long[dim].astype("string"),
            "value": pd.to_numeric(long[value_col], errors="coerce").astype("float64"),
            # A blank unit string carries no information, so treat it as missing.
            "unit": unit.mask(unit.eq("")),
        }
    )
    return tidy.sort_values([dim, "date"], kind="stable").reset_index(drop=True)


def _as_polars(frame: pd.DataFrame) -> pl.DataFrame:
    """
    This function converts a pandas result to a polars DataFrame, importing polars lazily.

    polars is an optional extra, so it is only imported when a caller asks for
    ``as_polars=True``. polars has no index, so a wide frame's date index is
    turned into a ``date`` column first.

    Args:
        frame (pd.DataFrame): The pandas result to convert.

    Returns:
        pl.DataFrame: ``polars.from_pandas(frame)``.

    Raises:
        ImportError: If polars is not installed.
    """
    try:
        import polars as pl  # For converting to polars, imported only when asked
    except ImportError as exc:
        msg = (
            "polars is not installed; install it with "
            'pip install "worldbank-commodities[polars]"'
        )
        raise ImportError(msg) from exc
    if isinstance(frame.index, pd.DatetimeIndex):
        frame = frame.reset_index()
    return pl.from_pandas(frame)


def _key_strings(frame: pd.DataFrame, key_cols: Iterable[str]) -> pd.DataFrame:
    """
    This function renders a frame's key columns as comparable strings.

    A CSV round-trip changes dtypes (a date comes back as text), so both sides
    of a key comparison are cast to strings first; ``date`` is normalised to
    one ISO format and missing values to ``""``.

    Args:
        frame (pd.DataFrame): A fetched or stored long frame.
        key_cols (Iterable[str]): The identifying columns.

    Returns:
        pd.DataFrame: The key columns as plain strings, same index as ``frame``.
    """
    out = pd.DataFrame(index=frame.index)
    for col in key_cols:
        series = frame[col]
        if col == "date":
            series = pd.to_datetime(series, format="ISO8601").dt.strftime(
                "%Y-%m-%dT%H:%M:%S"
            )
        out[col] = series.astype("string").fillna("").astype(str)
    return out


def _to_numeric(col: pd.Series) -> pd.Series:
    """
    This function coerces a column to float, mapping the World Bank's NA tokens to NaN.

    The price cells contain a handful of sentinel strings (see
    :data:`_NA_TOKENS`) that mean "not available". These are replaced with
    ``None`` before numeric conversion so pandas does not choke on them or keep
    the column as ``object`` dtype.

    Args:
        col (pd.Series): A raw column that may mix real numbers with the NA
            sentinel strings.

    Returns:
        pd.Series: The column as floats, with sentinels and any other
        unparseable values represented as NaN.
    """
    # Map known "not available" sentinels to None first, then let pandas coerce
    # everything else to numeric (turning any remaining junk into NaN).
    cleaned = col.map(
        lambda v: (
            None if (isinstance(v, str) and v.strip().lower() in _NA_TOKENS) else v
        )
    )
    return pd.to_numeric(cleaned, errors="coerce")


def _name_mask(names: pd.Series, wanted: Iterable[str]) -> pd.Series:
    """
    This function flags the series whose name matches any of the wanted terms.

    Matching is case-insensitive. A term equal to a full series name keeps just
    that series, so ``"Tin"`` is not also Platinum and ``"Energy"`` is not also
    ``"Non-energy"``. Any other term matches as a substring, so ``"crude oil"``
    keeps every crude-oil series.

    Args:
        names (pd.Series): The series names (the ``commodity`` column).
        wanted (Iterable[str]): The filter terms.

    Returns:
        pd.Series: A boolean mask aligned with ``names``.
    """
    lower = names.str.lower()
    terms = [w.lower() for w in wanted]
    exact = set(terms) & set(lower)
    partial = [w for w in terms if w not in exact]
    return lower.isin(exact) | lower.apply(lambda name: any(w in name for w in partial))
