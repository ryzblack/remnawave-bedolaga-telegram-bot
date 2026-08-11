# Slice C Channel Discount Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give users subscribed to configured Telegram channel an optional DB-configurable discount, combined additively with promo-group and promo-offer discounts across purchase and renewal prices.

**Architecture:** Existing `BotConfigurationService` owns three settings. `ChannelDiscountService` normalizes configured username and delegates one-channel membership checks to `ChannelSubscriptionService`, preserving Redis/DB/rate-limit behavior. `PricingEngine` remains sole owner of percentage composition and applies group + offer + channel once from each base component; handlers only supply context and consume engine results.

**Tech Stack:** Python 3.13, aiogram 3.29.1, SQLAlchemy 2, Redis cache, pytest/pytest-asyncio, Hypothesis, Ruff, uv.

## Global Constraints

- `CHANNEL_DISCOUNT_ENABLED=False`, `CHANNEL_DISCOUNT_USERNAME='uifail'`, `CHANNEL_DISCOUNT_PERCENT=5` are code defaults; DB overrides apply without restart.
- Discount channel is independent from `CHANNEL_IS_REQUIRED_SUB`; non-membership never blocks, disables, or gates a subscription.
- Membership checks use `ChannelSubscriptionService`; no direct `getChatMember` outside it.
- Unknown/transient Telegram status yields `0` channel discount while purchase remains available; verified members alone receive discount.
- Percent inputs and sum are clamped to `[0, 100]`; integer floor arithmetic remains unchanged.
- `PricingEngine.apply_stacked_discounts` signature and sequential behavior remain unchanged.
- Purchase/renewal price uses additive group + promo-offer + channel percentages; handlers never add percentages manually.
- `RenewalPricing` changes are additive/backward-compatible; existing constructors and old snapshots remain readable.
- No migration or second settings/cache framework: `SystemSetting` stores arbitrary registered setting keys.
- Do not stage or modify unrelated dirty workflow/docs files present before Slice C.
- Local acceptance uses fakes/unit tests; live Telegram/Remnawave acceptance remains customer-side.

---

### Task 1: Additive Pricing Primitive

**Files:**

- Modify: `pyproject.toml`
- Modify: `uv.lock`
- Modify: `app/services/pricing_engine.py:101-124`
- Modify: `tests/test_pricing_engine.py:25-74`

**Interfaces:**

- Consumes: `PricingEngine.apply_discount(amount_kopeks: int, percent: int) -> int`
- Produces: `PricingEngine.apply_additive_discounts(amount_kopeks: int, *percents: int) -> tuple[int, int]`

- [ ] **Step 1: Add failing example and property tests**

Add Hypothesis to dev dependencies with `uv add --dev hypothesis`, then add tests equivalent to:

```python
from hypothesis import given, strategies as st


def test_channel_and_offer_discounts_are_additive():
    assert PricingEngine.apply_additive_discounts(10_000, 5, 20) == (7_500, 25)


@given(
    amount=st.integers(min_value=0, max_value=10**9),
    percents=st.lists(st.integers(min_value=-500, max_value=500), max_size=8),
)
def test_additive_discount_invariants(amount, percents):
    final, total = PricingEngine.apply_additive_discounts(amount, *percents)
    assert 0 <= total <= 100
    assert 0 <= final <= amount
    assert final == PricingEngine.apply_discount(amount, total)
    assert PricingEngine.apply_additive_discounts(amount, *reversed(percents)) == (final, total)
```

- [ ] **Step 2: Verify RED**

Run: `uv run pytest -q tests/test_pricing_engine.py -k additive`

Expected: fail because `apply_additive_discounts` does not exist.

- [ ] **Step 3: Implement minimum pure helper**

```python
@staticmethod
def apply_additive_discounts(amount_kopeks: int, *percents: int) -> tuple[int, int]:
    total_percent = min(100, sum(max(0, min(100, percent)) for percent in percents))
    return PricingEngine.apply_discount(amount_kopeks, total_percent), total_percent
```

