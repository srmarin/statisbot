"""/perfil and /perfiles: what everybody does, for the games to joke about."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.db.profiles import ProfileRepository
from statisbot.domain.profiles import clean_profile, find_member, parse_profiles
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.profiles import USAGE, own_profile_text, profiles_text, saved_text

logger = logging.getLogger(__name__)

DELETED_TEXT = "🗑 Perfil borrado."
NOTHING_TO_DELETE_TEXT = "No tenías perfil. Nada que borrar."
OPTED_OUT_TEXT = "Usaste /forget, así que no guardo nada tuyo, tampoco un perfil."
ADMINS_ONLY_TEXT = (
    "Poner el perfil de otros es solo para administradores. "
    "El tuyo: <code>/perfil a qué te dedicas</code>"
)


class ProfileHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._repo = ProfileRepository(app.db)

    async def profile(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        message = update.effective_message
        # A bot here is an anonymous admin: there is nobody to describe.
        if chat_id is None or user is None or message is None or user.is_bot:
            return
        # Not context.args: they lose the line breaks of the bulk form.
        _, *rest = (message.text or "").split(maxsplit=1) or [""]
        text = rest[0].strip() if rest else ""

        if await self._is_bulk(chat_id, text):
            if not self.is_admin(update):
                await self.reply(update, ADMINS_ONLY_TEXT)
                return
            await self._save_many(update, chat_id, text)
            return

        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, OPTED_OUT_TEXT)
            return
        if not text:
            await self.reply(update, own_profile_text(await self._repo.get(chat_id, user.id)))
            return
        if text.casefold() == "borrar":
            deleted = await self._repo.delete(chat_id, user.id)
            await self.reply(update, DELETED_TEXT if deleted else NOTHING_TO_DELETE_TEXT)
            return

        own = clean_profile(text)
        if not own:
            await self.reply(update, USAGE)
            return
        now = self.app.clock.now()
        # Commands are not ingested, so this may be the first we hear of them.
        await self.app.users.touch(chat_id, user.id, user.full_name, user.username, now)
        saved = await self._repo.set(chat_id, user.id, own, now)
        await self.reply(update, own_profile_text(own) if saved else OPTED_OUT_TEXT)

    async def profiles(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return
        profiles = await self._repo.all(chat_id)
        names = await self.app.users.names(chat_id, list(profiles))
        await self.reply(update, profiles_text(profiles, names))

    async def _is_bulk(self, chat_id: int, text: str) -> bool:
        """``Backend: Python`` is somebody's own profile; ``Ana: Python`` is not.

        One line counts when its name fits a member, even if it fits several:
        an ambiguous name must be reported, not saved as the sender's profile.
        """
        pairs = parse_profiles(text)
        if len(pairs) != 1:
            return bool(pairs)
        members = await self._repo.members(chat_id)
        return any(find_member(pairs[0][0], [member]) for member in members)

    async def _save_many(self, update: Update, chat_id: int, text: str) -> None:
        members = await self._repo.members(chat_id)
        now = self.app.clock.now()
        saved: dict[int, str] = {}
        unknown: list[str] = []
        for name, profile in parse_profiles(text):
            member = find_member(name, members)
            if member is not None and await self._repo.set(chat_id, member.user_id, profile, now):
                saved[member.user_id] = member.name
            else:
                unknown.append(name)
        logger.info("chat %s: %s profiles saved, %s unmatched", chat_id, len(saved), len(unknown))
        await self.reply(update, saved_text(list(saved.values()), unknown))
