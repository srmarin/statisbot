"""/sobrevive and /perfil in the group: nobody loses coins or is left waiting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from telegram import Chat, Message, Update, User
from telegram.error import BadRequest, TelegramError
from telegram.ext import ExtBot

from statisbot.bot import build_application
from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.connection import Database
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.profiles import ProfileRepository
from statisbot.db.survival import SurvivalRepository
from statisbot.domain.coins import WELCOME_GRANT
from statisbot.domain.survival import (
    ANTE,
    JUDGING_TIMEOUT,
    MAX_PLAN,
    OPEN_FOR,
    Game,
    Scenario,
    SurvivalStatus,
)
from statisbot.handlers.profiles import ADMINS_ONLY_TEXT, OPTED_OUT_TEXT, ProfileHandlers
from statisbot.handlers.survival import (
    CLOSED_ALERT,
    INVENTING_TEXT,
    LATE_TEXT,
    LIVE_TEXT,
    NOT_YOURS_ALERT,
    TOO_FEW_ALERT,
    SurvivalHandlers,
)
from tests.test_games import (
    ADMIN,
    ANA,
    CHAT_ID,
    EVA,
    LUIS,
    NAMES,
    NOW,
    Context,
    FakeBot,
    FakeLLM,
    at,
    balance,
    build,
    click,
    command,
    person,
)

BOT_ID = 777
MESS = {"titulo": "El <router> maldito", "marron": "Son las tres y el router echa humo."}


def verdict(**alive: bool) -> dict[str, Any]:
    return {
        "destinos": [
            {"jugador": label, "vive": lives, "historia": f"{label} & su plan"}
            for label, lives in alive.items()
        ],
        "mejor": "J1",
        "epilogo": "Fin.",
    }


class Bot(FakeBot):
    id = BOT_ID

    def __init__(self, *, refuse_sends_after: int | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.refuse_sends_after = refuse_sends_after

    async def send_message(self, **kwargs: Any) -> Any:
        if self.refuse_sends_after is not None and len(self.sent) >= self.refuse_sends_after:
            raise BadRequest("not enough rights")
        return await super().send_message(**kwargs)


class Reply:
    """Somebody's answer to a message."""

    def __init__(self, text: str, to: int | None, *, sender: int = BOT_ID) -> None:
        self.text = text
        self.message_id = 5000
        self.sender_chat: Any = None
        self.reactions: list[str] = []
        self.texts: list[str] = []
        self.reply_to_message = SimpleNamespace(message_id=to, from_user=SimpleNamespace(id=sender))

    async def set_reaction(self, emoji: str) -> None:
        self.reactions.append(emoji)
        raise TelegramError("reactions are off here")

    async def reply_text(self, text: str, **kwargs: Any) -> None:
        self.texts.append(text)


class Table:
    """One chat, its handlers and everything the bot did."""

    def __init__(self, app: AppContext, bot: Bot | None = None) -> None:
        self.app = app
        self.handlers = SurvivalHandlers(app)
        self.games = SurvivalRepository(app.db)
        self.bot = bot or Bot()
        self.context: Any = Context(bot=self.bot)

    async def start(self, user_id: int = ANA, *args: str) -> Any:
        self.context.args = list(args)
        update = command(user_id)
        await self.handlers.survive(update, self.context)
        await self.context.drain()
        return update

    async def send(self, user_id: int, message: Reply, *, is_bot: bool = False) -> Reply:
        user = person(user_id)
        user.is_bot = is_bot
        update: Any = SimpleNamespace(
            effective_chat=SimpleNamespace(id=CHAT_ID),
            effective_user=user,
            effective_message=message,
        )
        await self.handlers.plan_reply(update, self.context)
        return message

    async def plan(self, user_id: int, text: str) -> Reply:
        live = await self.games.active(CHAT_ID)
        assert live is not None
        return await self.send(user_id, Reply(text, live.message_id))

    async def press(self, user_id: int, game_id: int = 1) -> str | None:
        update = click(user_id, f"sv:{game_id}:close")
        await self.handlers.callback(update, self.context)
        answer: str | None = update.callback_query.answers[0]
        return answer

    async def tick(self) -> None:
        await self.handlers.tick(self.context)
        await self.context.drain()

    async def game(self, game_id: int = 1) -> Game:
        game = await self.games.get(game_id)
        assert game is not None
        return game


