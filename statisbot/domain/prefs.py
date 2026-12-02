"""Shared preference keys.

Per-user switches live in ``user_prefs``. A key that more than one feature
reads is named here, so two games cannot disagree on what "opted in" means.
"""

from __future__ import annotations

# Opt-in for jokes and callouts at a member's expense (El Fantasma today,
# roasts later). Anything other than ``on`` means "leave me out".
JOKES_PREF = "jokes"
PREF_ON = "on"
PREF_OFF = "off"
