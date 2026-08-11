from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import structlog

from app.config import CLASSIC_PERIOD_PRICES, PERIOD_PRICES, settings
from app.database.crud.server_squad import get_server_squads_by_uuids
from app.services.channel_discount_service import channel_discount_service
from app.utils.pricing_utils import calculate_months_from_days
from app.utils.promo_offer import get_user_active_promo_discount_percent


if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.database.models import PromoGroup, Subscription, Tariff, User


logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class TariffBreakdown:
    """Typed breakdown for tariff mode pricing."""

    tariff_id: int
    extra_devices: int
    group_discount_pct: dict[str, int]
    offer_discount_pct: int
    channel_discount_pct: int = 0
    total_discount_pct: int = 0
    months_in_period: int = 1


@dataclass(frozen=True)
class ClassicBreakdown:
    """Typed breakdown for classic mode pricing."""

    months_in_period: int
    servers: list[dict[str, Any]]
    servers_individual_prices: list[int]
    server_ids: list[int]
    base_traffic_gb: int
    purchased_traffic_gb: int
    extra_devices: int
    # Per-category discount percents (period/servers/traffic/devices)
    group_discount_pct: dict[str, int]
    offer_discount_pct: int
    channel_discount_pct: int = 0
    total_discount_pct: int = 0
    # Original (pre-discount) prices — used by classic_pricing_to_purchase_details()
    base_price_original: int = 0
    traffic_price_per_month: int = 0
    servers_price_per_month: int = 0
    devices_price_per_month: int = 0


@dataclass(frozen=True)
class RenewalPricing:
    """Immutable result of a renewal price calculation."""

    base_price: int  # kopeks
    servers_price: int  # kopeks
    traffic_price: int  # kopeks
    devices_price: int  # kopeks
    promo_group_discount: int  # kopeks deducted
    promo_offer_discount: int  # kopeks deducted
    final_total: int  # kopeks — amount to charge
    period_days: int
    is_tariff_mode: bool
    breakdown: dict[str, Any] = field(default_factory=dict)
    channel_discount: int = 0  # kopeks deducted

    @property
    def original_total(self) -> int:
        """Price before all discounts (group + channel + offer)."""
        return self.final_total + self.promo_group_discount + self.channel_discount + self.promo_offer_discount


@dataclass(frozen=True)
class TariffSwitchResult:
    """Immutable result of a tariff switch cost calculation."""

    upgrade_cost: int  # kopeks — amount to charge (0 if downgrade/same)
    is_upgrade: bool  # True if new tariff is more expensive
    raw_cost: int  # kopeks — cost before discounts (for UI display)
    group_discount_pct: int
    offer_discount_pct: int
    new_period_days: int = 0  # 0 = keep current end date, >0 = set new subscription period

    @property
    def discount_value(self) -> int:
        """Сумма скидки в копейках."""
        return self.raw_cost - self.upgrade_cost

    @property
    def effective_discount_pct(self) -> int:
        """Эффективный процент скидки (стекинг group + offer)."""
        if self.raw_cost <= 0:
            return 0
        return round(self.discount_value * 100 / self.raw_cost)


