# ADR-005: настройки в БД, defaults и live update

Статус: принято. Дата: 2026-08-10. ТЗ v1.4, раздел 1.1.

## Контекст

Проценты, каналы, тексты, style и emoji должны меняться из админ-панели без рестарта. В проекте уже есть `SystemSetting`, `BotConfigurationService` и кэши menu_layout. Второй механизм настроек не нужен.

## Решение

1. Defaults хранятся в коде и локалях. DB override имеет приоритет.
2. Greeting регистрируется полем `Settings.MAIN_MENU_GREETING`, поэтому автоматически доступен в общей админке. Рендер читает `SystemSetting` при каждом открытии меню; отсутствие строки использует `MENU_MAIN_GREETING` из locale.
3. Состав, style и `icon_custom_emoji_id` живут в `menu_layout_config`. Существующие save/reset endpoints инвалидируют `MenuLayoutService` и menu_layout cache.
4. Слайс C добавляет настройки скидки через тот же `BotConfigurationService` и использует существующую инвалидацию.
5. Значения из `.env` не становятся отдельным источником истины для этой доработки.

## Последствия

- Изменение greeting видно на следующем рендере без рестарта и без stale cache.
- Сброс DB override возвращает code/locale default.
- Админка и бот используют одну модель настроек.
