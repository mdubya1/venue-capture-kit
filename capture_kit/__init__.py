"""venue-capture-kit: market data capture that proves its own completeness.

Standard-library Python only. See README.md for the tour.
"""

from .capture import Source, run_capture
from .config import load_config
from .http import FetchResult, RestClient, RetryPolicy
from .scorecard import SourceScore, SourceSpec, Window, render, score_day
from .store import CaptureStore

__version__ = "0.1.0"

__all__ = [
    "CaptureStore",
    "FetchResult",
    "RestClient",
    "RetryPolicy",
    "Source",
    "SourceScore",
    "SourceSpec",
    "Window",
    "load_config",
    "render",
    "run_capture",
    "score_day",
    "__version__",
]