class PricingEngine:
    """Unified pricing engine for all subscription renewal calculations."""

    @staticmethod
    def apply_discount(amount_kopeks: int, percent: int) -> int:
        """Apply percentage discount with integer arithmetic.
        Clamps percent to [0, 100]. Uses floor division."""
        percent = max(0, min(100, percent))
        discount = amount_kopeks * percent // 100
        return amount_kopeks - discount

    @staticmethod
    def apply_additive_discounts(amount_kopeks: int, *percents: int) -> tuple[int, int]:
        total_percent = min(100, sum(max(0, min(100, percent)) for percent in percents))
        return PricingEngine.apply_discount(amount_kopeks, total_percent), total_percent

    @classmethod
    def _allocate_additive_discounts(
        cls,
        amount_kopeks: int,
        group_percent: int,
        channel_percent: int,
        offer_percent: int,
    ) -> tuple[int, int, int, int, int]:
        after_group, _ = cls.apply_additive_discounts(amount_kopeks, group_percent)
        after_channel, _ = cls.apply_additive_discounts(amount_kopeks, group_percent, channel_percent)
        final, total_percent = cls.apply_additive_discounts(
            amount_kopeks,
            group_percent,
            channel_percent,
            offer_percent,
        )
        return (
            final,
            amount_kopeks - after_group,
            after_group - after_channel,
            after_channel - final,
            total_percent,
        )

    @staticmethod
    def apply_stacked_discounts(
        amount: int,
        group_percent: int,
        offer_percent: int,
    ) -> tuple[int, int, int]:
        """Apply promo-group discount, then promo-offer discount sequentially.
        Returns (final_amount, group_discount_value, offer_discount_value)."""
        after_group = PricingEngine.apply_discount(amount, group_percent)
        group_discount_value = amount - after_group
        after_offer = PricingEngine.apply_discount(after_group, offer_percent)
        offer_discount_value = after_group - after_offer
        return after_offer, group_discount_value, offer_discount_value

    @staticmethod
    def resolve_promo_group(user: User | None):
        """Resolve primary promo group: get_primary_promo_group() first, fallback to user.promo_group."""
        if not user:
            return None
        if hasattr(user, 'get_primary_promo_group'):
            pg = user.get_primary_promo_group()
            if pg is not None:
                return pg
        return getattr(user, 'promo_group', None)

    @staticmethod
    def get_addon_discount_percent(
        user: User | None,
        category: str,
        period_days_hint: int | None = None,
        *,
        promo_group: PromoGroup | None = None,
    ) -> int:
        """Return addon discount percent for a given category.

        Uses promo_group.get_discount_percent() which handles is_default fallback.
        Checks apply_discounts_to_addons flag. Returns 0 if no discount.

        If promo_group is provided explicitly, it takes precedence over
        resolving from user (useful when caller already resolved the group).
        """
        if promo_group is None:
            if not user:
                return 0
            promo_group = PricingEngine.resolve_promo_group(user)

        if not promo_group:
            return 0

        if not getattr(promo_group, 'apply_discounts_to_addons', True):
            return 0

        if hasattr(promo_group, 'get_discount_percent'):
            return promo_group.get_discount_percent(category, period_days_hint)

        # Fallback for promo groups without get_discount_percent
        mapping = {
            'traffic': 'traffic_discount_percent',
            'servers': 'server_discount_percent',
            'devices': 'device_discount_percent',
        }
        attr = mapping.get(category)
        if attr:
            return max(0, min(100, int(getattr(promo_group, attr, 0) or 0)))
        return 0

    @staticmethod
    def calculate_traffic_discount(
        base_price: int,
        user: User | None,
        period_days_hint: int | None = None,
    ) -> tuple[int, int, int]:
        """Apply traffic addon discount from user's promo group.

        Checks apply_discounts_to_addons flag. Uses integer arithmetic.
        Uses get_discount_percent() for correct is_default fallback.
        Returns: (final_price, discount_value, discount_percent).
        """
        if not user or base_price <= 0:
            return base_price, 0, 0

        pct = PricingEngine.get_addon_discount_percent(user, 'traffic', period_days_hint)
        if pct <= 0:
            return base_price, 0, 0

        final = PricingEngine.apply_discount(base_price, pct)
        return final, base_price - final, pct

    # ------------------------------------------------------------------
    # Tariff switch
    # ------------------------------------------------------------------

    @staticmethod
    def get_tariff_daily_rate_fraction(tariff: Tariff) -> tuple[int, int]:
        """Дневная ставка тарифа как (price, period_days) для целочисленных вычислений.

        Возвращает числитель и знаменатель дроби price/period_days,
        чтобы избежать float-ошибок в финансовых расчётах.

        Всегда использует кратчайший доступный период тарифа, чтобы
        гарантировать корректное сравнение дневных ставок при смене
        тарифов с разными наборами периодов.
        """
        periods = tariff.get_available_periods()
        if not periods:
            return 0, 1
        best_period = min(periods)
        price = tariff.get_price_for_period(best_period)
        if not price or best_period <= 0:
            return 0, 1
        return price, best_period

    def calculate_tariff_switch_cost(
        self,
        current_tariff: Tariff,
        new_tariff: Tariff,
        remaining_days: int,
        *,
        user: User | None = None,
    ) -> TariffSwitchResult:
        """Рассчитывает стоимость переключения тарифа.

        Автоматически определяет тип переключения:
        - periodic→daily: оплата первого дня (daily_price_kopeks)
        - daily→periodic: оплата кратчайшего периода нового тарифа
        - periodic→periodic: пропорциональная разница дневных ставок × remaining_days

        Для всех типов переключений скидки (group + offer) применяются stacked.
        """
        current_is_daily = getattr(current_tariff, 'is_daily', False) if current_tariff else False
        new_is_daily = getattr(new_tariff, 'is_daily', False)

        # Daily tariff edge cases
        if not current_is_daily and new_is_daily:
            return self._calculate_switch_to_daily(new_tariff, remaining_days, user=user)
        if current_is_daily and not new_is_daily:
            return self._calculate_switch_from_daily(new_tariff, remaining_days, user=user)
        if current_is_daily and new_is_daily:
            # Daily → Daily: бесплатное переключение, cron начислит новую цену завтра
            return TariffSwitchResult(
                upgrade_cost=0,
                is_upgrade=False,
                raw_cost=0,
                group_discount_pct=0,
                offer_discount_pct=0,
                new_period_days=1,
            )

        # --- Periodic → Periodic ---

        # Early return: нечего считать при нулевом остатке
        if remaining_days <= 0:
            return TariffSwitchResult(
                upgrade_cost=0,
                is_upgrade=False,
                raw_cost=0,
                group_discount_pct=0,
                offer_discount_pct=0,
                new_period_days=0,
            )

        # Целочисленная арифметика (без float round-trip):
        # raw_cost = (new_p/new_d - cur_p/cur_d) * remaining
        #          = (new_p * cur_d - cur_p * new_d) * remaining / (new_d * cur_d)
        # Floor division (//) округляет дробные копейки вниз — в пользу пользователя.
        cur_price, cur_period = self.get_tariff_daily_rate_fraction(current_tariff)
        new_price, new_period = self.get_tariff_daily_rate_fraction(new_tariff)

        numerator = (new_price * cur_period - cur_price * new_period) * remaining_days
        denominator = new_period * cur_period
        raw_cost = max(0, numerator // denominator)

        if numerator <= 0:
            return TariffSwitchResult(
                upgrade_cost=0,
                is_upgrade=False,
                raw_cost=0,
                group_discount_pct=0,
                offer_discount_pct=0,
                new_period_days=0,
            )

        # Resolve discounts via resolve_promo_group (get_primary_promo_group first)
        group_pct = 0
        offer_pct = 0
        if user:
            promo_group = self.resolve_promo_group(user)
            if promo_group is not None:
                best_period = min(
                    current_tariff.get_available_periods() or [30],
                    key=lambda p: abs(p - remaining_days),
                )
                group_pct = promo_group.get_discount_percent('period', best_period)
            offer_pct = get_user_active_promo_discount_percent(user)

        # Применяем stacked скидки к итоговой сумме напрямую (без float round-trip)
        if group_pct > 0 or offer_pct > 0:
            upgrade_cost, _, _ = self.apply_stacked_discounts(raw_cost, group_pct, offer_pct)
        else:
            upgrade_cost = raw_cost

        return TariffSwitchResult(
            upgrade_cost=upgrade_cost,
            is_upgrade=True,
            raw_cost=raw_cost,
            group_discount_pct=group_pct,
            offer_discount_pct=offer_pct,
            new_period_days=0,
        )

    def _calculate_switch_to_daily(
        self,
        new_tariff: Tariff,
        remaining_days: int,
        *,
        user: User | None = None,
    ) -> TariffSwitchResult:
        """Periodic → Daily: оплата первого дня с group + offer discount."""
        daily_price = getattr(new_tariff, 'daily_price_kopeks', 0) or 0
        if daily_price <= 0:
            return TariffSwitchResult(
                upgrade_cost=0,
                is_upgrade=False,
                raw_cost=0,
                group_discount_pct=0,
                offer_discount_pct=0,
                new_period_days=1,
            )

        group_pct = 0
        offer_pct = 0
        if user:
            promo_group = self.resolve_promo_group(user)
            if promo_group:
                period_hint = remaining_days if remaining_days > 0 else 30
                group_pct = promo_group.get_discount_percent('period', period_hint)
            offer_pct = get_user_active_promo_discount_percent(user)

        if group_pct > 0 or offer_pct > 0:
            upgrade_cost, _, _ = self.apply_stacked_discounts(daily_price, group_pct, offer_pct)
        else:
            upgrade_cost = daily_price

        return TariffSwitchResult(
            upgrade_cost=upgrade_cost,
            is_upgrade=upgrade_cost > 0,
            raw_cost=daily_price,
            group_discount_pct=group_pct,
            offer_discount_pct=offer_pct,
            new_period_days=1,
        )

    def _calculate_switch_from_daily(
        self,
        new_tariff: Tariff,
        remaining_days: int,
        *,
        user: User | None = None,
    ) -> TariffSwitchResult:
        """Daily → Periodic: оплата кратчайшего периода нового тарифа с group + offer discount."""
        min_period_days = 30
        min_period_price = 0
        period_prices = getattr(new_tariff, 'period_prices', None) or {}
        if period_prices:
            min_period_days = min(int(k) for k in period_prices)
            min_period_price = period_prices.get(str(min_period_days), 0) or 0

        if min_period_price <= 0:
            return TariffSwitchResult(
                upgrade_cost=0,
                is_upgrade=False,
                raw_cost=0,
                group_discount_pct=0,
                offer_discount_pct=0,
                new_period_days=min_period_days,
            )

        group_pct = 0
        offer_pct = 0
        if user:
            promo_group = self.resolve_promo_group(user)
            if promo_group:
                group_pct = promo_group.get_discount_percent('period', min_period_days)
            offer_pct = get_user_active_promo_discount_percent(user)

        if group_pct > 0 or offer_pct > 0:
            upgrade_cost, _, _ = self.apply_stacked_discounts(min_period_price, group_pct, offer_pct)
        else:
            upgrade_cost = min_period_price

        return TariffSwitchResult(
            upgrade_cost=upgrade_cost,
            is_upgrade=upgrade_cost > 0,
            raw_cost=min_period_price,
            group_discount_pct=group_pct,
            offer_discount_pct=offer_pct,
            new_period_days=min_period_days,
        )

    async def _calculate_servers_price(
        self,
        country_uuids: list[str],
        db: AsyncSession,
        *,
        promo_group_id: int | None = None,
    ) -> tuple[int, list[dict]]:
        """Calculate total server price from connected squad UUIDs.

        Uses a single batch query instead of N+1 individual queries.
        ALWAYS uses real price_kopeks even when server is unavailable
        or full. Only orphaned UUIDs (not found in DB) get price=0.
        """
        if not country_uuids:
            return 0, []

        try:
            servers = await get_server_squads_by_uuids(db, country_uuids)
        except Exception as e:  # intentional broad catch: pricing must not crash on DB errors, servers_price=0 is safe (user pays less)
            logger.error('Ошибка пакетной загрузки серверов', error=str(e), squad_uuids=country_uuids)
            return 0, [{'uuid': uuid, 'id': None, 'price': 0, 'status': 'error'} for uuid in country_uuids]

        server_map = {str(getattr(server, 'squad_uuid', '') or ''): server for server in servers}

        total_price = 0
        details: list[dict] = []

        for uuid in country_uuids:
            server = server_map.get(uuid)
            if server is None:
                logger.error('Сервер не найден в БД', squad_uuid=uuid)
                details.append({'uuid': uuid, 'id': None, 'price': 0, 'status': 'not_found'})
                continue

            price = int(getattr(server, 'price_kopeks', 0) or 0)
            status = 'available'

            if not bool(getattr(server, 'is_available', False)):
                status = 'unavailable'
                logger.warning(
                    'Сервер недоступен, используем реальную цену',
                    squad_uuid=uuid,
                    price_kopeks=price,
                )
            elif bool(getattr(server, 'is_full', False)):
                status = 'full'
                logger.warning(
                    'Сервер переполнен, используем реальную цену',
                    squad_uuid=uuid,
                    price_kopeks=price,
                )
            elif promo_group_id is not None:
                allowed_ids = [int(getattr(group, 'id', 0) or 0) for group in (server.allowed_promo_groups or [])]
                if allowed_ids and promo_group_id not in allowed_ids:
                    status = 'not_allowed'
                    logger.warning(
                        'Сервер недоступен для промогруппы, используем реальную цену',
                        squad_uuid=uuid,
                        promo_group_id=promo_group_id,
                        price_kopeks=price,
                    )

            total_price += price
            details.append({'uuid': uuid, 'id': server.id, 'price': price, 'status': status})

        return total_price, details

    def _calculate_traffic_price(
        self,
        traffic_limit_gb: int,
        purchased_traffic_gb: int,
    ) -> int:
        """Calculate traffic price, separating base from purchased GB.
        Prevents purchased top-ups from inflating the tier lookup."""
        total_gb = traffic_limit_gb or 0
        purchased_gb = purchased_traffic_gb or 0

        # 0 = unlimited traffic — has its own price tier, return directly
        if total_gb == 0:
            return settings.get_traffic_price(0)

        base_gb = max(0, total_gb - purchased_gb)

        base_price = settings.get_traffic_price(base_gb) if base_gb > 0 else 0
        purchased_price = settings.get_traffic_price(purchased_gb) if purchased_gb > 0 else 0

        return base_price + purchased_price

    # ------------------------------------------------------------------
    # Main public method
    # ------------------------------------------------------------------

    async def calculate_renewal_price(
        self,
        db: AsyncSession,
        subscription: Subscription,
        period_days: int,
        *,
        user: User | None = None,
    ) -> RenewalPricing:
        """Calculate renewal price for a subscription.

        Routes to tariff mode (subscription has a tariff) or classic mode
        (legacy env-based pricing). Group, channel, and promo-offer discounts
        are combined additively in both modes.
        """
        if not isinstance(period_days, int) or period_days <= 0:
            raise ValueError(f'Invalid period_days: {period_days}')

        if subscription.tariff_id is not None:
            if subscription.tariff is None:
                logger.error(
                    'tariff_id set but tariff relationship not loaded, falling back to classic mode',
                    subscription_id=getattr(subscription, 'id', None),
                    tariff_id=subscription.tariff_id,
                )
            else:
                return await self._calculate_tariff_mode(db, subscription, period_days, user=user)
        return await self._calculate_classic_mode(db, subscription, period_days, user=user)

    # ------------------------------------------------------------------
    # Tariff mode
    # ------------------------------------------------------------------

    async def _calculate_tariff_mode(
        self,
        db: AsyncSession,
        subscription: Subscription,
        period_days: int,
        *,
        user: User | None = None,
    ) -> RenewalPricing:
        """Price calculation when subscription is linked to a Tariff."""
        tariff = cast('Tariff', getattr(subscription, 'tariff', None))
        device_limit = int(getattr(subscription, 'device_limit', 0) or 0)
        return await self._calculate_tariff_core(
            tariff,
            period_days,
            device_limit,
            user=user,
        )

    async def _calculate_tariff_core(
        self,
        tariff: Tariff,
        period_days: int,
        device_limit: int,
        *,
        custom_traffic_gb: int | None = None,
        user: User | None = None,
    ) -> RenewalPricing:
        """Core tariff pricing logic (raw params, no Subscription needed).

        Per-category discounts:
        - 'period' → base tariff price
        - 'devices' → extra device cost
        Channel and promo-offer discounts apply to every original component.
        Device cost is monthly × months_in_period.
        """
        months = calculate_months_from_days(period_days)

        # --- Base price ---
        is_daily = getattr(tariff, 'is_daily', False)
        if is_daily and period_days <= 1:
            base_price = int(getattr(tariff, 'daily_price_kopeks', 0) or 0)
        else:
            period_prices: dict[str, int] = getattr(tariff, 'period_prices', None) or {}
            base_price = int(period_prices.get(str(period_days), 0) or 0)
            if base_price == 0 and hasattr(tariff, 'get_price_for_custom_days'):
                if hasattr(tariff, 'can_purchase_custom_days') and tariff.can_purchase_custom_days():
                    custom_price = tariff.get_price_for_custom_days(period_days)
                    if custom_price is not None:
                        base_price = int(custom_price)

        # --- Extra devices (monthly × months) ---
        tariff_device_price = getattr(tariff, 'device_price_kopeks', None)
        device_price_per_unit = (
            int(tariff_device_price) if tariff_device_price is not None else settings.PRICE_PER_DEVICE
        )
        tariff_device_limit = int(getattr(tariff, 'device_limit', 0) or 0)
        extra_devices = max(0, (device_limit or 0) - tariff_device_limit)
        if is_daily and period_days <= 1:
            devices_price = extra_devices * device_price_per_unit
        else:
            devices_price = extra_devices * device_price_per_unit * months

        # --- Custom traffic (tariff add-on, uses addon discount path) ---
        traffic_price = 0
        if custom_traffic_gb is not None and hasattr(tariff, 'get_price_for_custom_traffic'):
            raw_traffic = tariff.get_price_for_custom_traffic(custom_traffic_gb)
            if raw_traffic and raw_traffic > 0:
                traffic_price = int(raw_traffic)

        # --- Per-category group discounts ---
        period_pct = 0
        devices_pct = 0
        promo_group = self.resolve_promo_group(user)
        # Only apply promo group discount if the tariff is available for this group
        if promo_group is not None and not tariff.is_available_for_promo_group(promo_group.id):
            promo_group = None
        if promo_group is not None:
            period_pct = promo_group.get_discount_percent('period', period_days)
            devices_pct = promo_group.get_discount_percent('devices', period_days)

        offer_pct = get_user_active_promo_discount_percent(user) if user else 0
        channel_pct = await channel_discount_service.resolve_percent(user) if user else 0
        traffic_pct = (
            self.get_addon_discount_percent(user, 'traffic', period_days, promo_group=promo_group)
            if promo_group is not None
            else 0
        )

        discounted_base, base_group_disc, base_channel_disc, base_offer_disc, total_pct = (
            self._allocate_additive_discounts(base_price, period_pct, channel_pct, offer_pct)
        )
        discounted_devices, devices_group_disc, devices_channel_disc, devices_offer_disc, _ = (
            self._allocate_additive_discounts(devices_price, devices_pct, channel_pct, offer_pct)
        )
        discounted_traffic, traffic_group_disc, traffic_channel_disc, traffic_offer_disc, _ = (
            self._allocate_additive_discounts(traffic_price, traffic_pct, channel_pct, offer_pct)
        )

        total_group_discount = base_group_disc + devices_group_disc + traffic_group_disc
        channel_discount = base_channel_disc + devices_channel_disc + traffic_channel_disc
        offer_discount = base_offer_disc + devices_offer_disc + traffic_offer_disc
        final_total = discounted_base + discounted_devices + discounted_traffic

        breakdown = dataclasses.asdict(
            TariffBreakdown(
                tariff_id=int(getattr(tariff, 'id', 0) or 0),
                extra_devices=extra_devices,
                group_discount_pct={'period': period_pct, 'devices': devices_pct},
                offer_discount_pct=offer_pct,
                channel_discount_pct=channel_pct,
                total_discount_pct=total_pct,
                months_in_period=months,
            )
        )

        if final_total < 0:
            logger.warning(
                'Negative final_total in tariff mode, clamping to 0',
                final_total=final_total,
                period_pct=period_pct,
                devices_pct=devices_pct,
                offer_pct=offer_pct,
            )

        return RenewalPricing(
            base_price=discounted_base,
            servers_price=0,
            traffic_price=discounted_traffic,
            devices_price=discounted_devices,
            promo_group_discount=total_group_discount,
            promo_offer_discount=offer_discount,
            final_total=max(0, final_total),
            period_days=period_days,
            is_tariff_mode=True,
            channel_discount=channel_discount,
            breakdown=breakdown,
        )

    async def calculate_tariff_purchase_price(
        self,
        tariff: Tariff,
        period_days: int,
        *,
        device_limit: int | None = None,
        custom_traffic_gb: int | None = None,
        user: User | None = None,
    ) -> RenewalPricing:
        """Calculate price for a tariff purchase (new or renewal).

        Public method that delegates to _calculate_tariff_core.
        If device_limit is None, uses the tariff's included limit (no extra devices).
        """
        effective_device_limit = (
            device_limit if device_limit is not None else int(getattr(tariff, 'device_limit', 0) or 0)
        )
        return await self._calculate_tariff_core(
            tariff,
            period_days,
            effective_device_limit,
            custom_traffic_gb=custom_traffic_gb,
            user=user,
        )

    # ------------------------------------------------------------------
    # Classic mode
    # ------------------------------------------------------------------

    async def _calculate_classic_core(
        self,
        db: AsyncSession,
        period_days: int,
        connected_squads: list[str],
        traffic_limit_gb: int,
        device_limit: int,
        *,
        purchased_traffic_gb: int = 0,
        user: User | None = None,
    ) -> RenewalPricing:
        """Core classic-mode pricing logic (raw params, no Subscription needed).

        Uses CLASSIC_PERIOD_PRICES from settings, falling back to the
        global PERIOD_PRICES dict during migration.

        Per-category discounts (period, servers, traffic, devices) are
        applied separately to each component. Servers, traffic, and
        devices are monthly prices multiplied by months_in_period.
        Channel and promo-offer discounts apply to every original component.
        """
        months = calculate_months_from_days(period_days)

        # --- Base period price (already includes full period) ---
        base_price_original = CLASSIC_PERIOD_PRICES.get(period_days)
        if base_price_original is None:
            base_price_original = PERIOD_PRICES.get(period_days, 0)
            if base_price_original > 0:
                logger.warning(
                    'CLASSIC_PERIOD_PRICES miss, falling back to PERIOD_PRICES — verify price is not from tariff regime',
                    period_days=period_days,
                    fallback_price_kopeks=base_price_original,
                )

        # --- Per-category discount percents (resolve_promo_group: get_primary_promo_group first) ---
        period_pct = 0
        servers_pct = 0
        traffic_pct = 0
        devices_pct = 0
        promo_group = self.resolve_promo_group(user)
        if promo_group is not None:
            period_pct = promo_group.get_discount_percent('period', period_days)
            servers_pct = promo_group.get_discount_percent('servers', period_days)
            traffic_pct = promo_group.get_discount_percent('traffic', period_days)
            devices_pct = promo_group.get_discount_percent('devices', period_days)

        offer_pct = get_user_active_promo_discount_percent(user) if user else 0
        channel_pct = await channel_discount_service.resolve_percent(user) if user else 0

        # --- Servers (monthly × months, with servers discount) ---
        promo_group_id = getattr(user, 'promo_group_id', None) if user else None
        servers_price_per_month, server_details = await self._calculate_servers_price(
            connected_squads,
            db,
            promo_group_id=promo_group_id,
        )
        servers_price_original = servers_price_per_month * months

        # --- Traffic (monthly × months, with traffic discount) ---
        if settings.is_traffic_fixed():
            traffic_limit_gb = settings.get_fixed_traffic_limit()
            purchased_traffic_gb = 0
        traffic_price_per_month = self._calculate_traffic_price(traffic_limit_gb, purchased_traffic_gb)
        traffic_price_original = traffic_price_per_month * months

        # --- Devices (monthly × months, with devices discount) ---
        default_device_limit = settings.DEFAULT_DEVICE_LIMIT
        device_price_per_unit = settings.PRICE_PER_DEVICE
        extra_devices = max(0, (device_limit or 0) - default_device_limit)
        devices_price_per_month = extra_devices * device_price_per_unit
        devices_price_original = devices_price_per_month * months

        base_price, base_group_discount, base_channel_discount, base_offer_discount, total_pct = (
            self._allocate_additive_discounts(base_price_original, period_pct, channel_pct, offer_pct)
        )
        servers_price, servers_group_discount, servers_channel_discount, servers_offer_discount, _ = (
            self._allocate_additive_discounts(servers_price_original, servers_pct, channel_pct, offer_pct)
        )
        traffic_price, traffic_group_discount, traffic_channel_discount, traffic_offer_discount, _ = (
            self._allocate_additive_discounts(traffic_price_original, traffic_pct, channel_pct, offer_pct)
        )
        devices_price, devices_group_discount, devices_channel_discount, devices_offer_discount, _ = (
            self._allocate_additive_discounts(devices_price_original, devices_pct, channel_pct, offer_pct)
        )

        total_group_discount = (
            base_group_discount + servers_group_discount + traffic_group_discount + devices_group_discount
        )
        channel_discount = (
            base_channel_discount + servers_channel_discount + traffic_channel_discount + devices_channel_discount
        )
        promo_offer_discount = (
            base_offer_discount + servers_offer_discount + traffic_offer_discount + devices_offer_discount
        )
        final_total = base_price + servers_price + traffic_price + devices_price

        valid_servers = [d for d in server_details if d.get('id') is not None]
        breakdown = dataclasses.asdict(
            ClassicBreakdown(
                months_in_period=months,
                servers=server_details,
                servers_individual_prices=[
                    self._allocate_additive_discounts(
                        d['price'] * months,
                        servers_pct,
                        channel_pct,
                        offer_pct,
                    )[0]
                    for d in valid_servers
                ],
                server_ids=[d['id'] for d in valid_servers],
                base_traffic_gb=max(0, traffic_limit_gb - purchased_traffic_gb),
                purchased_traffic_gb=purchased_traffic_gb,
                extra_devices=extra_devices,
                group_discount_pct={
                    'period': period_pct,
                    'servers': servers_pct,
                    'traffic': traffic_pct,
                    'devices': devices_pct,
                },
                offer_discount_pct=offer_pct,
                channel_discount_pct=channel_pct,
                total_discount_pct=total_pct,
                base_price_original=base_price_original,
                traffic_price_per_month=traffic_price_per_month,
                servers_price_per_month=servers_price_per_month,
                devices_price_per_month=devices_price_per_month,
            )
        )

        if final_total < 0:
            logger.warning(
                'Negative final_total in classic mode, clamping to 0',
                final_total=final_total,
                offer_pct=offer_pct,
            )

        return RenewalPricing(
            base_price=base_price,
            servers_price=servers_price,
            traffic_price=traffic_price,
            devices_price=devices_price,
            promo_group_discount=total_group_discount,
            promo_offer_discount=promo_offer_discount,
            final_total=max(0, final_total),
            period_days=period_days,
            is_tariff_mode=False,
            channel_discount=channel_discount,
            breakdown=breakdown,
        )

    async def _calculate_classic_mode(
        self,
        db: AsyncSession,
        subscription: Subscription,
        period_days: int,
        *,
        user: User | None = None,
    ) -> RenewalPricing:
        """Price calculation for legacy (non-tariff) subscriptions.

        Thin wrapper that extracts raw params from a Subscription
        and delegates to _calculate_classic_core.
        """
        connected_squads = list(getattr(subscription, 'connected_squads', None) or [])
        subscription_traffic = getattr(subscription, 'traffic_limit_gb', None)
        traffic_limit_gb = (
            int(subscription_traffic) if subscription_traffic is not None else settings.DEFAULT_TRAFFIC_LIMIT_GB
        )
        purchased_traffic_gb = int(getattr(subscription, 'purchased_traffic_gb', 0) or 0)
        device_limit = int(getattr(subscription, 'device_limit', 0) or 0)

        return await self._calculate_classic_core(
            db,
            period_days,
            connected_squads,
            traffic_limit_gb,
            device_limit,
            purchased_traffic_gb=purchased_traffic_gb,
            user=user,
        )

    async def calculate_classic_new_subscription_price(
        self,
        db: AsyncSession,
        period_days: int,
        connected_squads: list[str],
        traffic_limit_gb: int,
        device_limit: int,
        *,
        user: User | None = None,
    ) -> RenewalPricing:
        """Calculate price for a NEW classic (non-tariff) subscription.

        Like calculate_renewal_price but without requiring an existing
        Subscription object. purchased_traffic_gb is always 0.
        """
        return await self._calculate_classic_core(
            db,
            period_days,
            connected_squads,
            traffic_limit_gb,
            device_limit,
            purchased_traffic_gb=0,
            user=user,
        )

    @staticmethod
    def classic_pricing_to_purchase_details(pricing: RenewalPricing) -> dict[str, Any]:
        """Convert RenewalPricing to the legacy details dict format.

        The returned dict is compatible with build_preview_payload
        in SubscriptionPurchaseService.
        """
        bd = pricing.breakdown
        months = bd.get('months_in_period', 1) or 1
        group_pct = bd.get('group_discount_pct', {})

        base_price_original = bd.get('base_price_original', 0)
        traffic_price_per_month = bd.get('traffic_price_per_month', 0)
        servers_price_per_month = bd.get('servers_price_per_month', 0)
        devices_price_per_month = bd.get('devices_price_per_month', 0)

        period_pct = group_pct.get('period', 0)
        traffic_pct = group_pct.get('traffic', 0)
        servers_pct = group_pct.get('servers', 0)
        devices_pct = group_pct.get('devices', 0)

        base_discount_total = base_price_original - pricing.base_price
        traffic_discount_total = (
            traffic_price_per_month - PricingEngine.apply_discount(traffic_price_per_month, traffic_pct)
        ) * months
        servers_discount_total = (
            servers_price_per_month - PricingEngine.apply_discount(servers_price_per_month, servers_pct)
        ) * months
        devices_discount_total = (
            devices_price_per_month - PricingEngine.apply_discount(devices_price_per_month, devices_pct)
        ) * months

        return {
            'base_price': pricing.base_price,
            'base_price_original': base_price_original,
            'base_discount_percent': period_pct,
            'base_discount_total': base_discount_total,
            'traffic_price_per_month': traffic_price_per_month,
            'traffic_discount_percent': traffic_pct,
            'traffic_discount_total': traffic_discount_total,
            'total_traffic_price': pricing.traffic_price,
            'servers_price_per_month': servers_price_per_month,
            'servers_discount_percent': servers_pct,
            'servers_discount_total': servers_discount_total,
            'total_servers_price': pricing.servers_price,
            'devices_price_per_month': devices_price_per_month,
            'devices_discount_percent': devices_pct,
            'devices_discount_total': devices_discount_total,
            'total_devices_price': pricing.devices_price,
            'months_in_period': months,
            'servers_individual_prices': bd.get('servers_individual_prices', []),
        }


# Module-level singleton — use this instead of PricingEngine()
pricing_engine = PricingEngine()
