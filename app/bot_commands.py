"""Боковое меню команд Telegram (ТЗ v1.4, слайс A, ADR-004).

Команды дублируют разделы главного меню. Логика отрисовки не дублируется:
команды вызывают существующие хендлеры экранов через адаптер Message -> CallbackQuery.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import structlog
from aiogram import Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, InlineKeyboardButton, InlineKeyboardMarkup

from app.config import settings
from app.handlers.balance.main import show_balance_menu
from app.handlers.menu import show_info_menu
from app.handlers.referral import show_referral_info
from app.handlers.subscription.purchase import show_subscription_info, start_subscription_purchase
from app.handlers.support import show_support_info
from app.localization.texts import get_texts


if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.database.models import User


logger = structlog.get_logger(__name__)

# Порядок зафиксирован ТЗ, слайс A.
BOT_COMMAND_NAMES: tuple[str, ...] = ('start', 'subscription', 'referral', 'balance', 'buy', 'support', 'info')
# Проект хранит украинскую локаль как ua, Bot API принимает ISO-639-1 uk.
BOT_API_LANGUAGE_CODES = {'ua': 'uk'}


def build_bot_commands(locale: str) -> list[BotCommand]:
    """Список команд для setMyCommands. Описания из локалей, не хардкод."""
    texts = get_texts(locale)
    return [
        BotCommand(
            command=name,
            description=cast('str', texts.t(f'COMMAND_{name.upper()}_DESCRIPTION')),
        )
        for name in BOT_COMMAND_NAMES
    ]


async def sync_bot_commands(bot: Bot) -> None:
    """Регистрирует команды для дефолта и каждой локали.

    Идемпотентно: setMyCommands заменяет список целиком, повторный вызов
    не создаёт дублей. Сбой Telegram не роняет старт, только лог.
    """
    scope = BotCommandScopeAllPrivateChats()
    languages = settings.get_available_languages()
    try:
        await bot.set_my_commands(build_bot_commands(settings.DEFAULT_LANGUAGE), scope=scope)
        for language in languages:
            language_code = BOT_API_LANGUAGE_CODES.get(language, language)
            await bot.set_my_commands(build_bot_commands(language), scope=scope, language_code=language_code)
    except TelegramAPIError as error:
        logger.error('Не удалось синхронизировать команды бота', error=str(error))
        return
    logger.info('Команды бота синхронизированы', languages=languages)


class _CommandMessageProxy:
    """Прокси над Message для вызова callback-хендлеров из команд.

    Рендер-хелперы редактируют сообщение колбэка. У команды редактировать
    нечего, поэтому edit* превращается в отправку нового сообщения.
    """

    def __init__(self, message: types.Message) -> None:
        object.__setattr__(self, '_message', message)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, '_message'), name)

    async def edit_text(self, text: str, **kwargs: Any) -> types.Message:
        return await self._message.answer(text, **kwargs)

    async def edit_caption(self, caption: str, **kwargs: Any) -> types.Message:
        return await self._message.answer(caption, **kwargs)

    async def edit_media(self, media: types.InputMediaPhoto, **kwargs: Any) -> types.Message:
        return await self._message.answer_photo(
            photo=media.media,
            caption=media.caption,
            parse_mode=media.parse_mode,
            **kwargs,
        )

    async def delete(self, **kwargs: Any) -> None:
        try:
            await self._message.delete(**kwargs)
        except TelegramAPIError:
            pass


class _CommandCallbackAdapter:
    """Интерфейс CallbackQuery поверх Message для существующих хендлеров экранов."""

    def __init__(self, message: types.Message, data: str = '') -> None:
        self.message = _CommandMessageProxy(message)
        self.from_user = message.from_user
        self.data = data
        self._source = message

    @property
    def bot(self) -> Bot | None:
        return self._source.bot

    async def answer(self, *args: Any, **kwargs: Any) -> None:
        return None


def _as_callback(message: types.Message) -> types.CallbackQuery:
    """Утка _CommandCallbackAdapter в типе CallbackQuery для сигнатур хендлеров."""
    return cast('types.CallbackQuery', _CommandCallbackAdapter(message))


def _has_active_subscription(db_user: User) -> bool:
    subscriptions = getattr(db_user, 'subscriptions', None) or []
    return any(sub.is_active or getattr(sub, 'actual_status', None) == 'limited' for sub in subscriptions)


async def _cmd_subscription(message: types.Message, db_user: User, db: AsyncSession) -> None:
    if not _has_active_subscription(db_user):
        texts = get_texts(cast('str', db_user.language))
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=texts.t('COMMAND_GO_TO_TARIFFS', '🛒 Выбрать период'), callback_data='menu_buy'
                    )
                ]
            ]
        )
        await message.answer(
            texts.t('COMMAND_NO_SUBSCRIPTION_STUB', 'У вас пока нет активной подписки.'),
            reply_markup=keyboard,
        )
        return
    await show_subscription_info(_as_callback(message), db_user, db)


async def _cmd_referral(message: types.Message, db_user: User, db: AsyncSession) -> None:
    await show_referral_info(_as_callback(message), db_user, db)


async def _cmd_balance(message: types.Message, db_user: User, db: AsyncSession) -> None:
    await show_balance_menu(_as_callback(message), db_user, db)


async def _cmd_buy(message: types.Message, state: FSMContext, db_user: User, db: AsyncSession) -> None:
    await start_subscription_purchase(_as_callback(message), state, db_user, db)


async def _cmd_support(message: types.Message, db_user: User) -> None:
    await show_support_info(_as_callback(message), db_user)


async def _cmd_info(message: types.Message, db_user: User, db: AsyncSession) -> None:
    await show_info_menu(_as_callback(message), db_user, db)


def register_command_handlers(dp: Dispatcher) -> None:
    """Регистрирует /subscription, /referral, /balance, /buy, /support, /info.

    /start уже зарегистрирован в app/handlers/start.py.
    """
    dp.message.register(_cmd_subscription, Command('subscription'))
    dp.message.register(_cmd_referral, Command('referral'))
    dp.message.register(_cmd_balance, Command('balance'))
    dp.message.register(_cmd_buy, Command('buy'))
    dp.message.register(_cmd_support, Command('support'))
    dp.message.register(_cmd_info, Command('info'))
    dp.callback_query.register(start_subscription_purchase, F.data == 'menu_tariffs')
