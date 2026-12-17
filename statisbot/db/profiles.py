"""Persistence for /perfil."""

from __future__ import annotations

from datetime import datetime

from statisbot.db.connection import Database
from statisbot.domain.profiles import Member
from statisbot.domain.time import iso_utc


class ProfileRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, chat_id: int, user_id: int) -> str | None:
        value = await self._db.scalar(
            "SELECT profile FROM member_profiles WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        return None if value is None else str(value)

    async def set(self, chat_id: int, user_id: int, profile: str, now: datetime) -> bool:
        """False, and nothing stored, for a member who used /forget.

        The check is part of the write: an admin may be saving somebody's
        profile at the very moment they leave.
        """
        changed = await self._db.execute(
            """
            INSERT INTO member_profiles (chat_id, user_id, profile, updated_at)
            SELECT ?, ?, ?, ?
            WHERE NOT EXISTS (
                SELECT 1 FROM users WHERE chat_id = ? AND user_id = ? AND opted_out = 1
            )
            ON CONFLICT (chat_id, user_id) DO UPDATE SET
                profile = excluded.profile, updated_at = excluded.updated_at
            """,
            (chat_id, user_id, profile, iso_utc(now), chat_id, user_id),
        )
        return changed > 0

    async def delete(self, chat_id: int, user_id: int) -> bool:
        deleted = await self._db.execute(
            "DELETE FROM member_profiles WHERE chat_id = ? AND user_id = ?", (chat_id, user_id)
        )
        return deleted > 0

    async def all(self, chat_id: int) -> dict[int, str]:
        rows = await self._db.fetchall(
            "SELECT user_id, profile FROM member_profiles WHERE chat_id = ? ORDER BY user_id",
            (chat_id,),
        )
        return {int(row["user_id"]): str(row["profile"]) for row in rows}

    async def members(self, chat_id: int) -> list[Member]:
        rows = await self._db.fetchall(
            "SELECT user_id, username, handle FROM users "
            "WHERE chat_id = ? AND opted_out = 0 ORDER BY user_id",
            (chat_id,),
        )
        return [
            Member(
                user_id=int(row["user_id"]),
                name=str(row["username"]),
                handle=None if row["handle"] is None else str(row["handle"]),
            )
            for row in rows
        ]
