"""Persistence for monedas.

The module functions take the caller's open connection, so a bet and its stake,
or a ruling and its fine, commit together or not at all. Every one of them
checks :func:`may_play` first: somebody who used ``/forget`` or ``/progreso
off`` has no wallet, and nothing here will open one for them.
"""

from __future__ import annotations

from datetime import date, datetime

import aiosqlite

from statisbot.db.connection import Database
from statisbot.db.quests import QuestRepository
from statisbot.domain.coins import (
    DAILY_ALLOWANCE,
    DUEL_REWARD,
    DUEL_REWARD_WINDOW,
    WELCOME_GRANT,
    Movement,
    Reason,
    Wallet,
)
from statisbot.domain.duels import DuelOutcome
from statisbot.domain.time import iso_utc


async def may_play(connection: aiosqlite.Connection, chat_id: int, user_id: int) -> bool:
    cursor = await connection.execute(
        """
        SELECT 1 WHERE NOT EXISTS (
            SELECT 1 FROM user_prefs
            WHERE chat_id = ? AND user_id = ? AND key = 'progression' AND value = 'off'
        ) AND NOT EXISTS (
            SELECT 1 FROM users WHERE chat_id = ? AND user_id = ? AND opted_out = 1
        )
        """,
        (chat_id, user_id, chat_id, user_id),
    )
    return await cursor.fetchone() is not None


async def open_wallet(
    connection: aiosqlite.Connection, chat_id: int, user_id: int, now: datetime
) -> int | None:
    """The balance, creating the wallet with its welcome grant. None if they opted out."""
    if not await may_play(connection, chat_id, user_id):
        return None
    cursor = await connection.execute(
        """
        INSERT INTO wallets (chat_id, user_id, balance, updated_at) VALUES (?, ?, ?, ?)
        ON CONFLICT (chat_id, user_id) DO NOTHING
        """,
        (chat_id, user_id, WELCOME_GRANT, iso_utc(now)),
    )
    if cursor.rowcount > 0:
        await _record(connection, chat_id, user_id, WELCOME_GRANT, Reason.WELCOME, None, now)
    cursor = await connection.execute(
        "SELECT balance FROM wallets WHERE chat_id = ? AND user_id = ?",
        (chat_id, user_id),
    )
    row = await cursor.fetchone()
    assert row is not None
    return int(row["balance"])


async def credit(
    connection: aiosqlite.Connection,
    chat_id: int,
    user_id: int,
    amount: int,
    reason: Reason,
    now: datetime,
    *,
    ref: str | None = None,
) -> bool:
    """Pay ``amount``. False if they opted out or ``ref`` was already paid."""
    if amount <= 0 or await open_wallet(connection, chat_id, user_id, now) is None:
        return False
    if not await _record(connection, chat_id, user_id, amount, reason, ref, now):
        return False
    await _add(connection, chat_id, user_id, amount, now)
    return True


async def debit(
    connection: aiosqlite.Connection,
    chat_id: int,
    user_id: int,
    amount: int,
    reason: Reason,
    now: datetime,
) -> int:
    """Take up to ``amount``, never below zero. Returns what was really taken."""
    balance = await open_wallet(connection, chat_id, user_id, now)
    taken = min(amount, balance or 0)
    if taken <= 0:
        return 0
    await _record(connection, chat_id, user_id, -taken, reason, None, now)
    await _add(connection, chat_id, user_id, -taken, now)
    return taken


async def transfer(
    connection: aiosqlite.Connection,
    chat_id: int,
    payer: int,
    payee: int,
    amount: int,
    reason: Reason,
    now: datetime,
) -> int:
    """Move up to ``amount``. Nothing moves unless both sides have a wallet."""
    if await open_wallet(connection, chat_id, payee, now) is None:
        return 0
    taken = await debit(connection, chat_id, payer, amount, reason, now)
    await credit(connection, chat_id, payee, taken, reason, now)
    return taken


