"""Optional discount for verified Telegram channel members."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from app.config import settings
from app.services.channel_subscription_service import ChannelSubscriptionService, channel_subscription_service


if TYPE_CHECKING:
    from app.database.models import User


logger = structlog.get_logger(__name__)


class ChannelDiscountService:
    """Resolve live channel discount settings and membership."""

    def __init__(self, subscription_service: ChannelSubscriptionService | None = None) -> None:
        self.subscription_service = subscription_service or channel_subscription_service

    async def is_enabled(self) -> bool:
        return bool(settings.CHANNEL_DISCOUNT_ENABLED)

    async def get_channel_username(self) -> str | None:
        username = settings.CHANNEL_DISCOUNT_USERNAME.strip().lstrip('@').strip()
        return username or None

    async def resolve_percent(self, user: User | Any) -> int:
        percent = max(0, min(100, settings.CHANNEL_DISCOUNT_PERCENT))
        username = await self.get_channel_username()
        telegram_id = getattr(user, 'telegram_id', None)
        if not await self.is_enabled() or not percent or not username or telegram_id is None:
            return 0

        try:
            subscribed = await self.subscription_service.is_user_subscribed_to_channel(
                telegram_id,
                f'@{username}',
            )
        except Exception as error:
            logger.warning('Channel discount membership check failed', telegram_id=telegram_id, error=str(error))
            return 0
        return percent if subscribed else 0

    async def on_user_joined(self, telegram_id: int) -> None:
        username = await self.get_channel_username()
        if username:
            await self.subscription_service.on_user_joined(telegram_id, f'@{username}')

    async def on_user_left(self, telegram_id: int) -> None:
        username = await self.get_channel_username()
        if username:
            await self.subscription_service.on_user_left(telegram_id, f'@{username}')


channel_discount_service = ChannelDiscountService()