Do not alter `apply_stacked_discounts`.

- [ ] **Step 4: Verify GREEN and legacy behavior**

Run: `uv run pytest -q tests/test_pricing_engine.py -k 'additive or stacked'`

Expected: additive tests pass; all old stacked tests still pass unchanged.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml uv.lock app/services/pricing_engine.py tests/test_pricing_engine.py
git commit -m "feat: add additive discount calculation"
```

---

### Task 2: Settings, Channel Membership, and Event Invalidation

**Files:**

- Modify: `app/config.py:150-160`
- Modify: `app/services/system_settings_service.py:190-315`
- Modify: `app/services/channel_subscription_service.py:103-204`
- Modify: `app/services/channel_discount_service.py:1-36`
- Modify: `app/bot.py` in `setup_bot`
- Modify: `app/handlers/channel_member.py:25-65,135-170`
- Create: `tests/services/test_channel_discount_service.py`
- Create: `tests/handlers/test_channel_discount_events.py`

**Interfaces:**

- Consumes: `ChannelSubscriptionService._check_user_subscriptions_for_channels`, `BotConfigurationService` live DB overrides.
- Produces: fixed `ChannelDiscountService` contract plus `channel_discount_service` singleton.
- Produces: `ChannelSubscriptionService.is_user_subscribed_to_channel(telegram_id: int, channel_id: str, *, default_on_unknown: bool = False) -> bool`.

- [ ] **Step 1: Write failing service/settings tests**

Cover exact outcomes:

```python
async def test_subscriber_gets_configured_percent(monkeypatch):
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_ENABLED', True)
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_USERNAME', 'uifail')
    monkeypatch.setattr(settings, 'CHANNEL_DISCOUNT_PERCENT', 5)
    user = SimpleNamespace(telegram_id=123)
    subscription_service = AsyncMock()
    subscription_service.is_user_subscribed_to_channel.return_value = True
    service = ChannelDiscountService(subscription_service=subscription_service)
    assert await service.resolve_percent(user) == 5
    subscription_service.is_user_subscribed_to_channel.assert_awaited_once_with(123, '@uifail')
```

Also test disabled, zero percent, missing username, missing `telegram_id`, verified non-member, unknown status defaulting false, percent clamp, `@uifail` normalization, `BotConfigurationService` category label `Скидка за подписку на канал`, and `set_value` changing next `resolve_percent` result without service restart.

- [ ] **Step 2: Write failing event tests**

Prove discount-only channel events are processed even when not present in required channels, update the username-keyed cache/DB through `ChannelSubscriptionService.on_user_joined/on_user_left`, and return before mandatory-channel reactivate/deactivate behavior.

- [ ] **Step 3: Verify RED**

Run: `uv run pytest -q tests/services/test_channel_discount_service.py tests/handlers/test_channel_discount_events.py`

Expected: fail on missing settings, constructor, membership API, singleton, and event tracking.

- [ ] **Step 4: Register settings through existing admin machinery**

Add typed defaults to `Settings`. Add category title/description and explicit `CATEGORY_KEY_OVERRIDES` entries for all three keys under `CHANNEL_DISCOUNT`; use existing generic admin handlers and `SystemSetting` storage.

- [ ] **Step 5: Add safe one-channel membership API**

Extend `_check_user_subscriptions_for_channels` with keyword-only `default_on_unknown: bool = True`; preserve `True` for existing required-channel callers. Add:

```python
async def is_user_subscribed_to_channel(
    self,
    telegram_id: int,
    channel_id: str,
    *,
    default_on_unknown: bool = False,
) -> bool:
    statuses = await self._check_user_subscriptions_for_channels(
        telegram_id,
        [{'channel_id': channel_id}],
        default_on_unknown=default_on_unknown,
    )
    return statuses.get(channel_id, default_on_unknown)
