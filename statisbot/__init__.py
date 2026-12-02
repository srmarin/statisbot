"""Statisbot: statistics for a small Telegram group."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("statisbot")
except PackageNotFoundError:  # running from a source checkout
    __version__ = "0+unknown"

__all__ = ["__version__"]