async def test_a_game_from_start_to_finish(db: Database, tmp_path: Path) -> None:
    llm = FakeLLM(MESS, verdict(J1=True, J2=False))
    table = Table(build(db, tmp_path, llm))

    await table.start(ANA, "routers", "y", "humo")
    assert "routers y humo" in llm.prompts[0]
    card_id, card, markup = table.bot.edited[0]
    assert "El &lt;router&gt; maldito" in card
    assert markup.inline_keyboard[0][0].callback_data == "sv:1:close"
    assert (await table.game()).message_id == card_id == 1001

    first = await table.plan(ANA, "Apago la luz")
    await table.plan(LUIS, "x" * (MAX_PLAN + 50))
    await table.plan(ANA, "Huyo por la ventana")
    assert first.reactions and first.texts == []  # a refused reaction is no drama
    assert "Ana" in table.bot.edited[-1][1] and "Luis" in table.bot.edited[-1][1]
    plans = {entry.user_id: entry.plan for entry in (await table.game()).entries}
    assert plans == {ANA: "Huyo por la ventana", LUIS: "x" * MAX_PLAN}
    assert await balance(db, ANA) == WELCOME_GRANT - ANTE

    at(table.app, NOW + timedelta(minutes=3))
    before = table.bot.edited[-1][1]
    await table.tick()
    assert (await table.game()).status is SurvivalStatus.OPEN
    assert table.bot.edited[-1][1] != before  # fewer minutes left
    assert table.bot.edited[-1][2] is not None

    at(table.app, NOW + OPEN_FOR)
    await table.tick()
    await table.tick()

    assert "Huyo por la ventana" in llm.prompts[1] and "Apago la luz" not in llm.prompts[1]
    assert len(table.bot.sent) == 2  # the card and the result, once
    result = table.bot.sent[1][0]
    assert "Ana" in result and "&amp; su plan" in result
    last_id, closed, buttons = table.bot.edited[-1]
    assert last_id == card_id and "cerrada" in closed and buttons is None
    assert "echa humo" in closed
    assert await balance(db, ANA) == WELCOME_GRANT + ANTE
    assert await balance(db, LUIS) == WELCOME_GRANT - ANTE

    ranking = await table.start(EVA, "ranking")
    assert "Ana" in ranking.effective_message.texts[0]


async def test_only_people_replying_to_the_card_play(db: Database, tmp_path: Path) -> None:
    llm = FakeLLM(MESS)
    table = Table(build(db, tmp_path, llm))
    await table.start()
    edits = len(table.bot.edited)

    anonymous = Reply("plan", 1001)
    anonymous.sender_chat = SimpleNamespace(id=CHAT_ID)
    ignored = [
        await table.send(LUIS, Reply("jaja", 42)),
        await table.send(LUIS, Reply("jaja", 1001, sender=EVA)),
        await table.send(LUIS, anonymous),
        await table.send(LUIS, Reply("plan", 1001), is_bot=True),
    ]
    assert all(message.reactions == [] and message.texts == [] for message in ignored)

    await table.app.users.set_opted_out(CHAT_ID, EVA, "x", None, True)
    assert "/forget" in (await table.plan(EVA, "plan")).texts[0]
    refused = await table.start(EVA)
    assert "/forget" in refused.effective_message.texts[0]

    assert (await table.game()).entries == ()
    assert len(table.bot.edited) == edits and len(llm.prompts) == 1


async def test_a_second_game_is_refused_before_paying_for_it(db: Database, tmp_path: Path) -> None:
    llm = FakeLLM(MESS)
    table = Table(build(db, tmp_path, llm))
    for _ in range(2):  # at once
        await table.handlers.survive(command(ANA), table.context)  # type: ignore[arg-type]
    await table.context.drain()
    await table.start(LUIS)
    assert len(llm.prompts) == 1
    assert [text for text, _ in table.bot.sent] == [INVENTING_TEXT, LIVE_TEXT]


async def test_a_game_created_meanwhile_wins(db: Database, tmp_path: Path) -> None:
    table = Table(build(db, tmp_path))

    class Slow(FakeLLM):
        async def play(self, **kwargs: Any) -> str | None:
            await table.games.create(CHAT_ID, LUIS, Scenario("a", "b"), NOW + OPEN_FOR, NOW)
            return await super().play(**kwargs)

    table.app.summarizer = Slow(MESS)
    await table.start()
    assert table.bot.edited[-1][1] == LIVE_TEXT


async def test_a_failed_invention_says_so_and_frees_the_chat(db: Database, tmp_path: Path) -> None:
    table = Table(build(db, tmp_path, FakeLLM(None, MESS)))
    await table.start()
    assert table.bot.edited[0][0] == 1001 and table.bot.edited[0][2] is None
    assert await table.games.active(CHAT_ID) is None
    await table.start()
    assert await table.games.active(CHAT_ID) is not None


async def test_a_game_whose_card_cannot_be_posted_is_cancelled(
    db: Database, tmp_path: Path
) -> None:
    bot = Bot(refuse_edits=True, refuse_sends_after=1)
    table = Table(build(db, tmp_path, FakeLLM(MESS)), bot)
    await table.start()
    assert (await table.game()).status is SurvivalStatus.CANCELLED


