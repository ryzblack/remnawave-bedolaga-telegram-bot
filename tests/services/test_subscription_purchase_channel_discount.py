from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.database.models import User
from app.services.subscription_purchase_service import (
    MiniAppSubscriptionPurchaseService,
    PurchaseDevicesConfig,
    PurchaseOptionsContext,
    PurchasePeriodConfig,
    PurchaseSelection,
    PurchaseServersConfig,
    PurchaseTrafficConfig,
)


@pytest.mark.asyncio
async def test_classic_channel_purchase_validation_accepts_additive_total():
    period = PurchasePeriodConfig(
        id='days:30',
        days=30,
        months=1,
        label='30 days',
        base_price=10_000,
        base_price_label='100 ₽',
        base_price_original=10_000,
        base_price_original_label='100 ₽',
        discount_percent=0,
        per_month_price=10_000,
        per_month_price_label='100 ₽',
        traffic=PurchaseTrafficConfig(selectable=False, mode='fixed'),
        servers=PurchaseServersConfig(options=[], min_selectable=0, max_selectable=0, default_selection=[]),
        devices=PurchaseDevicesConfig(
            minimum=1,
            maximum=1,
            default=1,
            current=1,
            price_per_device=0,
            discounted_price_per_device=0,
            price_label='0 ₽',
        ),
    )
    user = cast(
        'User',
        SimpleNamespace(
            telegram_id=123,
            language='en',
            promo_group=None,
            promo_group_id=None,
        ),
    )
    context = PurchaseOptionsContext(
        user=user,
        subscription=None,
        currency='RUB',
        balance_kopeks=10_000,
        periods=[period],
        default_period=period,
        period_map={period.id: period},
        server_uuid_to_id={},
        payload={},
    )
    selection = PurchaseSelection(period=period, traffic_value=0, servers=[], devices=1)

    with (
        patch('app.services.pricing_engine.get_user_active_promo_discount_percent', return_value=20),
        patch(
            'app.services.pricing_engine.channel_discount_service.resolve_percent',
            AsyncMock(return_value=5),
        ),
        patch('app.services.pricing_engine.settings') as mocked_settings,
        patch('app.services.pricing_engine.CLASSIC_PERIOD_PRICES', {30: 10_000}),
        patch('app.services.pricing_engine.PERIOD_PRICES', {}),
    ):
        mocked_settings.get_traffic_price.return_value = 0
        mocked_settings.PRICE_PER_DEVICE = 0
        mocked_settings.DEFAULT_DEVICE_LIMIT = 1
        mocked_settings.is_traffic_fixed.return_value = False
        result = await MiniAppSubscriptionPurchaseService().calculate_pricing(
            cast('Any', MagicMock()),
            context,
            selection,
        )

    assert result.final_total == 7_500
    assert result.discounted_total == 7_500
    assert result.promo_discount_value == 2_000