async def _record(
    connection: aiosqlite.Connection,
    chat_id: int,
    user_id: int,
    amount: int,
    reason: Reason,
    ref: str | None,
    now: datetime,
) -> bool:
    cursor = await connection.execute(
        """
        INSERT INTO coin_ledger (chat_id, user_id, amount, reason, ref, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT (chat_id, user_id, reason, ref) DO NOTHING
        """,
        (chat_id, user_id, amount, reason.value, ref, iso_utc(now)),
    )
    return cursor.rowcount > 0


async def _add(
    connection: aiosqlite.Connection, chat_id: int, user_id: int, amount: int, now: datetime
) -> None:
    await connection.execute(
        "UPDATE wallets SET balance = balance + ?, updated_at = ? "
        "WHERE chat_id = ? AND user_id = ?",
        (amount, iso_utc(now), chat_id, user_id),
    )


class CoinRepository:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._quests = QuestRepository(db)

    async def visit(
        self, chat_id: int, user_id: int, today: date, now: datetime, *, movements: int = 5
    ) -> Wallet | None:
        """Claim today's allowance and read the wallet. None if they opted out."""
        async with self._db.transaction() as connection:
            if await open_wallet(connection, chat_id, user_id, now) is None:
                return None
            claimed = await credit(
                connection,
                chat_id,
                user_id,
                DAILY_ALLOWANCE,
                Reason.DAILY,
                now,
                ref=today.isoformat(),
            )
            balance = await open_wallet(connection, chat_id, user_id, now)
            cursor = await connection.execute(
                """
                SELECT amount, reason FROM coin_ledger
                WHERE chat_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?
                """,
                (chat_id, user_id, movements),
            )
            rows = await cursor.fetchall()
        return Wallet(
            balance=balance or 0,
            claimed_today=claimed,
            movements=tuple(Movement(int(r["amount"]), Reason(str(r["reason"]))) for r in rows),
        )

    async def ranking(self, chat_id: int, limit: int = 10) -> list[tuple[int, int]]:
        """``(user_id, balance)``, richest first."""
        rows = await self._db.fetchall(
            "SELECT user_id, balance FROM wallets WHERE chat_id = ? "
            "ORDER BY balance DESC, user_id LIMIT ?",
            (chat_id, limit),
        )
        return [(int(row["user_id"]), int(row["balance"])) for row in rows]

    async def pay_rewards(self, chat_id: int, now: datetime) -> int:
        """Pay completed quests and recent duel wins, once each. Returns how many."""
        owed = await self._quests.uncredited_rewards(chat_id)
        wins = await self._db.fetchall(
            """
            SELECT e.user_id, e.week_start FROM duel_entries e
            JOIN duel_weeks w ON w.chat_id = e.chat_id AND w.week_start = e.week_start
            WHERE e.chat_id = ? AND e.outcome = ? AND w.settled_at >= ?
              AND NOT EXISTS (
                  SELECT 1 FROM coin_ledger c
                  WHERE c.chat_id = e.chat_id AND c.user_id = e.user_id
                    AND c.reason = ? AND c.ref = e.week_start
              )
            """,
            (
                chat_id,
                DuelOutcome.WIN.value,
                iso_utc(now - DUEL_REWARD_WINDOW),
                Reason.DUEL.value,
            ),
        )
        if not owed and not wins:
            return 0

        paid = 0
        async with self._db.transaction() as connection:
            for quest in owed:
                if await open_wallet(connection, chat_id, quest.user_id, now) is None:
                    continue
                if await self._quests.mark_credited(connection, quest, now):
                    paid += await credit(
                        connection,
                        chat_id,
                        quest.user_id,
                        quest.reward,
                        Reason.QUEST,
                        now,
                        ref=f"{quest.week_start.isoformat()}:{quest.quest.value}",
                    )
            for win in wins:
                paid += await credit(
                    connection,
                    chat_id,
                    int(win["user_id"]),
                    DUEL_REWARD,
                    Reason.DUEL,
                    now,
                    ref=str(win["week_start"]),
                )
        return paid