async def test_who_may_close_and_when(db: Database, tmp_path: Path) -> None:
    table = Table(build(db, tmp_path, FakeLLM(MESS, verdict(J1=False, J2=True))))
    await table.start(ANA)
    await table.plan(LUIS, "corro")

    assert await table.press(ANA) == TOO_FEW_ALERT
    assert (await table.game()).status is SurvivalStatus.OPEN
    await table.plan(EVA, "salto")
    assert await table.press(LUIS) == NOT_YOURS_ALERT
    at(table.app, NOW + OPEN_FOR - timedelta(seconds=5))
    assert await table.press(ADMIN) is None

    # The clock runs out while the judge thinks, and the creator insists.
    at(table.app, NOW + OPEN_FOR)
    await table.handlers.tick(table.context)
    assert await table.press(ANA) == CLOSED_ALERT
    assert (await table.plan(ANA, "yo también")).texts == [LATE_TEXT]
    await table.context.drain()
    assert len(table.bot.sent) == 2
    assert await balance(db, EVA) == WELCOME_GRANT + ANTE


@pytest.mark.parametrize("failure", ["no json", "exception", "too few"])
async def test_every_bad_ending_refunds_and_is_announced(
    db: Database, tmp_path: Path, failure: str
) -> None:
    class Broken(FakeLLM):
        async def play(self, **kwargs: Any) -> str | None:
            if self.prompts and failure == "exception":
                raise RuntimeError("boom")
            return await super().play(**kwargs)

    table = Table(build(db, tmp_path, Broken(MESS, "no sé", "no sé")))
    await table.start()
    await table.plan(ANA, "corro")
    if failure != "too few":
        await table.plan(LUIS, "salto")
    at(table.app, NOW + OPEN_FOR)
    await table.tick()

    assert (await table.game()).status is SurvivalStatus.CANCELLED
    assert await balance(db, ANA) == WELCOME_GRANT
    assert len(table.bot.sent) == 2
    assert table.bot.edited[-1][2] is None


@pytest.mark.parametrize("leavers", [[LUIS], [ANA, LUIS]])
async def test_leaving_while_being_judged_does_not_lose_the_result(
    db: Database, tmp_path: Path, leavers: list[int]
) -> None:
    class Leaving(FakeLLM):
        async def play(self, **kwargs: Any) -> str | None:
            if self.prompts:
                for user_id in leavers:
                    await PrivacyRepository(db).forget_user([CHAT_ID], user_id, now=NOW)
            return await super().play(**kwargs)

    table = Table(build(db, tmp_path, Leaving(MESS, verdict(J1=True, J2=True))))
    await table.start()
    await table.plan(ANA, "corro")
    await table.plan(LUIS, "salto")
    await table.press(ADMIN)
    await table.context.drain()
    assert (await table.game()).status is SurvivalStatus.FINISHED
    assert len(table.bot.sent) == 2
    assert "Luis" not in table.bot.sent[1][0]


