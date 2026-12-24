"""
This module defines the public package interface of :mod:`worldbank_commodities`.

This package wraps the World Bank "Pink Sheet" (Commodity Markets) price data.
The client lives in :mod:`worldbank_commodities.client`, the value types in
:mod:`worldbank_commodities.models` and the command line in
:mod:`worldbank_commodities.cli`; the names most callers need are re-exported
here so that a simple
``from worldbank_commodities import WorldBankCommodities`` is enough to get
started.

Exports:
    Commodity: Immutable metadata (name and unit) for one price series.
    WorldBankCommodities: The main client for discovering, downloading and
        parsing the price workbooks.
    RATE_LIMIT: The request limit the client keeps to (one request per
        second per host; the World Bank publishes no number).
    RateLimit: The type of :data:`RATE_LIMIT`.
    RateLimitError: Raised when a faster ``requests_per_second`` is asked for.
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from worldbank_commodities.cli import main  # For re-exporting the CLI entry point
from worldbank_commodities.client import (
    RATE_LIMIT,  # For re-exporting the published request limit
    WorldBankCommodities,  # For re-exporting the client
)
from worldbank_commodities.exceptions import (
    RateLimitError,  # For re-exporting the rate-limit error
)
from worldbank_commodities.models import (
    Commodity,  # For re-exporting the series metadata type
    RateLimit,  # For re-exporting the request limit type
)

#: The package version (kept equal to pyproject.toml and CITATION.cff).
__version__ = "0.11.2"

__all__ = [
    "RATE_LIMIT",
    "Commodity",
    "RateLimit",
    "RateLimitError",
    "WorldBankCommodities",
    "main",
]
