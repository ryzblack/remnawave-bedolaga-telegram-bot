# PR-0: разведка и контракты (uifail VPN, форк Bedolaga)

Дата: 2026-08-10. Основание: ТЗ v1.4, разделы 0, 1, 3, 6.

## Стек (фактический, из репозитория)

- Python 3.13 (`requires-python = '==3.13.*'`)
- aiogram 3.29.1 (uv.lock), Bot API с полями `style` и `icon_custom_emoji_id`
- SQLAlchemy 2 + alembic, Postgres (+ asyncpg), sqlite через aiosqlite для локалки
- Redis (кэши, в т.ч. `ChannelSubCache`)
- FastAPI: webapi + cabinet
- pytest + pytest-asyncio + pytest-cov, ruff (line-length 120, single quotes)
- uv, lock-файл `uv.lock`
- Команды: `make test` (`uv run pytest -v`), `make lint` (`uv run ruff check .`), `make format`, `make migration m="..."`, `make migrate`

## Пути из ТЗ раздела 0.4 (подтверждены)

| Что | Путь |
| --- | --- |
| Резолв стиля кнопок | `app/utils/miniapp_buttons.py::_resolve_style`, используется в `app/keyboards/inline.py:380-467` |
| Вырезание ведущего эмодзи | `app/utils/miniapp_buttons.py::strip_leading_emoji` |
| Кэш стилей кнопок | `app/utils/button_styles_cache.py` (`CALLBACK_TO_SECTION`, `get_cached_button_styles`) |
| Конструктор меню | `app/services/menu_layout/` (`constants.py::DEFAULT_MENU_CONFIG`, `service.py`), кэш `app/utils/menu_layout_cache.py` |
| Схема menu_layout webapi | `app/webapi/schemas/menu_layout.py` (поле `icon_custom_emoji_id` уже есть) |
| Движок цен | `app/services/pricing_engine.py::PricingEngine` (`apply_discount`, `apply_stacked_discounts`, промо-группы) |
| Проверка подписки на канал | `app/services/channel_subscription_service.py::ChannelSubscriptionService` (`is_user_subscribed_to_all`, `check_user_subscriptions`, Redis MGET-кэш) |
| Форматтеры | `app/utils/formatting.py::format_price_kopeks(compact=)`, `app/utils/formatters.py::format_days_declension`, `format_datetime` (дефолт `%d.%m.%Y %H:%M`), `app/utils/pricing_utils.py::format_period_description`, `calculate_price_per_month` |
| Локали | `app/localization/locales/{ru,en,ua,zh,fa}.json`, `default_locales/{ru,en}.yml`, гейт `tests/test_locale_integrity.py` |
| Настройки админки | `app/services/system_settings_service.py::BotConfigurationService` (SettingDefinition, категории, env-override, кэш). Новые настройки заводить сюда |
| Экран периодов | `app/handlers/subscription/pricing.py::_build_subscription_period_prompt`, клавиатура `get_subscription_period_keyboard` |
| Экран «Моя подписка» | `app/handlers/subscription/my_subscriptions.py`, сводка `summary.py` |
| Регистрация хендлеров | `app/bot.py::setup_bot`, роутеры регистрируются в `setup_bot` |

## Расхождения с ТЗ разделом 1 (верным считается код)

1. П.5: `Command('start')` не единственная команда. Есть `/contests` (`app/handlers/contests.py`) и админские (`/monitoring`, `/clear_rules`, `/rules_stats`, `/admin_help`). Слой `setMyCommands` отсутствует полностью: `set_my_commands` нигде не вызывается. Вывод ТЗ верен, слой команд создаётся с нуля.
2. П.7: `default_locales/` содержит только `ru.yml` и `en.yml`, не пять файлов. Паритет проверяется по `locales/*.json`.
3. П.6: `DEFAULT_MENU_CONFIG` двухуровневый: `rows` (условия, `max_per_row`) ссылаются на записи словаря `buttons`. Контракт `ButtonSpec` из ТЗ раздела 3 адаптирован под фактическую схему (см. ниже), поля `style` и `icon_custom_emoji_id` добавляются на уровень записи кнопки.
4. ТЗ упоминает `tests/keyboards/`: каталога нет, создаётся в слайсе B. Фейки кладутся в существующий `tests/fixtures/`.
5. CI: есть `lint.yml`, `codeql.yml`, `security-audit.yml`, сборка образов и релизы. Прогона тестов нет. Добавляется только `tests.yml` + `pr-gate.yml`, линт не дублируется.
6. Юнит-тесты работают без Postgres и Redis: `tests/conftest.py` подменяет драйверы заглушками. `services:` в CI не нужны.

## Контракты (фиксируются этим PR, меняются только через ADR)

Адаптированный `ButtonSpec` в `app/services/menu_layout/constants.py`:

```python
class ButtonSpec(TypedDict, total=False):
    type: str                      # 'builtin' | 'custom'
    builtin_id: str
    text: dict[str, str]           # по языкам
    action: str                    # callback или webapp-действие
    enabled: bool
    visibility: str
    conditions: dict[str, bool] | None
    dynamic_text: bool
    open_mode: str                 # 'callback' | 'direct'
    webapp_url: str | None
    style: Literal['primary', 'success', 'danger'] | None      # новое, слайс B
    icon_custom_emoji_id: str | None                            # новое, слайс B
```

`app/services/channel_discount_service.py` (слайс C):

```python
class ChannelDiscountService:
    async def is_enabled(self) -> bool: ...
    async def resolve_percent(self, user: User) -> int: ...      # 0, если выключено или не подписан
    async def get_channel_username(self) -> str | None: ...
```

`app/services/pricing_view.py` (слайсы D и E, ADR-002):

```python
@dataclass(frozen=True)
class PriceView:
    base_kopeks: int
    final_kopeks: int
    discount_percent: int          # аддитивная сумма, зажата в [0, 100]
    per_month_kopeks: int | None   # из calculate_price_per_month
    saving_percent: int | None     # выгода длинного периода к ставке на 30 днях
    is_trial: bool = False

def format_period_line(period_days: int, price: PriceView) -> str: ...
def format_subscription_block(subscription: Subscription, price: PriceView, link: str) -> str: ...
```

Правила из ТЗ раздела 3 сохраняются: проценты формирует только `PricingEngine`, форматтер один на D и E, новых хелперов склонения и денег не писать.

## Состав PR-0

- этот документ
- `docs/adr/ADR-001-additive-discount-stacking.md`, `ADR-002-price-view-layer.md`, `ADR-006-fork-policy.md`
- контракты: `pricing_view.py`, `channel_discount_service.py`, `ButtonSpec` в `menu_layout/constants.py`
- фейки: `tests/fixtures/fake_bot.py`, `tests/fixtures/fake_remnawave.py` + самопроверка `tests/test_fakes.py`
- `.github/workflows/tests.yml`, `.github/workflows/pr-gate.yml`, `.github/pull_request_template.md`

## Ограничения среды

Панель Remnawave и развёрнутый бот на машине разработки отсутствуют. Живой прогон и приёмка на стороне заказчика. Вся проверка здесь: тесты с фейками, `make lint`, `make test`.
