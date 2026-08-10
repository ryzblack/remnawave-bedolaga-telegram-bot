"""Слайс B: единый fallback style/custom emoji Telegram."""

from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.utils.telegram_button_fallback import send_with_button_fallback


def _markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text='Моя подписка',
                    callback_data='menu_subscription',
                    style='success',
                    icon_custom_emoji_id='5258011929993026890',
                )
            ]
        ]
    )


@pytest.mark.asyncio
async def test_retries_without_custom_button_features():
    error = TelegramBadRequest(method=cast('Any', None), message='Bad Request: BUTTON_CUSTOM_EMOJI_INVALID')
    send = AsyncMock(side_effect=[error, 'sent'])

    result = await send_with_button_fallback(send, text='hello', reply_markup=_markup())

    assert result == 'sent'
    assert send.await_count == 2
    fallback_markup = send.await_args_list[1].kwargs['reply_markup']
    button = fallback_markup.inline_keyboard[0][0]
    assert button.style is None
    assert button.icon_custom_emoji_id is None


@pytest.mark.asyncio
async def test_unrelated_bad_request_is_not_retried():
    error = TelegramBadRequest(method=cast('Any', None), message='Bad Request: message text is empty')
    send = AsyncMock(side_effect=error)

    with pytest.raises(TelegramBadRequest):
        await send_with_button_fallback(send, text='', reply_markup=_markup())

    assert send.await_count == 1
