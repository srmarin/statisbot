"""Persistence for /porra.

A porra moves ``open -> voting -> resolved | cancelled``, or straight from open
to cancelled. Stakes are taken when the bet is placed, in the same transaction,
and :func:`_settle` is the only way out: it pays or refunds every bet and
flips the status together, so coins are never lost or paid twice.
"""

from __future__ import annotations

import json
from datetime import datetime

import aiosqlite

from statisbot.db.coins import credit, debit, open_wallet
from statisbot.db.connection import Database
from statisbot.domain.coins import Reason
from statisbot.domain.porras import (
    MAX_OPEN,
    VOID,
    VOTE_WINDOW,
    Bet,
    BetResult,
    Porra,
    PorraDraft,
    PorraStatus,
    decide,
    payouts,
)
from statisbot.domain.time import iso_utc, parse_iso_utc


async def _get(connection: aiosqlite.Connection, chat_id: int, porra_id: int) -> Porra | None:
    cursor = await connection.execute(
        "SELECT * FROM porras WHERE id = ? AND chat_id = ?", (porra_id, chat_id)
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    cursor = await connection.execute(
        "SELECT user_id, option_no, stake, payout FROM porra_bets WHERE porra_id = ? "
        "ORDER BY stake DESC, user_id",
        (porra_id,),
    )
    bets = tuple(
        Bet(
            user_id=int(bet["user_id"]),
            option_no=int(bet["option_no"]),
            stake=int(bet["stake"]),
            payout=None if bet["payout"] is None else int(bet["payout"]),
        )
        for bet in await cursor.fetchall()
    )
    cursor = await connection.execute(
        "SELECT user_id, option_no FROM porra_votes WHERE porra_id = ?", (porra_id,)
    )
    votes = {int(vote["user_id"]): int(vote["option_no"]) for vote in await cursor.fetchall()}
    return Porra(
        id=int(row["id"]),
        chat_id=int(row["chat_id"]),
        creator_user_id=None if row["creator_user_id"] is None else int(row["creator_user_id"]),
        question=str(row["question"]),
        options=tuple(str(option) for option in json.loads(str(row["options"]))),
        status=PorraStatus(str(row["status"])),
        winning_option=None if row["winning_option"] is None else int(row["winning_option"]),
        message_id=None if row["message_id"] is None else int(row["message_id"]),
        closes_at=parse_iso_utc(str(row["closes_at"])),
        vote_ends_at=parse_iso_utc(str(row["vote_ends_at"])),
        bets=bets,
        votes=votes,
    )


async def _settle(
    connection: aiosqlite.Connection, porra: Porra, option: int, now: datetime
) -> Porra:
    """Pay the winners, or refund everybody for VOID, and close the porra."""
    if option == VOID:
        amounts = {bet.user_id: bet.stake for bet in porra.bets}
        reason, status, winning = Reason.REFUND, PorraStatus.CANCELLED, None
    else:
        amounts = payouts(porra.bets, option)
        reason = Reason.PAYOUT if porra.on(option) else Reason.REFUND
        status, winning = PorraStatus.RESOLVED, option
    for bet in porra.bets:
        amount = amounts.get(bet.user_id, 0)
        await credit(connection, porra.chat_id, bet.user_id, amount, reason, now)
        await connection.execute(
            "UPDATE porra_bets SET payout = ? WHERE porra_id = ? AND user_id = ?",
            (amount, porra.id, bet.user_id),
        )
    await connection.execute(
        "UPDATE porras SET status = ?, winning_option = ?, closed_at = ? WHERE id = ?",
        (status.value, winning, iso_utc(now), porra.id),
    )
    await connection.execute("DELETE FROM porra_votes WHERE porra_id = ?", (porra.id,))
    settled = await _get(connection, porra.chat_id, porra.id)
    assert settled is not None
    return settled


class PorraRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def create(
        self, chat_id: int, creator_user_id: int, draft: PorraDraft, now: datetime
    ) -> Porra | None:
        """None when the chat already has MAX_OPEN porras on the go."""
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO porras (
                    chat_id, creator_user_id, question, options,
                    created_at, closes_at, vote_ends_at
                )
                SELECT ?, ?, ?, ?, ?, ?, ?
                WHERE (
                    SELECT COUNT(*) FROM porras
                    WHERE chat_id = ? AND status IN ('open', 'voting')
                ) < ?
                """,
                (
                    chat_id,
                    creator_user_id,
                    draft.question,
                    json.dumps(draft.options, ensure_ascii=False),
                    iso_utc(now),
                    iso_utc(draft.closes_at),
                    iso_utc(draft.closes_at + VOTE_WINDOW),
                    chat_id,
                    MAX_OPEN,
                ),
            )
            if cursor.rowcount <= 0:
                return None
            return await _get(connection, chat_id, int(cursor.lastrowid or 0))

    async def get(self, chat_id: int, porra_id: int) -> Porra | None:
        async with self._db.reader() as connection:
            return await _get(connection, chat_id, porra_id)

    async def active(self, chat_id: int) -> list[Porra]:
        rows = await self._db.fetchall(
            "SELECT id FROM porras WHERE chat_id = ? AND status IN ('open', 'voting') ORDER BY id",
            (chat_id,),
        )
        found = [await self.get(chat_id, int(row["id"])) for row in rows]
        return [porra for porra in found if porra is not None]

    async def set_message_id(self, porra_id: int, message_id: int) -> None:
        await self._db.execute(
            "UPDATE porras SET message_id = ? WHERE id = ?", (message_id, porra_id)
        )

    async def bet(
        self,
        chat_id: int,
        porra_id: int,
        user_id: int,
        option_no: int,
        amount: int | None,
        now: datetime,
    ) -> tuple[BetResult, int]:
        """Add to a member's stake; ``amount`` None is all in.

        Returns the result and the total now riding on it. One side per member:
        betting on both would only be a way to move the odds.
        """
        async with self._db.transaction() as connection:
            porra = await _get(connection, chat_id, porra_id)
            if (
                porra is None
                or porra.status is not PorraStatus.OPEN
                or porra.closes_at <= now
                or not 0 <= option_no < len(porra.options)
            ):
                return BetResult.CLOSED, 0
            current = next((bet for bet in porra.bets if bet.user_id == user_id), None)
            riding = current.stake if current is not None else 0
            if current is not None and current.option_no != option_no:
                return BetResult.OTHER_SIDE, riding
            balance = await open_wallet(connection, chat_id, user_id, now)
            if balance is None:
                return BetResult.NO_WALLET, 0
            stake = balance if amount is None else amount
            if stake <= 0 or stake > balance:
                return BetResult.BROKE, riding
            await debit(connection, chat_id, user_id, stake, Reason.BET, now)
            await connection.execute(
                """
                INSERT INTO porra_bets (porra_id, chat_id, user_id, option_no, stake, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (porra_id, user_id) DO UPDATE SET
                    stake = porra_bets.stake + excluded.stake, updated_at = excluded.updated_at
                """,
                (porra_id, chat_id, user_id, option_no, stake, iso_utc(now)),
            )
        return BetResult.PLACED, riding + stake

    async def close_betting(self, chat_id: int, porra_id: int, now: datetime) -> Porra | None:
        """Stop the bets, once. With nobody on the other side it is called off."""
        async with self._db.transaction() as connection:
            porra = await _get(connection, chat_id, porra_id)
            if porra is None or porra.status is not PorraStatus.OPEN:
                return None
            if len({bet.option_no for bet in porra.bets}) < 2:
                return await _settle(connection, porra, VOID, now)
            await connection.execute(
                "UPDATE porras SET status = ?, vote_ends_at = ? WHERE id = ?",
                (PorraStatus.VOTING.value, iso_utc(now + VOTE_WINDOW), porra_id),
            )
            return await _get(connection, chat_id, porra_id)

    async def cancel(
        self, chat_id: int, porra_id: int, user_id: int, now: datetime, *, is_admin: bool
    ) -> Porra | None:
        """Call off an open porra. None if it is not theirs to call off.

        The creator may only while nobody else has bet, so that "I was losing"
        is not a reason. An admin always may.
        """
        async with self._db.transaction() as connection:
            porra = await _get(connection, chat_id, porra_id)
            if porra is None or not porra.active:
                return None
            own = (
                porra.creator_user_id == user_id
                and porra.status is PorraStatus.OPEN
                and all(bet.user_id == user_id for bet in porra.bets)
            )
            if not own and not is_admin:
                return None
            return await _settle(connection, porra, VOID, now)

    async def vote(
        self, chat_id: int, porra_id: int, user_id: int, option_no: int, now: datetime
    ) -> Porra | None:
        """Record a vote and settle if it decides the result. None if not voting."""
        async with self._db.transaction() as connection:
            porra = await _get(connection, chat_id, porra_id)
            if porra is None or porra.status is not PorraStatus.VOTING:
                return None
            if option_no != VOID and not 0 <= option_no < len(porra.options):
                return None
            await connection.execute(
                """
                INSERT INTO porra_votes (porra_id, chat_id, user_id, option_no, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (porra_id, user_id) DO UPDATE SET
                    option_no = excluded.option_no, updated_at = excluded.updated_at
                """,
                (porra_id, chat_id, user_id, option_no, iso_utc(now)),
            )
            porra = await _get(connection, chat_id, porra_id)
            assert porra is not None
            result = decide(porra)
            return porra if result is None else await _settle(connection, porra, result, now)

    async def finish_vote(self, chat_id: int, porra_id: int, now: datetime) -> Porra | None:
        """The vote ran out of time: settle with whatever there is."""
        async with self._db.transaction() as connection:
            porra = await _get(connection, chat_id, porra_id)
            if porra is None or porra.status is not PorraStatus.VOTING:
                return None
            result = decide(porra, final=True)
            return await _settle(connection, porra, VOID if result is None else result, now)

    async def due(self, now: datetime) -> list[tuple[int, int, PorraStatus]]:
        """``(chat_id, id, status)`` of every porra whose current phase is over."""
        stamp = iso_utc(now)
        rows = await self._db.fetchall(
            """
            SELECT chat_id, id, status FROM porras
            WHERE (status = 'open' AND closes_at <= ?)
               OR (status = 'voting' AND vote_ends_at <= ?)
            ORDER BY id
            """,
            (stamp, stamp),
        )
        return [(int(r["chat_id"]), int(r["id"]), PorraStatus(str(r["status"]))) for r in rows]
