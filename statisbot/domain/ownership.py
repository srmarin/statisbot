"""Which tables hold personal data, and how they are purged.

This is pure metadata: no SQL, no database import. The privacy repository and
the schema guard both read it, so a new table cannot be forgotten in one place
and remembered in another.

Two kinds of user columns matter:

* ``owner_columns`` identify the row's owner. Deleting the user deletes the row.
* ``reference_columns`` merely point at a user from somebody else's row. The
  row survives, the reference is nulled, and derived data is rebuilt.

A table with a user id that is neither is a bug, and ``schema_problems`` fails
the build for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Retention(StrEnum):
    """Which window applies when retention prunes a table."""

    CONTENT = "content"  # messages and edits: app.retention_days
    LEDGER = "ledger"  # operational ledgers: 90-day floor
    STATS = "stats"  # activity/progression: app.stats_retention_days
    NEVER = "never"  # names, preferences, metadata


class DateKind(StrEnum):
    DATE = "date"  # a YYYY-MM-DD column
    TIMESTAMP = "timestamp"  # an ISO-8601 UTC instant


class TableSpecial(StrEnum):
    NONE = "none"
    EDITS = "edits"  # pre-v3 rows have no owner; delete them via their message
    USERS = "users"  # anonymise the row, never delete it


@dataclass(frozen=True, slots=True)
class TablePolicy:
    name: str
    owner_columns: tuple[str, ...] = ()
    reference_columns: tuple[str, ...] = ()
    date_column: str | None = None
    date_kind: DateKind = DateKind.DATE
    retention: Retention = Retention.CONTENT
    special: TableSpecial = TableSpecial.NONE
    chat_column: str | None = "chat_id"


# Order matters for /forget: message_edits must be deleted while the messages
# they point at still exist, so legacy rows with no owner can be matched.
TABLES: tuple[TablePolicy, ...] = (
    TablePolicy(
        name="message_edits",
        owner_columns=("user_id",),
        date_column="local_date",
        special=TableSpecial.EDITS,
    ),
    TablePolicy(
        name="messages",
        owner_columns=("user_id",),
        date_column="local_date",
    ),
    TablePolicy(
        name="activity_events",
        owner_columns=("user_id",),
        # A reply target is a reference, not ownership: another user's event
        # survives and the link is nulled, then the rollup is rebuilt.
        reference_columns=("reply_to_user_id",),
        date_column="ts_utc",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="member_daily_activity",
        owner_columns=("user_id",),
        date_column="local_date",
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="weekly_titles",
        owner_columns=("user_id",),
        date_column="week_start",
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="duel_weeks",
        # No user column: the week itself is not personal. It ages out with
        # the entries so retention never leaves an empty shell behind.
        date_column="week_start",
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="duel_entries",
        owner_columns=("user_id",),
        # The rival's row survives a member leaving; only the link is nulled.
        reference_columns=("rival_user_id",),
        date_column="week_start",
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="quest_assignments",
        owner_columns=("user_id",),
        date_column="week_start",
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="weekly_roasts",
        # Generated text about its owner: it ages out with the messages, and
        # /forget deletes it. /progreso off leaves it, like the messages.
        owner_columns=("user_id",),
        date_column="week_start",
        retention=Retention.CONTENT,
    ),
    TablePolicy(
        name="quedada_rsvps",
        # A member's answer to the open plan. Closing the plan deletes every
        # RSVP, and the plan horizon is shorter than the 90-day ledger floor,
        # so retention only ever catches an orphan.
        owner_columns=("user_id",),
        date_column="updated_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.LEDGER,
    ),
    TablePolicy(
        name="quedadas",
        # The plan belongs to the group: /forget nulls the creator and the
        # plan survives. Its place is typed text, so a past plan ages out with
        # the messages; a future one is never older than the cutoff.
        reference_columns=("creator_user_id",),
        date_column="starts_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.CONTENT,
    ),
    TablePolicy(
        name="reminders",
        # The text a member asked to be reminded of. Delivery and cancel
        # delete the row; /forget deletes it; retention prunes anything whose
        # due date is older than the message window.
        owner_columns=("user_id",),
        date_column="due_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.CONTENT,
    ),
    TablePolicy(
        name="wallets",
        # No date column: pruning a balance would take a member's coins away.
        # STATS is what makes /progreso off delete it.
        owner_columns=("user_id",),
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="coin_ledger",
        # The balance lives in wallets, so old movements can age out.
        owner_columns=("user_id",),
        date_column="created_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="trials",
        # Generated text about both parties: either one leaving deletes it.
        owner_columns=("winner_user_id", "loser_user_id"),
        reference_columns=("requester_user_id",),
        date_column="created_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.CONTENT,
    ),
    TablePolicy(
        name="trial_votes",
        # Deleted when the appeal closes; retention only catches an orphan.
        owner_columns=("user_id",),
        date_column="updated_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.LEDGER,
    ),
    TablePolicy(
        name="porra_bets",
        # Pruned with its porra (ON DELETE CASCADE), never on its own date: a
        # stake must not vanish from a bet that is still open.
        owner_columns=("user_id",),
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="porra_votes",
        owner_columns=("user_id",),
        date_column="updated_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.LEDGER,
    ),
    TablePolicy(
        name="porras",
        # The question is typed text and belongs to the group, like a quedada.
        # vote_ends_at is in the future for as long as the porra is active.
        reference_columns=("creator_user_id",),
        date_column="vote_ends_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.CONTENT,
    ),
    TablePolicy(
        name="survival_players",
        # Like porra_bets: pruned with its game, never on its own date, so an
        # ante cannot vanish from a live pot. STATS is what makes /progreso off
        # delete a member's games with their coins.
        owner_columns=("user_id",),
        retention=Retention.STATS,
    ),
    TablePolicy(
        name="survival_games",
        # Generated text that belongs to the group. It ages out with the
        # messages, and takes its players' fates with it (ON DELETE CASCADE).
        reference_columns=("creator_user_id",),
        date_column="closes_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.CONTENT,
    ),
    TablePolicy(
        name="member_profiles",
        # Set once and true for years: it lives until its owner changes it,
        # deletes it or uses /forget.
        owner_columns=("user_id",),
        date_column="updated_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.NEVER,
    ),
    TablePolicy(
        name="users",
        owner_columns=("user_id",),
        date_column="last_seen",
        # Names are the render-time lookup for durable progression. They are
        # small and are anonymised by /forget; retention does not prune them.
        retention=Retention.NEVER,
        special=TableSpecial.USERS,
    ),
    TablePolicy(
        name="user_prefs",
        owner_columns=("user_id",),
        date_column="updated_at",
        # A preference is not content. It lives while the user row does, and
        # /forget deletes it explicitly.
        retention=Retention.NEVER,
    ),
    TablePolicy(
        name="llm_usage",
        date_column="created_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.LEDGER,
        chat_column=None,
    ),
    TablePolicy(
        name="job_runs",
        date_column="run_date",
        retention=Retention.LEDGER,
        chat_column=None,
    ),
    TablePolicy(
        name="model_catalog",
        date_column="fetched_at",
        date_kind=DateKind.TIMESTAMP,
        retention=Retention.NEVER,
        chat_column=None,
    ),
    TablePolicy(name="app_meta", retention=Retention.NEVER, chat_column=None),
)

TABLES_BY_NAME: dict[str, TablePolicy] = {policy.name: policy for policy in TABLES}