async def test_a_game_left_judging_is_cancelled_even_if_another_fails(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = Table(build(db, tmp_path, FakeLLM(MESS)))
    monkeypatch.setattr(AppContext, "allows_chat", lambda self, chat_id: True)
    broken = await table.games.create(-200, ANA, Scenario("a", "b"), NOW, NOW)
    assert broken is not None
    await table.games.start_judging(broken.id, NOW)
    await table.start()
    await table.plan(ANA, "corro")
    await table.games.start_judging(2, NOW)
    cancel = SurvivalRepository.cancel

    async def flaky(self: SurvivalRepository, game_id: int, now: datetime) -> Game | None:
        if game_id == broken.id:
            raise RuntimeError("boom")
        return await cancel(self, game_id, now)

    monkeypatch.setattr(SurvivalRepository, "cancel", flaky)
    at(table.app, NOW + JUDGING_TIMEOUT + timedelta(seconds=1))
    await table.tick()
    assert (await table.game(2)).status is SurvivalStatus.CANCELLED
    assert await balance(db, ANA) == WELCOME_GRANT
    assert len(table.bot.sent) == 2


async def test_a_result_that_cannot_be_sent_goes_in_the_card(db: Database, tmp_path: Path) -> None:
    bot = Bot(refuse_sends_after=1)
    table = Table(build(db, tmp_path, FakeLLM(MESS, verdict(J1=True, J2=True))), bot)
    await table.start()
    await table.plan(ANA, "corro")
    await table.plan(LUIS, "salto")
    await table.press(ANA)
    await table.context.drain()
    assert (await table.game()).status is SurvivalStatus.FINISHED
    assert "&amp; su plan" in bot.edited[-1][1]


async def test_a_plan_is_also_archived_like_any_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the real application: the filters and the groups are the point."""

    async def accept(self: Any, *args: Any, **kwargs: Any) -> bool:
        return True

    for method in ("set_message_reaction", "edit_message_text", "send_message"):
        monkeypatch.setattr(ExtBot, method, accept)
    me = User(BOT_ID, "Statisbot", True, username="statisbot")
    monkeypatch.setattr(ExtBot, "bot", property(lambda self: me))
    monkeypatch.setattr(ExtBot, "id", property(lambda self: BOT_ID))

    application = build_application(
        Settings(
            telegram={"bot_token": "1:a", "allowed_chat_ids": {CHAT_ID}},
            app={"db_path": tmp_path / "wired.db"},
        )
    )
    application._initialized = True
    app: AppContext = application.bot_data["context"]
    await app.db.connect()
    try:
        games, now = SurvivalRepository(app.db), datetime.now(UTC)
        game = await games.create(CHAT_ID, ANA, Scenario("a", "b"), now + OPEN_FOR, now)
        assert game is not None
        await games.set_message_id(game.id, 50)

        chat = Chat(CHAT_ID, "supergroup")
        card = Message(50, now, chat, from_user=me, text="a")
        for index, text in enumerate(("Me escondo", "Mejor corro")):
            reply = Message(
                60 + index,
                now,
                chat,
                from_user=User(ANA, "Ana", False),
                text=text,
                reply_to_message=card,
            )
            reply.set_bot(application.bot)
            await application.process_update(Update(index, message=reply))

        played = await games.get(game.id)
        assert played is not None and [entry.plan for entry in played.entries] == ["Mejor corro"]
        assert await app.messages.count(CHAT_ID) == 2
    finally:
        await app.db.close()


# -- /perfil --------------------------------------------------------------------


async def ask(app: AppContext, user_id: int, text: str) -> str:
    update = command(user_id)
    update.effective_user.is_bot = False
    update.effective_message.text = text
    await ProfileHandlers(app).profile(update, Context())  # type: ignore[arg-type]
    return str(update.effective_message.texts[0])


async def group(db: Database, tmp_path: Path) -> AppContext:
    app = build(db, tmp_path)
    for user_id, name in NAMES.items():
        await app.users.touch(CHAT_ID, user_id, name, name.lower(), NOW)
    return app


async def test_own_profile(db: Database, tmp_path: Path) -> None:
    app, repo = await group(db, tmp_path), ProfileRepository(db)
    assert "Backend" in await ask(app, ANA, "/perfil Backend: Python & café")
    assert await repo.get(CHAT_ID, ANA) == "Backend: Python & café"
    assert "Python &amp; café" in await ask(app, ANA, "/perfil")

    update = command(LUIS)
    await ProfileHandlers(app).profiles(update, Context())  # type: ignore[arg-type]
    assert "Ana" in update.effective_message.texts[0]

    await ask(app, ANA, "/perfil borrar")
    assert await repo.all(CHAT_ID) == {}


async def test_an_admin_sets_several_profiles(db: Database, tmp_path: Path) -> None:
    app, repo = await group(db, tmp_path), ProfileRepository(db)
    await app.users.touch(CHAT_ID, 51, "Marta Gil", None, NOW)
    await app.users.touch(CHAT_ID, 52, "Marta Paz", None, NOW)
    await app.users.set_opted_out(CHAT_ID, EVA, "Eva", None, True)

    answer = await ask(
        app,
        ADMIN,
        "/perfil\n- Ana: panadera\n@luis: backend: Django\nMarta: ventas\nEva: datos\nNadie: x",
    )
    assert await repo.all(CHAT_ID) == {ANA: "panadera", LUIS: "backend: Django"}
    assert all(name in answer for name in ("Ana", "Luis", "Marta", "Eva", "Nadie"))

    # One line is enough when it names somebody, even if it is not clear who.
    await ask(app, ADMIN, "/perfil Ana: astronauta")
    await ask(app, ADMIN, "/perfil Marta: ventas")
    assert await repo.all(CHAT_ID) == {ANA: "astronauta", LUIS: "backend: Django"}
    # Otherwise it is the admin talking about themselves.
    await ask(app, ADMIN, "/perfil Infra: todo lo que arde")
    assert await repo.get(CHAT_ID, ADMIN) == "Infra: todo lo que arde"


async def test_profiles_respect_permissions_and_forget(db: Database, tmp_path: Path) -> None:
    app, repo = await group(db, tmp_path), ProfileRepository(db)
    assert await ask(app, LUIS, "/perfil Ana: payasa") == ADMINS_ONLY_TEXT
    await app.users.set_opted_out(CHAT_ID, LUIS, "Luis", None, True)
    assert await ask(app, LUIS, "/perfil fontanero") == OPTED_OUT_TEXT
    assert await repo.all(CHAT_ID) == {}
