"""Самопроверка фейков из tests/fixtures (ТЗ раздел 4)."""

import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from tests.fixtures.fake_bot import FakeBot, FakeBotValidationError, validate_reply_markup
from tests.fixtures.fake_remnawave import make_remnawave_client


def make_markup(**button_kwargs) -> InlineKeyboardMarkup:
    button = InlineKeyboardButton(text='ok', callback_data='x', **button_kwargs)
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


@pytest.mark.asyncio
async def test_fake_bot_accepts_valid_markup():
    bot = FakeBot()
    await bot.send_message(1, 'hi', reply_markup=make_markup(style='primary', icon_custom_emoji_id='12345'))
    assert len(bot.sent) == 1
    assert bot.sent[0].method == 'send_message'


def test_fake_bot_rejects_unknown_style():
    with pytest.raises(FakeBotValidationError):
        validate_reply_markup(make_markup(style='purple'))


def test_fake_bot_rejects_bad_emoji_id():
    with pytest.raises(FakeBotValidationError):
        validate_reply_markup(make_markup(icon_custom_emoji_id='not-a-number'))


@pytest.mark.asyncio
async def test_fake_bot_fails_on_custom_emoji_when_enabled():
    bot = FakeBot(fail_on_custom_emoji=True)
    with pytest.raises(TelegramBadRequest):
        await bot.send_message(1, 'hi', reply_markup=make_markup(style='primary'))
    await bot.send_message(1, 'hi', reply_markup=make_markup())
    assert len(bot.sent) == 1


@pytest.mark.asyncio
async def test_fake_bot_commands_roundtrip():
    from aiogram.types import BotCommand

    bot = FakeBot()
    commands = [BotCommand(command='start', description='go')]
    await bot.set_my_commands(commands)
    await bot.set_my_commands(commands)
    assert bot.set_my_commands_calls == 2
    assert await bot.get_my_commands() == commands


@pytest.mark.asyncio
async def test_remnawave_fake_ok_and_error():
    client = make_remnawave_client(
        {
            '/api/users': httpx.Response(200, json={'response': {'users': []}}),
            '/api/flaky': [httpx.Response(500), httpx.Response(200, json={'ok': True})],
            '/api/slow': httpx.ConnectTimeout('boom'),
        }
    )
    response = await client.get('/api/users')
    assert response.status_code == 200

    assert (await client.get('/api/flaky')).status_code == 500
    assert (await client.get('/api/flaky')).status_code == 200

    with pytest.raises(httpx.ConnectTimeout):
        await client.get('/api/slow')

    assert (await client.get('/api/unknown')).status_code == 404
    await client.aclose()
