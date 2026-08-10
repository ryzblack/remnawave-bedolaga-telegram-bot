"""Контракт скидки за подписку на канал (ТЗ раздел 3, слайс C).

Реализация приходит со слайсом C. Здесь зафиксирован интерфейс, чтобы
слайсы D и E могли идти параллельно.

Правила:
- Проверка подписки только через `ChannelSubscriptionService` (его кэш и rate limit).
  Отдельных вызовов `getChatMember` не писать.
- Настройки (username канала, процент, флаг включения) хранятся в БД через
  `BotConfigurationService`, дефолты в коде. Отдельный механизм настроек не писать.
- Отсутствие подписки не блокирует покупку.
"""

from __future__ import annotations

from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from app.database.models import User


class ChannelDiscountService:
    """Процент скидки за подписку на канал."""

    async def is_enabled(self) -> bool:
        """Фича включена в админ-панели."""
        raise NotImplementedError

    async def resolve_percent(self, user: User) -> int:
        """Процент скидки, если фича включена и пользователь подписан. Иначе 0."""
        raise NotImplementedError

    async def get_channel_username(self) -> str | None:
        """Username канала из настроек, для заголовка на экране тарифов."""
        raise NotImplementedError
