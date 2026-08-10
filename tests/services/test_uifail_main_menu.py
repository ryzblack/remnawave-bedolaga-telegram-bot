"""Слайс B: контракт главного меню uifail."""

import copy
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import settings
from app.handlers import menu as menu_handler
from app.localization.texts import get_texts
from app.services.menu_layout.constants import DEFAULT_MENU_CONFIG
from app.services.menu_layout.context import MenuContext
from app.services.menu_layout.service import MenuLayoutService
from app.services.system_settings_service import BotConfigurationService
from app.webapi.schemas.menu_layout import ButtonStyle, ButtonUpdateRequest


EXPECTED_GREETING = (
    'Добро пожаловать в официальный облачный сервис канала о всратых интерфейсах @uifail.\n'
    'С этим сервисом вы сможете пользоваться телеграмом, ютубом, чатжпт, порнхабом, и остальными сервисами, '
    'которые нельзя упоминать всуе.\n'
    'У нас без лимитов скорости, норм поддержка, стабильный сервис и вообще вам можно всё!'
)

EXPECTED_BUTTONS = [
    'buy_subscription',
    'connect',
    'subscription',
    'referrals',
    'promocode',
    'balance',
    'tariffs',
    'support',
]


@pytest.mark.asyncio
async def test_main_menu_greeting_exact_and_live_override(monkeypatch):
    get_setting = AsyncMock(side_effect=[None, 'Изменено в админке'])
    monkeypatch.setattr(menu_handler, 'get_setting_value', get_setting)
    texts = get_texts('ru')

    default = await menu_handler.get_main_menu_text(cast('Any', None), texts, cast('Any', None))
    overridden = await menu_handler.get_main_menu_text(cast('Any', None), texts, cast('Any', None))

    assert default == EXPECTED_GREETING
    assert settings.MAIN_MENU_GREETING == EXPECTED_GREETING
    assert not settings.MAIN_MENU_RICH_ENABLED
    assert settings.MENU_LAYOUT_ENABLED
    BotConfigurationService.initialize_definitions()
    assert BotConfigurationService.get_definition('MAIN_MENU_GREETING').key == 'MAIN_MENU_GREETING'
    assert overridden == 'Изменено в админке'


def test_default_menu_order_and_purchase_targets():
    rows = DEFAULT_MENU_CONFIG['rows']
    assert [row['buttons'][0] for row in rows[:8]] == EXPECTED_BUTTONS

    buttons = DEFAULT_MENU_CONFIG['buttons']
    assert buttons['buy_subscription']['action'] != buttons['tariffs']['action']
    assert buttons['buy_subscription']['conditions'] == {'has_active_subscription': False}
    assert buttons['connect']['conditions'] == {
        'has_active_subscription': True,
        'subscription_is_active': True,
    }


def test_subscription_conditions_support_false():
    inactive = MenuContext(language='ru', has_active_subscription=False, subscription_is_active=False)
    active = MenuContext(language='ru', has_active_subscription=True, subscription_is_active=True)
    condition = {'has_active_subscription': False}

    assert MenuLayoutService._evaluate_conditions(condition, inactive)
    assert not MenuLayoutService._evaluate_conditions(condition, active)


def test_all_button_payloads_have_declared_style_and_custom_emoji_without_unicode_duplicate():
    expected = {
        'buy_subscription': ('primary', '5274008024585871702'),
        'connect': ('primary', '5335067444329328526'),
        'subscription': ('success', '5258011929993026890'),
        'referrals': ('success', '5258262708838472996'),
        'promocode': (None, '5359719332542718652'),
        'balance': (None, '5258204546391351475'),
        'tariffs': (None, '5258204546391351475'),
        'support': (None, '5260535596941582167'),
    }
    context = MenuContext(language='ru', has_active_subscription=True, subscription_is_active=True)

    for button_id, (style, emoji_id) in expected.items():
        config = DEFAULT_MENU_CONFIG['buttons'][button_id]
        button = MenuLayoutService._build_button(config, context, MagicMock())
        assert button is not None
        assert button.style == style
        assert button.icon_custom_emoji_id == emoji_id
        assert button.text != config['text']['ru']


def test_balance_and_tariffs_share_confirmed_emoji_id():
    buttons = DEFAULT_MENU_CONFIG['buttons']
    assert buttons['balance']['icon_custom_emoji_id'] == buttons['tariffs']['icon_custom_emoji_id']


def test_button_style_schema_rejects_unknown_values():
    assert ButtonUpdateRequest.model_validate({'style': 'primary'}).style is ButtonStyle.PRIMARY
    with pytest.raises(ValueError):
        ButtonUpdateRequest.model_validate({'style': 'blue'})


@pytest.mark.asyncio
async def test_admin_style_update_is_saved(monkeypatch):
    config = copy.deepcopy(DEFAULT_MENU_CONFIG)
    save = AsyncMock()
    monkeypatch.setattr(MenuLayoutService, 'get_config', AsyncMock(return_value=config))
    monkeypatch.setattr(MenuLayoutService, 'save_config', save)

    button = await MenuLayoutService.update_button(cast('Any', None), 'subscription', {'style': 'primary'})

    assert button['style'] == 'primary'
    save.assert_awaited_once()