```

Use `default_on_unknown` in both no-bot and uncertain Telegram branches. Existing required-channel behavior must remain unchanged.

- [ ] **Step 6: Implement `ChannelDiscountService`**

Constructor accepts injected membership service for tests and defaults to singleton. `get_channel_username` strips whitespace and leading `@`, returning `None` for empty values. `resolve_percent` clamps percent, exits with `0` for invalid/inactive users/settings, and calls the new API with `@{username}`. Add internal event methods that delegate to `ChannelSubscriptionService.on_user_joined/on_user_left` using the same `@username` cache/DB key.

- [ ] **Step 7: Wire bot and event router**

Set `channel_subscription_service.bot = bot` during `setup_bot` regardless of mandatory-channel setting. In `channel_member.py`, track event when channel is required OR `event.chat.username` matches configured discount username. For discount-only event, update discount membership and return before all required-channel gate/deactivation code.

- [ ] **Step 8: Verify GREEN and regressions**

Run:

```bash
uv run pytest -q tests/services/test_channel_discount_service.py tests/handlers/test_channel_discount_events.py tests/services/test_channel_check_uncertain.py tests/middlewares/test_channel_checker_payload.py
```

Expected: all pass; transient required-channel semantics unchanged.

- [ ] **Step 9: Commit**

```bash
git add app/config.py app/services/system_settings_service.py app/services/channel_subscription_service.py app/services/channel_discount_service.py app/bot.py app/handlers/channel_member.py tests/services/test_channel_discount_service.py tests/handlers/test_channel_discount_events.py
git commit -m "feat: resolve channel subscription discounts"
```

---

### Task 3: Central Purchase and Renewal Integration

**Files:**

- Modify: `app/services/pricing_engine.py:25-75,502-889`
- Modify: `app/services/subscription_renewal_service.py:81-130`
- Modify: `tests/test_pricing_engine.py`
- Modify: `tests/test_miniapp_payments.py`

**Interfaces:**

- Consumes: `channel_discount_service.resolve_percent(user) -> int`, `PricingEngine.apply_additive_discounts`.
- Produces: backward-compatible `RenewalPricing.channel_discount: int = 0`; `original_total` includes it.
- Produces breakdown keys `channel_discount_pct` and `total_discount_pct`; existing group/offer keys remain.

- [ ] **Step 1: Write failing tariff/classic integration tests**

Patch `channel_discount_service.resolve_percent` to return `5`. For both tariff and classic calculations assert:

```python
assert result.breakdown['channel_discount_pct'] == 5
assert result.breakdown['total_discount_pct'] == 25
assert result.final_total == PricingEngine.apply_discount(result.original_total, 25)
assert result.channel_discount > 0
```

Use group `0`, offer `20` for exact 25% case; add non-member `0`, clamp-to-free, and `user=None` cases. Add snapshot round-trip test containing `channel_discount`; old payload without it must remain readable.

- [ ] **Step 2: Verify RED**

Run: `uv run pytest -q tests/test_pricing_engine.py tests/test_miniapp_payments.py -k 'channel or additive'`

Expected: fail because central cores do not resolve/apply channel discount and result lacks channel accounting.

- [ ] **Step 3: Add source-aware additive allocation**

Inside `PricingEngine`, resolve offer/channel percentages once per pricing calculation. For each original component, calculate cumulative prices from original amount in fixed attribution order group -> channel -> offer:

```python
after_group, group_total_pct = self.apply_additive_discounts(amount, group_pct)
after_channel, channel_total_pct = self.apply_additive_discounts(amount, group_pct, channel_pct)
final, total_pct = self.apply_additive_discounts(amount, group_pct, channel_pct, offer_pct)
group_amount = amount - after_group
channel_amount = after_group - after_channel
offer_amount = after_channel - final
```

This preserves price order-independence while keeping `promo_offer_discount` truthful for one-time offer consumption. Apply per-category promo-group percent to base/devices/traffic/servers; channel and offer apply to each component.

- [ ] **Step 4: Extend result/snapshot compatibility**

Add optional `channel_discount` after existing required `RenewalPricing` fields. Include it in `original_total`. In `SubscriptionRenewalPricing.from_payload`, reconstruct original total with `channel_discount` when present; old payloads default it to zero.

- [ ] **Step 5: Update expected sequential-to-additive assertions**

Only tests of purchase/renewal cores change expected group+offer totals. Keep `TestStackedDiscounts` unchanged to prove old helper contract remains sequential.

- [ ] **Step 6: Verify GREEN**

Run:

```bash
uv run pytest -q tests/test_pricing_engine.py tests/test_miniapp_payments.py tests/services/test_subscription_auto_purchase_service.py
```

Expected: all pass; offer consumption remains tied to `promo_offer_discount`, not channel-only discount.

- [ ] **Step 7: Commit**

```bash
git add app/services/pricing_engine.py app/services/subscription_renewal_service.py tests/test_pricing_engine.py tests/test_miniapp_payments.py tests/services/test_subscription_auto_purchase_service.py
git commit -m "feat: apply channel discount to subscription pricing"
```

---

### Task 4: Close Charge Bypasses

**Files:**

- Modify: `app/services/pricing_engine.py:224-408` (tariff switch)
- Modify: `app/services/subscription_auto_purchase_service.py:1193-1312` (daily saved-cart charge)
- Modify: `tests/test_pricing_engine.py`
- Modify: `tests/services/test_subscription_auto_purchase_service.py`

**Interfaces:**

- Consumes: `ChannelDiscountService.resolve_percent`, `PricingEngine.apply_additive_discounts`.
- Produces: tariff-switch and daily-auto-purchase charges use the same additive channel/group/offer contract as central purchase/renewal.

- [ ] **Step 1: Write failing switch and daily charge tests**

Patch channel percent to `5` and promo-offer to `20`. Assert switch/daily charge from base `10_000` is `7_500`, not sequential `7_600`, and channel-only discount does not consume a promo offer:

```python
assert charged_price == 7_500
assert consume_promo_offer is True
```

Add a channel-only case with `consume_promo_offer is False`.

- [ ] **Step 2: Verify RED**

Run:

```bash
uv run pytest -q tests/test_pricing_engine.py -k switch
uv run pytest -q tests/services/test_subscription_auto_purchase_service.py -k daily
```

Expected: current local `apply_stacked_discounts` paths omit channel percent and/or return multiplicative price.

- [ ] **Step 3: Route charge calculations through additive engine ownership**

Resolve channel percent once in async orchestration. Extend switch internals with backward-compatible keyword `channel_percent: int = 0`, then replace their three local sequential calls with `apply_additive_discounts`. Replace `_auto_purchase_daily_tariff` local calculation with `calculate_tariff_purchase_price(tariff, 1, user=user)` and use `result.promo_offer_discount > 0` for consumption.

- [ ] **Step 4: Preserve fixed recurring-provider policy**

Do not pass a user in `app/services/payment/platega.py::create_platega_sbp_subscription` or `app/services/recurrent_amount.py::resolve_true_renewal_amount`. Their fixed provider amount intentionally excludes all user-specific discounts because it cannot update on join/leave. Add comments only if existing wording does not already state this.

- [ ] **Step 5: Verify GREEN and commit**

Run:

```bash
uv run pytest -q tests/test_pricing_engine.py tests/services/test_subscription_auto_purchase_service.py tests/services/test_platega_subscription_service.py
```

Then:

```bash
git add app/services/pricing_engine.py app/services/subscription_auto_purchase_service.py tests/test_pricing_engine.py tests/services/test_subscription_auto_purchase_service.py
git commit -m "feat: apply channel discount to charge bypasses"
```

---

### Task 5: Close User-Visible Display Bypasses

**Files:**

- Modify: `app/webapi/routes/miniapp.py:3364-3463,6296-6466`
- Modify: `app/cabinet/routes/subscription_modules/purchase.py:115-326`
- Modify: `app/cabinet/routes/subscription_modules/helpers.py:104-234`
- Modify: `app/handlers/subscription/purchase.py:334-433`
- Modify: `app/handlers/subscription/tariff_purchase.py:127-132` and its callers
- Modify: `app/utils/price_display.py:40-102`
- Modify: `app/keyboards/inline.py` caller of `calculate_user_price`
- Modify: `tests/test_miniapp_payments.py`
- Modify: `tests/handlers/test_tariff_preview_price_matches_engine.py`
- Create: `tests/cabinet/test_channel_discount_prices.py`
- Create: `tests/handlers/test_channel_discount_price_parity.py`

**Interfaces:**

- Consumes: central pricing methods and `PricingEngine.apply_additive_discounts` for raw display-only prices.
- Produces: same subscriber price in Telegram, MiniApp, cabinet, preview, cart, and charge paths.

- [ ] **Step 1: Write failing display parity tests**

For base `10_000`, group `0`, offer `20`, channel `5`, assert:

```python
assert telegram_preview == miniapp_preview == cabinet_preview == 7_500
assert non_subscriber_preview == 8_000
```

Test periodic and daily tariffs. Gift pricing uses purchaser membership because purchaser pays; recipient membership does not alter charge.

- [ ] **Step 2: Verify RED**

Run:

```bash
uv run pytest -q tests/test_miniapp_payments.py -k channel
uv run pytest -q tests/cabinet/test_channel_discount_prices.py
uv run pytest -q tests/handlers/test_channel_discount_price_parity.py tests/handlers/test_tariff_preview_price_matches_engine.py
```

Expected: current display builders omit channel percent or retain multiplicative effective-percent formulas.

- [ ] **Step 3: Replace async display bypasses**

Prefer `calculate_tariff_purchase_price`/`calculate_renewal_price`. For raw display-only amounts resolve channel percent once and call:

```python
price, discount_percent = PricingEngine.apply_additive_discounts(
    base_price,
    group_percent,
    offer_percent,
    channel_percent,
)
```

Pass ready `channel_percent` into synchronous helpers (`calculate_user_price`, `_apply_promo_discount`, `_subscription_to_response`) through backward-compatible optional parameters. Do not perform async I/O inside synchronous helpers.

- [ ] **Step 4: Remove multiplicative display formulas**

Delete local formulas such as `100 - ((100 - group) * (100 - offer) // 100)`. Use total percent returned by `apply_additive_discounts`; handlers do not sum percentages.

- [ ] **Step 5: Verify focused parity**

Run:

```bash
uv run pytest -q tests/test_miniapp_payments.py tests/cabinet/test_channel_discount_prices.py tests/handlers/test_channel_discount_price_parity.py tests/handlers/test_tariff_preview_price_matches_engine.py tests/services/test_subscription_auto_purchase_service.py
```

Expected: all pass.

- [ ] **Step 6: Run final gates**

Run primary LSP diagnostics on every changed Python file, then:

```bash
uv run ruff check app tests
uv run ruff format --check app tests
uv run pytest -q
```

Expected: no new LSP errors; Ruff clean; full suite passes with no skipped Slice C tests.

- [ ] **Step 7: Commit only Slice C files**

Inspect `git diff --staged`; exclude pre-existing dirty workflow/docs files. Commit:

```bash
git commit -m "feat: keep channel discount prices consistent"
```

---

## Plan Self-Review

- Spec coverage: settings/admin live update, independent channel membership, no gate, cache/event invalidation, additive math, clamp, purchase/renewal, switch, preview/cart/invoice consistency, error path, property tests, and customer-side live limitation all have tasks.
- Interface consistency: fixed three-method `ChannelDiscountService` remains intact; additions are backward-compatible. Old `apply_stacked_discounts` remains unchanged.
- Scope: Slice D/E formatting/copy remain excluded; Slice C supplies `channel_discount_pct`/`total_discount_pct` for them.
- Gift policy: purchaser membership controls discount because purchaser pays.
- Fixed recurring-provider bindings keep their existing `user=None` policy; dynamic provider repricing requires separate product design because provider amounts cannot update on join/leave.
