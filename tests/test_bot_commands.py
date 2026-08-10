"""Слайс A: меню команд Telegram. Тесты выведены из критериев приёмки ТЗ."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from aiogram import types
from aiogram.enums import ChatType

from app import bot_commands
from app.bot_commands import (
    BOT_API_LANGUAGE_CODES,
    BOT_COMMAND_NAMES,
    _CommandCallbackAdapter,
    _CommandMessageProxy,
    build_bot_commands,
    sync_bot_commands,
)
from app.config import settings
from app.localization.texts import get_texts
from tests.fixtures.fake_bot import FakeBot


EXPECTED_ORDER = ['start', 'subscription', 'referral', 'balance', 'buy', 'support', 'info']


def test_build_bot_commands_order_and_count():
    """Критерий 1: ровно 7 команд в заданном порядке."""
    commands = build_bot_commands('ru')
    assert [command.command for command in commands] == EXPECTED_ORDER
    texts = get_texts('ru')
    for command in commands:
        assert command.description == texts.t(f'COMMAND_{command.command.upper()}_DESCRIPTION')


def test_build_bot_commands_all_locales_have_descriptions():
    """Критерий 5: описания есть во всех локалях (паритет держит test_locale_integrity)."""
    for language in settings.get_available_languages():
        commands = build_bot_commands(language)
        assert len(commands) == len(BOT_COMMAND_NAMES)
        for command in commands:
            assert command.description.strip()


@pytest.mark.asyncio
async def test_sync_bot_commands_idempotent():
    """Критерий 4: повторный sync не меняет результат getMyCommands."""
    bot = cast('Any', FakeBot())
    await sync_bot_commands(bot)
    call_count = len(bot.sent)
    first_round = [(record.kwargs.get('language_code'), record.kwargs.get('scope') is not None) for record in bot.sent]
    first_commands = list(bot.commands)

    await sync_bot_commands(bot)
    second_round = [
        (record.kwargs.get('language_code'), record.kwargs.get('scope') is not None) for record in bot.sent[call_count:]
    ]

    assert first_round == second_round
    assert bot.commands == first_commands
    # Дефолт (language_code=None) + каждая поддерживаемая локаль.
    assert len(first_round) == len(settings.get_available_languages()) + 1


@pytest.mark.asyncio
async def test_sync_bot_commands_scopes_and_languages():
    bot = cast('Any', FakeBot())
    await sync_bot_commands(bot)
    language_codes = [record.kwargs.get('language_code') for record in bot.sent]
    assert language_codes[0] is None  # дефолт без language_code
    expected_codes = [BOT_API_LANGUAGE_CODES.get(language, language) for language in settings.get_available_languages()]
    assert language_codes[1:] == expected_codes
    assert 'uk' in language_codes
    assert 'ua' not in language_codes
    for record in bot.sent:
        assert isinstance(record.kwargs['scope'], types.BotCommandScopeAllPrivateChats)


def make_message() -> types.Message:
    return types.Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=types.Chat(id=1, type=ChatType.PRIVATE),
        from_user=types.User(id=1, is_bot=False, first_name='T'),
        text='/balance',
    )


@pytest.mark.asyncio
async def test_message_proxy_turns_edits_into_new_message():
    """Критерий 2: команда рендерит экран тем же хендлером, что и кнопка."""
    answer = AsyncMock()
    message = cast('Any', SimpleNamespace(answer=answer))
    proxy = _CommandMessageProxy(message)

    await proxy.edit_text('text', reply_markup=None)
    answer.assert_awaited_once_with('text', reply_markup=None)


@pytest.mark.asyncio
async def test_callback_adapter_forwards_context():
    message = make_message()
    adapter = _CommandCallbackAdapter(message)
    assert adapter.from_user is message.from_user
    assert adapter.bot is message.bot
    await adapter.answer()  # no-op, не бросает


@pytest.mark.asyncio
async def test_subscription_command_without_subscription_shows_stub():
    """Критерий из ТЗ: недоступная по состоянию команда отвечает заглушкой с кнопкой."""
    answer = AsyncMock()
    message = cast('Any', SimpleNamespace(answer=answer))
    db_user = SimpleNamespace(subscriptions=[], language='ru')

    await bot_commands._cmd_subscription(message, db_user=cast('Any', db_user), db=cast('Any', None))

    answer.assert_awaited_once()
    call = answer.await_args
    assert call is not None
    kwargs = call.kwargs
    markup = kwargs['reply_markup']
    assert markup.inline_keyboard[0][0].callback_data == 'menu_buy'


@pytest.mark.asyncio
async def test_subscription_command_with_subscription_delegates(monkeypatch):
    handler = AsyncMock()
    monkeypatch.setattr(bot_commands, 'show_subscription_info', handler)
    db_user = SimpleNamespace(subscriptions=[SimpleNamespace(is_active=True, actual_status='active')], language='ru')

    message = make_message()
    await bot_commands._cmd_subscription(message, db_user=cast('Any', db_user), db=cast('Any', None))

    handler.assert_awaited_once()
    call = handler.await_args
    assert call is not None
    callback = call.args[0]
    assert callback.from_user is message.from_user
