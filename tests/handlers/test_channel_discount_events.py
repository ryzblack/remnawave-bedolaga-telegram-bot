from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.config import settings
from app.handlers import channel_member
from app.services.channel_discount_service import ChannelDiscountService


def _join_event(username: str = 'UiFail') -> SimpleNamespace:
    user = SimpleNamespace(id=123)
    return SimpleNamespace(
        chat=SimpleNamespace(id=-100555, username=username),
        new_chat_member=SimpleNamespace(user=user),
    )


def _leave_event(username: str = 'UiFail') -> SimpleNamespace:
    user = SimpleNamespace(id=123)
    return SimpleNamespace(
        chat=SimpleNamespace(id=-100555, username=username),
        old_chat_member=SimpleNamespace(user=user),
    )


@pytest.mark.asyncio
async def test_discount_only_join_updates_username_membership_and_skips_reactivation(monkeypatch) -> None:
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_USERNAME', ' @uifail ', raising=False)
    monkeypatch.setattr(settings, 'CHANNEL_IS_REQUIRED_SUB', True)
    subscription_service = AsyncMock()
    subscription_service.get_required_channel_ids.return_value = set()
    discount_service = ChannelDiscountService(subscription_service=subscription_service)
    monkeypatch.setattr(channel_member, 'channel_subscription_service', subscription_service)
    monkeypatch.setattr(channel_member, 'channel_discount_service', discount_service, raising=False)

    with patch('app.handlers.channel_member.AsyncSessionLocal') as session_local:
        await channel_member.on_user_joined_channel(_join_event(), AsyncMock())

    subscription_service.on_user_joined.assert_awaited_once_with(123, '@uifail')
    subscription_service.is_user_subscribed_to_all.assert_not_awaited()
    session_local.assert_not_called()


@pytest.mark.asyncio
async def test_discount_only_leave_updates_username_membership_and_skips_deactivation(monkeypatch) -> None:
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_USERNAME', '@uifail', raising=False)
    monkeypatch.setattr(settings, 'CHANNEL_IS_REQUIRED_SUB', True)
    subscription_service = AsyncMock()
    subscription_service.get_required_channel_ids.return_value = set()
    discount_service = ChannelDiscountService(subscription_service=subscription_service)
    monkeypatch.setattr(channel_member, 'channel_subscription_service', subscription_service)
    monkeypatch.setattr(channel_member, 'channel_discount_service', discount_service, raising=False)

    with patch('app.handlers.channel_member.AsyncSessionLocal') as session_local:
        await channel_member.on_user_left_channel(_leave_event(), AsyncMock())

    subscription_service.on_user_left.assert_awaited_once_with(123, '@uifail')
    subscription_service.get_channel_settings.assert_not_awaited()
    session_local.assert_not_called()


@pytest.mark.asyncio
async def test_untracked_channel_event_is_ignored(monkeypatch) -> None:
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_USERNAME', 'uifail', raising=False)
    subscription_service = AsyncMock()
    subscription_service.get_required_channel_ids.return_value = set()
    discount_service = ChannelDiscountService(subscription_service=subscription_service)
    monkeypatch.setattr(channel_member, 'channel_subscription_service', subscription_service)
    monkeypatch.setattr(channel_member, 'channel_discount_service', discount_service, raising=False)

    await channel_member.on_user_joined_channel(_join_event('elsewhere'), AsyncMock())

    subscription_service.on_user_joined.assert_not_awaited()
