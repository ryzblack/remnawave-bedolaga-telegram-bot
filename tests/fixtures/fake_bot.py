"""Фейковый клиент Telegram для контрактных тестов (ТЗ раздел 4.1).

Записывает исходящие вызовы и валидирует payload клавиатур против контракта
Bot API: `style` только из допустимых значений, `icon_custom_emoji_id` это
непустая строка цифр. Флаг `fail_on_custom_emoji` имитирует отказ Telegram
на кастомный эмодзи, чтобы проверять фолбэк слайса B (ADR-003).

Утка, а не наследник aiogram.Bot: тесты передают фейк туда, где хендлеры
ждут bot, через monkeypatch или прямую передачу.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BotCommand, InlineKeyboardMarkup, ReplyKeyboardMarkup


ALLOWED_BUTTON_STYLES = frozenset({'primary', 'success', 'danger'})


class FakeBotValidationError(ValueError):
    """Payload не прошёл контракт Bot API."""


def _iter_buttons(markup: InlineKeyboardMarkup | ReplyKeyboardMarkup):
    rows = markup.inline_keyboard if isinstance(markup, InlineKeyboardMarkup) else markup.keyboard
    for row in rows:
        yield from row


def validate_reply_markup(markup: InlineKeyboardMarkup | ReplyKeyboardMarkup | None) -> None:
    """Падает с FakeBotValidationError на мусоре в style или icon_custom_emoji_id."""
    if markup is None:
        return
    for button in _iter_buttons(markup):
        style = getattr(button, 'style', None)
        if style is not None and style not in ALLOWED_BUTTON_STYLES:
            raise FakeBotValidationError(f'недопустимый style кнопки: {style!r}')
        emoji_id = getattr(button, 'icon_custom_emoji_id', None)
        if emoji_id is not None and (not isinstance(emoji_id, str) or not emoji_id.isdigit()):
            raise FakeBotValidationError(f'невалидный icon_custom_emoji_id: {emoji_id!r}')


def _markup_uses_custom_features(markup: InlineKeyboardMarkup | ReplyKeyboardMarkup | None) -> bool:
    if markup is None:
        return False
    return any(
        getattr(button, 'style', None) is not None or getattr(button, 'icon_custom_emoji_id', None) is not None
        for button in _iter_buttons(markup)
    )


@dataclass
class SentMessage:
    method: str
    text: str | None
    reply_markup: Any
    kwargs: dict[str, Any]


@dataclass
class FakeBot:
    """Минимальная замена aiogram.Bot в тестах слайсов."""

    fail_on_custom_emoji: bool = False
    sent: list[SentMessage] = field(default_factory=list)
    commands: list[BotCommand] = field(default_factory=list)
    set_my_commands_calls: int = 0

    def _record(self, method: str, text: str | None, reply_markup: Any, kwargs: dict[str, Any]) -> SentMessage:
        validate_reply_markup(reply_markup)
        if self.fail_on_custom_emoji and _markup_uses_custom_features(reply_markup):
            raise TelegramBadRequest(method=None, message='Bad Request: BUTTON_CUSTOM_EMOJI_INVALID')
        record = SentMessage(method=method, text=text, reply_markup=reply_markup, kwargs=kwargs)
        self.sent.append(record)
        return record

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **kwargs: Any) -> SentMessage:
        return self._record('send_message', text, reply_markup, {'chat_id': chat_id, **kwargs})

    async def edit_message_text(
        self,
        text: str,
        chat_id: int | None = None,
        message_id: int | None = None,
        reply_markup: Any = None,
        **kwargs: Any,
    ) -> SentMessage:
        return self._record(
            'edit_message_text', text, reply_markup, {'chat_id': chat_id, 'message_id': message_id, **kwargs}
        )

    async def delete_message(self, chat_id: int, message_id: int, **kwargs: Any) -> bool:
        self._record('delete_message', None, None, {'chat_id': chat_id, 'message_id': message_id, **kwargs})
        return True

    async def answer_callback_query(self, callback_query_id: str, **kwargs: Any) -> bool:
        self._record('answer_callback_query', None, None, {'callback_query_id': callback_query_id, **kwargs})
        return True

    async def set_my_commands(self, commands: list[BotCommand], **kwargs: Any) -> bool:
        self.set_my_commands_calls += 1
        self.commands = list(commands)
        self._record('set_my_commands', None, None, kwargs)
        return True

    async def get_my_commands(self, **kwargs: Any) -> list[BotCommand]:
        return list(self.commands)
