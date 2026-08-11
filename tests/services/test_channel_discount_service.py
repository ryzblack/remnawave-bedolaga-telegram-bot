from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, settings
from app.services.channel_discount_service import ChannelDiscountService
from app.services.channel_subscription_service import ChannelSubscriptionService
from app.services.system_settings_service import bot_configuration_service


@pytest.fixture
def enabled_discount(monkeypatch):
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_ENABLED', True, raising=False)
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_USERNAME', 'uifail', raising=False)
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_PERCENT', 5, raising=False)


@pytest.mark.asyncio
async def test_subscriber_gets_configured_percent(monkeypatch, enabled_discount) -> None:
    user = SimpleNamespace(telegram_id=123)
    subscription_service = AsyncMock()
    subscription_service.is_user_subscribed_to_channel.return_value = True
    service = ChannelDiscountService(subscription_service=subscription_service)

    assert await service.resolve_percent(user) == 5
    subscription_service.is_user_subscribed_to_channel.assert_awaited_once_with(123, '@uifail')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('setting', 'value', 'user'),
    [
        ('CHANNEL_DISCOUNT_ENABLED', False, SimpleNamespace(telegram_id=123)),
        ('CHANNEL_DISCOUNT_PERCENT', 0, SimpleNamespace(telegram_id=123)),
        ('CHANNEL_DISCOUNT_USERNAME', '  @  ', SimpleNamespace(telegram_id=123)),
        ('CHANNEL_DISCOUNT_ENABLED', True, SimpleNamespace()),
    ],
)
async def test_invalid_or_inactive_input_returns_zero_without_membership_check(
    monkeypatch, enabled_discount, setting, value, user
) -> None:
    monkeypatch.setattr(settings, setting, value)
    subscription_service = AsyncMock()
    service = ChannelDiscountService(subscription_service=subscription_service)

    assert await service.resolve_percent(user) == 0
    subscription_service.is_user_subscribed_to_channel.assert_not_awaited()


@pytest.mark.asyncio
async def test_verified_non_member_gets_no_discount(enabled_discount) -> None:
    subscription_service = AsyncMock()
    subscription_service.is_user_subscribed_to_channel.return_value = False

    assert (
        await ChannelDiscountService(subscription_service=subscription_service).resolve_percent(
            SimpleNamespace(telegram_id=123)
        )
        == 0
    )


@pytest.mark.asyncio
async def test_membership_error_gets_no_discount(enabled_discount) -> None:
    subscription_service = AsyncMock()
    subscription_service.is_user_subscribed_to_channel.side_effect = RuntimeError('telegram unavailable')

    assert (
        await ChannelDiscountService(subscription_service=subscription_service).resolve_percent(
            SimpleNamespace(telegram_id=123)
        )
        == 0
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(('configured', 'expected'), [(' @uifail ', 'uifail'), ('@@uifail', 'uifail'), (' ', None)])
async def test_channel_username_is_normalized(monkeypatch, configured, expected) -> None:
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_USERNAME', configured, raising=False)

    assert await ChannelDiscountService(subscription_service=AsyncMock()).get_channel_username() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(('configured', 'expected'), [(-10, 0), (101, 100)])
async def test_percent_is_clamped(monkeypatch, enabled_discount, configured, expected) -> None:
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_PERCENT', configured)
    subscription_service = AsyncMock()
    subscription_service.is_user_subscribed_to_channel.return_value = True

    assert (
        await ChannelDiscountService(subscription_service=subscription_service).resolve_percent(
            SimpleNamespace(telegram_id=123)
        )
        == expected
    )


@pytest.mark.asyncio
async def test_one_channel_membership_defaults_unknown_to_false() -> None:
    service = ChannelSubscriptionService(bot=AsyncMock())
    service._rate_limited_check = AsyncMock(return_value=None)
    db = AsyncMock()

    with (
        patch('app.services.channel_subscription_service.AsyncSessionLocal') as session_local,
        patch('app.services.channel_subscription_service.ChannelSubCache.get_sub_statuses', AsyncMock(return_value={})),
        patch('app.services.channel_subscription_service.get_user_channel_subs', AsyncMock(return_value=[])),
        patch('app.services.channel_subscription_service.upsert_user_channel_sub', AsyncMock()) as upsert,
    ):
        session_local.return_value.__aenter__ = AsyncMock(return_value=db)
        session_local.return_value.__aexit__ = AsyncMock(return_value=None)
        result = await service.is_user_subscribed_to_channel(123, '@uifail')

    assert result is False
    upsert.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('bot', [AsyncMock(), None], ids=['telegram-uncertain', 'no-bot'])
async def test_one_channel_unknown_ignores_stale_true_membership(bot) -> None:
    service = ChannelSubscriptionService(bot=bot)
    service._rate_limited_check = AsyncMock(return_value=None)
    stale_true = SimpleNamespace(
        channel_id='@uifail',
        is_member=True,
        checked_at=datetime(2020, 1, 1, tzinfo=UTC),
    )
    db = AsyncMock()

    with (
        patch('app.services.channel_subscription_service.AsyncSessionLocal') as session_local,
        patch('app.services.channel_subscription_service.ChannelSubCache.get_sub_statuses', AsyncMock(return_value={})),
        patch(
            'app.services.channel_subscription_service.get_user_channel_subs',
            AsyncMock(return_value=[stale_true]),
        ),
        patch('app.services.channel_subscription_service.upsert_user_channel_sub', AsyncMock()) as upsert,
    ):
        session_local.return_value.__aenter__ = AsyncMock(return_value=db)
        session_local.return_value.__aexit__ = AsyncMock(return_value=None)
        result = await service.is_user_subscribed_to_channel(123, '@uifail')

    assert result is False
    upsert.assert_not_awaited()


def test_discount_settings_defaults_and_category() -> None:
    defaults = Settings(BOT_TOKEN='test-token')
    assert defaults.CHANNEL_DISCOUNT_ENABLED is False
    assert defaults.CHANNEL_DISCOUNT_USERNAME == 'uifail'
    assert defaults.CHANNEL_DISCOUNT_PERCENT == 5

    bot_configuration_service._definitions.clear()
    bot_configuration_service.initialize_definitions()
    definitions = bot_configuration_service.get_settings_for_category('CHANNEL_DISCOUNT')

    assert {definition.key for definition in definitions} == {
        'CHANNEL_DISCOUNT_ENABLED',
        'CHANNEL_DISCOUNT_USERNAME',
        'CHANNEL_DISCOUNT_PERCENT',
    }
    assert {definition.category_label for definition in definitions} == {'Скидка за подписку на канал'}


@pytest.mark.asyncio
async def test_set_value_changes_next_resolution_without_restart(monkeypatch, enabled_discount) -> None:
    subscription_service = AsyncMock()
    subscription_service.is_user_subscribed_to_channel.return_value = True
    service = ChannelDiscountService(subscription_service=subscription_service)
    monkeypatch.setattr(bot_configuration_service, '_overrides_raw', {})
    monkeypatch.setattr(
        bot_configuration_service,
        '_env_override_keys',
        bot_configuration_service._env_override_keys - {'CHANNEL_DISCOUNT_PERCENT'},
    )

    db = cast('AsyncSession', AsyncMock())
    with patch('app.services.system_settings_service.upsert_system_setting', AsyncMock()):
        await bot_configuration_service.set_value(db, 'CHANNEL_DISCOUNT_PERCENT', 17)

    assert await service.resolve_percent(SimpleNamespace(telegram_id=123)) == 17
