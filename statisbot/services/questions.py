"""Preguntas sin responder: questions the group let scroll away.

It reads stored messages only: no new table and no LLM. The heuristic is
deliberately simple and errs on the side of staying quiet:

* **A question** is visible, never edited, has text or a caption, ends in
  ``?`` or contains ``¿``, and has at least ``MIN_QUESTION_CHARS`` letters or
  digits, so a lone ``?`` or ``¿eh?`` is not a question worth chasing. Its
  author must not have opted out.
* **Answered** means either someone else replied to it in this chat (a quote
  from another chat with the same message id does not count), or someone else
  wrote a message within ``CHATTER_WINDOW`` right after it that is not a reply
  to a different message. The second rule covers the usual "¿quién viene?" /
  "yo" exchange where nobody bothers to hit reply. Replies and follow-ups by
  the asker never count.
* **Unanswered** questions must have waited at least ``UNANSWERED_AFTER``. Only
  questions asked in the ``LOOKBACK`` before that are considered, so with one
  edition a day each question is a candidate in exactly one edition.

At most ``MAX_QUESTIONS`` are shown, the ones that have waited longest first.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from statisbot.domain.models import Message, MessageKind
from statisbot.domain.ports import MessageStore, UserStore
from statisbot.rendering.questions import questions_block
from statisbot.services.editions import EditionContext

UNANSWERED_AFTER = timedelta(hours=3)
LOOKBACK = timedelta(hours=24)
CHATTER_WINDOW = timedelta(minutes=5)
MAX_QUESTIONS = 3
MIN_QUESTION_CHARS = 5


def is_question(text: str | None) -> bool:
    if not text:
        return False
    stripped = text.strip()
    if not (stripped.endswith("?") or "¿" in stripped):
        return False
    return sum(char.isalnum() for char in stripped) >= MIN_QUESTION_CHARS


def window_for(now: datetime) -> tuple[datetime, datetime]:
    """The span in which a question must have been asked to be listed at ``now``."""
    end = now - UNANSWERED_AFTER
    return end - LOOKBACK, end


def unanswered(stored: Sequence[Message], chat_id: int, now: datetime) -> list[Message]:
    """Unanswered questions among ``stored``, oldest first, before opt-out checks.

    ``stored`` must cover from the start of :func:`window_for` up to ``now``,
    so that every reply and follow-up that could answer a question is in it.
    """
    start, end = window_for(now)
    conversation = sorted(
        (
            message
            for message in stored
            if message.visible and message.kind is not MessageKind.OTHER and message.ts_utc < now
        ),
        key=lambda message: message.ts_utc,
    )

    replied: set[int] = set()
    by_id = {message.message_id: message for message in conversation}
    for reply in conversation:
        if reply.reply_to is None or reply.reply_to_chat_id != chat_id:
            continue
        target = by_id.get(reply.reply_to)
        if target is not None and target.user_id != reply.user_id:
            replied.add(target.message_id)

    found: list[Message] = []
    for index, question in enumerate(conversation):
        if not start <= question.ts_utc < end or question.message_id in replied:
            continue
        # An edited message may have been rewritten into "ya lo encontré".
        if question.revision > 0 or not is_question(question.text):
            continue
        if _chatted_after(question, conversation[index + 1 :], chat_id):
            continue
        found.append(question)
    return found


def _chatted_after(question: Message, later: Sequence[Message], chat_id: int) -> bool:
    deadline = question.ts_utc + CHATTER_WINDOW
    for message in later:
        if message.ts_utc > deadline:
            return False
        if message.user_id == question.user_id:
            continue
        # A reply to some other message is a different thread, not an answer.
        if message.reply_to is None or (
            message.reply_to_chat_id == chat_id and message.reply_to == question.message_id
        ):
            return True
    return False


async def find_unanswered(
    messages: MessageStore,
    users: UserStore,
    chat_id: int,
    now: datetime,
) -> list[Message]:
    start, _ = window_for(now)
    stored = await messages.for_window(chat_id, start, now)
    found: list[Message] = []
    for question in unanswered(stored, chat_id, now):
        if await users.is_opted_out(chat_id, question.user_id):
            continue
        found.append(question)
        if len(found) == MAX_QUESTIONS:
            break
    return found


class QuestionSection:
    """Edition section: up to three questions nobody answered, or silence."""

    name = "preguntas"
    order = 35
    optional = True

    def __init__(self, messages: MessageStore, users: UserStore) -> None:
        self._messages = messages
        self._users = users

    async def build(self, context: EditionContext) -> str | None:
        questions = await find_unanswered(self._messages, self._users, context.chat_id, context.now)
        if not questions:
            return None
        return questions_block(questions, context.now)
