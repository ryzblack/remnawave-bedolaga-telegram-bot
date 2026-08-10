"""Единый fallback для style и custom emoji кнопок Telegram (ADR-003)."""

from collections.abc import Awaitable, Callable
from typing import Any, cast

import structlog
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, Message


logger = structlog.get_logger(__name__)


def without_custom_button_features(markup: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    """Копия клавиатуры без полей Bot API 9.4."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [button.model_copy(update={'style': None, 'icon_custom_emoji_id': None}) for button in row]
            for row in markup.inline_keyboard
        ]
    )


def _uses_custom_button_features(markup: Any) -> bool:
    return isinstance(markup, InlineKeyboardMarkup) and any(
        button.style or button.icon_custom_emoji_id for row in markup.inline_keyboard for button in row
    )


def _is_custom_button_error(error: TelegramBadRequest) -> bool:
    message = str(error).lower()
    return any(token in message for token in ('custom emoji', 'custom_emoji', 'button style', 'button_style'))


async def send_with_button_fallback[T](
    send: Callable[..., Awaitable[T]],
    /,
    *args: Any,
    **kwargs: Any,
) -> T:
    """Повторяет отправку без style/icon_custom_emoji_id при отказе Telegram."""
    markup = kwargs.get('reply_markup')
    try:
        return await send(*args, **kwargs)
    except TelegramBadRequest as error:
        if not isinstance(markup, InlineKeyboardMarkup):
            raise
        if not _uses_custom_button_features(markup):
            raise
        if not _is_custom_button_error(error):
            raise
        logger.warning('Telegram отклонил style/custom emoji кнопок, повтор без них', error=str(error))
        kwargs['reply_markup'] = without_custom_button_features(markup)
        return await send(*args, **kwargs)


def patch_button_fallback() -> None:
    """Ставит fallback поверх текущего Message.answer ровно один раз."""
    current_answer = Message.answer
    if getattr(current_answer, '_button_fallback_patched', False):
        return

    async def answer_with_fallback(self: Message, text: str, **kwargs: Any):
        return await send_with_button_fallback(current_answer, self, text, **kwargs)

    cast('Any', answer_with_fallback)._button_fallback_patched = True
    cast('Any', Message).answer = answer_with_fallback
