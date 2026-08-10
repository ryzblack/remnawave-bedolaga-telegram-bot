"""Контракт слоя отображения цен (ТЗ раздел 3, ADR-002).

Реализация приходит со слайсами D и E. Здесь зафиксированы типы и сигнатуры,
чтобы параллельная работа шла против стабильного интерфейса.

Правила:
- `discount_percent` заполняет только `PricingEngine` (ADR-001), хендлеры проценты не складывают.
- Форматтеры собирают строки из существующих хелперов Bedolaga:
  `format_period_description`, `calculate_price_per_month`, `format_days_declension`, `format_price_kopeks`.
- Копейки не выводятся, показ приводится к целым рублям.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from app.database.models import Subscription


@dataclass(frozen=True)
class PriceView:
    """Единый вид цены периода для всех экранов."""

    base_kopeks: int
    final_kopeks: int
    discount_percent: int  # аддитивная сумма, зажата в [0, 100]
    per_month_kopeks: int | None  # из calculate_price_per_month
    saving_percent: int | None  # выгода длинного периода к ставке на 30 днях
    is_trial: bool = False


def format_period_line(period_days: int, price: PriceView) -> str:
    """Строка периода для экрана тарифов. Формат задан в ТЗ, слайс D."""
    raise NotImplementedError


def format_subscription_block(subscription: Subscription, price: PriceView, link: str) -> str:
    """Тело экрана «Моя подписка». Формат задан в ТЗ, слайс E."""
    raise NotImplementedError
