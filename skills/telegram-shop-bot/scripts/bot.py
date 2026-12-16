"""Telegram shop bot for one small shop. Needs aiogram 3.

Settings come from environment variables, see env.example.
Texts are in plain English: translate them to the language of the customers.
"""
import asyncio
import logging
import os
from datetime import date
from pathlib import Path

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from shop_core import Shop, ShopError

log = logging.getLogger("shop")
CURRENCY = os.getenv("CURRENCY", "USD")
PAYMENT_TEXT = os.getenv("PAYMENT_TEXT", "Ask the shop for payment details.")
PICKUP_TEXT = os.getenv("PICKUP_TEXT", "Ask the shop for the pickup address.")
UNPAID_HOURS = int(os.getenv("UNPAID_HOURS", "24"))
STATE_NAMES = {"awaiting_payment": "waiting for payment", "receipt_sent": "payment is being checked",
               "paid": "paid", "handed_over": "completed", "cancelled": "cancelled"}


class Checkout(StatesGroup):
    delivery = State()
    address = State()
    phone = State()
    code = State()
    confirm = State()


class Receipt(StatesGroup):
    waiting = State()


class NewProduct(StatesGroup):
    kind = State()
    name = State()
    price = State()
    stock = State()
    photo = State()


class Edit(StatesGroup):
    value = State()


def money(amount):
    return f"{amount:,} {CURRENCY}".replace(",", " ")


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=data) for text, data in row] for row in rows if row])


MENU = kb([("Catalog", "catalog")], [("Cart", "cart"), ("My orders", "mine")])


def number(text, low):
    value = (text or "").replace(" ", "")
    if not (value.isascii() and value.isdigit()) or not low <= int(value) <= 10**9:
        raise ShopError(f"Please send a whole number, {low} or more")
    return int(value)


async def send(bot, chat_id, text, markup=None, photo=None, document=None):
    """Send without letting one blocked chat break the whole flow."""
    for attempt in range(2):
        try:
            if photo:
                return await bot.send_photo(chat_id, photo, caption=text[:1024], reply_markup=markup)
            if document:
                return await bot.send_document(chat_id, document, caption=text[:1024], reply_markup=markup)
            return await bot.send_message(chat_id, text[:4096], reply_markup=markup)
        except TelegramRetryAfter as error:
            if attempt:
                break
            await asyncio.sleep(error.retry_after)
        except TelegramAPIError as error:
            log.warning("could not write to %s: %s", chat_id, error)
            return None
    return None


def order_text(shop, order, for_admin=False):
    lines = [f"Order #{order['id']}: {STATE_NAMES[order['state']]}", ""]
    lines += [f"{i['name']} x {i['qty']}: {money(i['price'] * i['qty'])}" for i in shop.items(order["id"])]
    if order["discount"]:
        lines.append(f"Promo code: -{money(order['discount'])}")
    if order["gift_used"]:
        lines.append(f"Gift card: -{money(order['gift_used'])}")
    lines.append(f"To pay: {money(order['total'])}")
    lines.append("Pickup" if order["delivery"] == "pickup" else f"Courier: {order['address']}")
    if for_admin:
        lines += [f"Phone: {order['phone']}", f"Customer ID: {order['user_id']}"]
    return "\n".join(lines)


def admin_buttons(order):
    oid, state = order["id"], order["state"]
    if state == "receipt_sent":
        return kb([("Confirm payment", f"a:paid:{oid}")], [("No payment", f"a:awaiting_payment:{oid}"),
                                                          ("Cancel", f"a:cancelled:{oid}")])
    if state == "awaiting_payment":
        return kb([("Cancel", f"a:cancelled:{oid}")])
    if state == "paid":
        return kb([("Handed over", f"a:handed_over:{oid}")])
    return None


class Errors(BaseMiddleware):
    """Show broken rules to the user and always answer button presses."""
    async def __call__(self, handler, event, data):
        bot, user = data["bot"], event.from_user
        try:
            result = await handler(event, data)
        except ShopError as error:
            await send(bot, user.id, str(error))
            result = None
        if isinstance(event, CallbackQuery):
            try:
                await event.answer()
            except TelegramAPIError:
                pass  # the press is too old to answer
        return result


def build(shop, admin_ids):
    admins = frozenset(admin_ids)
    dp, admin, user = Dispatcher(), Router(), Router()
    dp.message.filter(F.chat.type == "private")
    for router in (admin, user):
        router.message.middleware(Errors())
        router.callback_query.middleware(Errors())
    # Every admin handler is behind this check, whatever button was pressed.
    admin.message.filter(F.from_user.id.in_(admins))
    admin.callback_query.filter(F.from_user.id.in_(admins))

    async def notify_admins(bot, order_id):
        order = shop.order(order_id)
        files = {order["receipt_kind"]: order["receipt"]} if order["receipt"] else {}
        for admin_id in admins:
            await send(bot, admin_id, order_text(shop, order, True), admin_buttons(order), **files)

    # ---------- owner ----------
    @admin.message(Command("admin"))
    async def admin_menu(message: Message, state: FSMContext):
        await state.clear()
        await message.answer("Shop admin\n\nNew promo code: /promo CODE PERCENT USES", reply_markup=kb(
            [("Orders", "a:orders")], [("Products", "a:products"), ("Add product", "a:new")]))

    @admin.message(Command("promo"))
    async def promo(message: Message, command: CommandObject):
        parts = (command.args or "").split()
        if len(parts) != 3 or number(parts[1], 1) > 100:
            raise ShopError("Example: /promo WINTER 10 50")
        shop.add_promo(parts[0], number(parts[1], 1), number(parts[2], 1))
        await message.answer(f"Promo code {parts[0].upper()} is active")

    @admin.callback_query(F.data == "a:orders")
    async def admin_orders(cb: CallbackQuery, bot: Bot):
        orders = shop.open_orders()
        await send(bot, cb.from_user.id, "Open orders" if orders else "No open orders", kb(
            *[[(f"#{o['id']} {STATE_NAMES[o['state']]}, {money(o['total'])}", f"a:show:{o['id']}")] for o in orders]))

    @admin.callback_query(F.data.startswith("a:show:"))
    async def admin_order(cb: CallbackQuery, bot: Bot):
        order = shop.order(int(cb.data.split(":")[2]))
        files = {order["receipt_kind"]: order["receipt"]} if order["receipt"] else {}
        await send(bot, cb.from_user.id, order_text(shop, order, True), admin_buttons(order), **files)

    @admin.callback_query(F.data.regexp(r"^a:(paid|awaiting_payment|cancelled|handed_over):\d+$"))
    async def admin_move(cb: CallbackQuery, bot: Bot):
        _, new, oid = cb.data.split(":")
        if not shop.admin_move(int(oid), new):
            await send(bot, cb.from_user.id, f"Order #{oid}: already done")
            return
        order = shop.order(int(oid))
        await send(bot, cb.from_user.id, f"Order #{oid}: {STATE_NAMES[new]}", admin_buttons(order))
        text = {"paid": f"Payment for order #{oid} is confirmed. Thank you!",
                "awaiting_payment": f"We couldn't find the payment for order #{oid}. Please check it and send the receipt again.",
                "cancelled": f"Order #{oid} is cancelled.",
                "handed_over": f"Order #{oid} is completed. Thank you!"}[new]
        if new == "paid":
            codes = shop.gift_codes(int(oid))
            if codes:
                text += "\n\nGift cards:\n" + "\n".join(f"{c['code']}: {money(c['balance'])}" for c in codes)
            if order["delivery"] == "pickup":
                text += f"\n\n{PICKUP_TEXT}"
        if await send(bot, order["user_id"], text) is None:
            await send(bot, cb.from_user.id, "The customer didn't get this message. Please contact them yourself.")

    @admin.callback_query(F.data == "a:products")
    async def admin_products(cb: CallbackQuery, bot: Bot):
        rows = [[(f"{'' if p['active'] else 'hidden: '}{p['name'][:30]}, {p['stock']} pcs", f"a:p:{p['id']}")]
                for p in shop.products(include_hidden=True)]
        await send(bot, cb.from_user.id, "Products" if rows else "No products yet", kb(*rows[:90]))

    @admin.callback_query(F.data.startswith("a:p:"))
    async def admin_product(cb: CallbackQuery, bot: Bot):
        p = shop.product(int(cb.data.split(":")[2]))
        await send(bot, cb.from_user.id, f"{p['name']}\n{money(p['price'])}, in stock: {p['stock']}", kb(
            [("Price", f"a:e:price:{p['id']}"), ("Stock", f"a:e:stock:{p['id']}")],
            [("Hide" if p["active"] else "Show", f"a:t:{p['id']}")]), photo=p["photo"])

    @admin.callback_query(F.data.startswith("a:t:"))
    async def admin_toggle(cb: CallbackQuery, bot: Bot):
        p = shop.product(int(cb.data.split(":")[2]))
        shop.set_product(p["id"], "active", 0 if p["active"] else 1)
        await send(bot, cb.from_user.id, "Hidden" if p["active"] else "Visible")

    @admin.callback_query(F.data.startswith("a:e:"))
    async def admin_edit(cb: CallbackQuery, bot: Bot, state: FSMContext):
        _, _, field, pid = cb.data.split(":")
        await state.set_state(Edit.value)
        await state.set_data({"field": field, "pid": int(pid)})
        await send(bot, cb.from_user.id, f"Send the new {field}")

    @admin.message(Edit.value, F.text, ~F.text.startswith("/"))
    async def admin_edit_value(message: Message, state: FSMContext):
        data = await state.get_data()
        shop.set_product(data["pid"], data["field"], number(message.text, 1 if data["field"] == "price" else 0))
        await state.clear()
        await message.answer("Saved")

    @admin.callback_query(F.data == "a:new")
    async def new_product(cb: CallbackQuery, bot: Bot, state: FSMContext):
        await state.set_state(NewProduct.kind)
        await send(bot, cb.from_user.id, "What is it?", kb([("Product", "a:k:item"), ("Gift card", "a:k:gift")]))

    @admin.callback_query(NewProduct.kind, F.data.in_({"a:k:item", "a:k:gift"}))
    async def new_kind(cb: CallbackQuery, bot: Bot, state: FSMContext):
        await state.update_data(kind=cb.data.split(":")[2])
        await state.set_state(NewProduct.name)
        await send(bot, cb.from_user.id, "Name?")

    @admin.message(NewProduct.name, F.text, ~F.text.startswith("/"))
    async def new_name(message: Message, state: FSMContext):
        await state.update_data(name=message.text.strip()[:100])
        await state.set_state(NewProduct.price)
        await message.answer(f"Price in {CURRENCY}?")

    @admin.message(NewProduct.price, F.text, ~F.text.startswith("/"))
    async def new_price(message: Message, state: FSMContext):
        await state.update_data(price=number(message.text, 1))
        await state.set_state(NewProduct.stock)
        await message.answer("How many in stock?")

    @admin.message(NewProduct.stock, F.text, ~F.text.startswith("/"))
    async def new_stock(message: Message, state: FSMContext):
        await state.update_data(stock=number(message.text, 0))
        await state.set_state(NewProduct.photo)
        await message.answer("Send a photo", reply_markup=kb([("Without a photo", "a:nophoto")]))

    async def save_product(bot, chat_id, state, photo):
        data = await state.get_data()
        await state.clear()
        shop.add_product(data["kind"], data["name"], data["price"], data["stock"], photo)
        await send(bot, chat_id, f"Added: {data['name']}", kb([("Add another", "a:new")]))

    @admin.message(NewProduct.photo, F.photo)
    async def new_photo(message: Message, bot: Bot, state: FSMContext):
        await save_product(bot, message.chat.id, state, message.photo[-1].file_id)

    @admin.callback_query(NewProduct.photo, F.data == "a:nophoto")
    async def new_no_photo(cb: CallbackQuery, bot: Bot, state: FSMContext):
        await save_product(bot, cb.from_user.id, state, None)

    # ---------- customer ----------
    @user.message(CommandStart())
    async def start(message: Message, state: FSMContext):
        await state.clear()
        await message.answer("Welcome! Choose a section:", reply_markup=MENU)

    @user.callback_query(F.data == "catalog")
    async def catalog(cb: CallbackQuery, bot: Bot):
        rows = [[(f"{p['name'][:40]}, {money(p['price'])}", f"p:{p['id']}")] for p in shop.products()]
        await send(bot, cb.from_user.id, "Catalog" if rows else "Nothing here yet",
                   kb(*rows[:90], [("Cart", "cart")]))

    @user.callback_query(F.data.startswith("p:"))
    async def card(cb: CallbackQuery, bot: Bot):
        p = shop.product(int(cb.data[2:]))
        if p is None or not p["active"]:
            raise ShopError("This product is no longer available")
        await send(bot, cb.from_user.id, f"{p['name']}\n{money(p['price'])}", kb(
            [("Add to cart", f"add:{p['id']}")], [("Catalog", "catalog"), ("Cart", "cart")]), photo=p["photo"])

    async def show_cart(bot, user_id):
        items = shop.cart(user_id)
        if not items:
            await send(bot, user_id, "The cart is empty", kb([("Catalog", "catalog")]))
            return
        text = "\n".join(f"{i['name']} x {i['qty']}: {money(i['price'] * i['qty'])}" for i in items)
        rows = [[(f"- {i['name'][:20]}", f"dec:{i['id']}"), (f"+ {i['name'][:20]}", f"add:{i['id']}")] for i in items]
        await send(bot, user_id, f"Cart\n\n{text}\n\nTotal: {money(sum(i['price'] * i['qty'] for i in items))}",
                   kb(*rows[:45], [("Check out", "checkout")], [("Catalog", "catalog")]))

    @user.callback_query(F.data == "cart")
    async def cart(cb: CallbackQuery, bot: Bot):
        await show_cart(bot, cb.from_user.id)

    @user.callback_query(F.data.regexp(r"^(add|dec):\d+$"))
    async def change(cb: CallbackQuery, bot: Bot):
        action, pid = cb.data.split(":")
        shop.change_cart(cb.from_user.id, int(pid), 1 if action == "add" else -1)
        await show_cart(bot, cb.from_user.id)

    @user.callback_query(F.data == "checkout")
    async def checkout(cb: CallbackQuery, bot: Bot, state: FSMContext):
        shop.quote(cb.from_user.id)
        await state.clear()
        await state.set_state(Checkout.delivery)
        await send(bot, cb.from_user.id, "How would you like to get it?",
                   kb([("Pickup", "d:pickup"), ("Courier", "d:courier")]))

    @user.callback_query(Checkout.delivery, F.data.in_({"d:pickup", "d:courier"}))
    async def delivery(cb: CallbackQuery, bot: Bot, state: FSMContext):
        await state.update_data(delivery=cb.data[2:], address=None)
        courier = cb.data == "d:courier"
        await state.set_state(Checkout.address if courier else Checkout.phone)
        await send(bot, cb.from_user.id, "Delivery address?" if courier else "Your phone number?")

    @user.message(Checkout.address, F.text, ~F.text.startswith("/"))
    async def address(message: Message, state: FSMContext):
        await state.update_data(address=message.text.strip()[:300])
        await state.set_state(Checkout.phone)
        await message.answer("Your phone number?")

    @user.message(Checkout.phone, F.text, ~F.text.startswith("/"))
    async def phone(message: Message, state: FSMContext):
        if sum(c.isdigit() for c in message.text) < 7:
            raise ShopError("That doesn't look like a phone number. Please try again")
        await state.update_data(phone=message.text.strip()[:40])
        await state.set_state(Checkout.code)
        await message.answer("Promo code or gift card?", reply_markup=kb([("No code", "nocode")]))

    async def summary(bot, user_id, state, code):
        q = shop.quote(user_id, code)
        await state.update_data(code=code, total=q["total"])
        await state.set_state(Checkout.confirm)
        lines = [f"{i['name']} x {i['qty']}: {money(i['price'] * i['qty'])}" for i in q["items"]]
        if q["discount"] or q["gift_used"]:
            lines.append(f"Code: -{money(q['discount'] + q['gift_used'])}")
        await send(bot, user_id, "\n".join(lines) + f"\n\nTo pay: {money(q['total'])}",
                   kb([("Place order", "place")], [("Change cart", "cart")]))

    @user.message(Checkout.code, F.text, ~F.text.startswith("/"))
    async def with_code(message: Message, bot: Bot, state: FSMContext):
        await summary(bot, message.from_user.id, state, message.text)

    @user.callback_query(Checkout.code, F.data == "nocode")
    async def without_code(cb: CallbackQuery, bot: Bot, state: FSMContext):
        await summary(bot, cb.from_user.id, state, None)

    @user.callback_query(Checkout.confirm, F.data == "place")
    async def place(cb: CallbackQuery, bot: Bot, state: FSMContext):
        data = await state.get_data()
        await state.clear()
        oid = shop.create_order(cb.from_user.id, data["delivery"], data["address"], data["phone"],
                                data["code"], data["total"])
        order = shop.order(oid)
        if order["state"] == "receipt_sent":
            await send(bot, cb.from_user.id, f"Order #{oid} is placed. The shop will confirm it soon.")
            await notify_admins(bot, oid)
            return
        await send(bot, cb.from_user.id, order_text(shop, order) + f"\n\n{PAYMENT_TEXT}\n\n"
                   f"Unpaid orders are cancelled after {UNPAID_HOURS} hours.",
                   kb([("I've paid, send receipt", f"rcpt:{oid}")], [("Cancel order", f"cx:{oid}")]))

    @user.callback_query(F.data == "mine")
    async def mine(cb: CallbackQuery, bot: Bot):
        orders = shop.orders_of(cb.from_user.id)
        if not orders:
            await send(bot, cb.from_user.id, "No orders yet", MENU)
        for order in orders[:5]:
            buttons = None
            if order["state"] == "awaiting_payment":
                buttons = kb([("Send receipt", f"rcpt:{order['id']}")], [("Cancel order", f"cx:{order['id']}")])
            text = order_text(shop, order)
            codes = shop.gift_codes(order["id"])
            if codes:
                text += "\n\nGift cards:\n" + "\n".join(f"{c['code']}: {money(c['balance'])}" for c in codes)
            await send(bot, cb.from_user.id, text, buttons)

    @user.callback_query(F.data.startswith("cx:"))
    async def cancel(cb: CallbackQuery, bot: Bot):
        shop.cancel_own(cb.from_user.id, int(cb.data[3:]))
        await send(bot, cb.from_user.id, f"Order #{cb.data[3:]} is cancelled", MENU)

    @user.callback_query(F.data.startswith("rcpt:"))
    async def ask_receipt(cb: CallbackQuery, bot: Bot, state: FSMContext):
        order = shop.order(int(cb.data[5:]), cb.from_user.id)
        await state.set_state(Receipt.waiting)
        await state.set_data({"oid": order["id"]})
        await send(bot, cb.from_user.id, f"Send a photo or a file with the receipt for order #{order['id']}")

    @user.message(StateFilter(None, Receipt.waiting), F.photo | F.document)
    async def receipt(message: Message, bot: Bot, state: FSMContext):
        oid = (await state.get_data()).get("oid")
        if oid is None:  # the bot was restarted or the button was skipped
            waiting = [o for o in shop.orders_of(message.from_user.id) if o["state"] == "awaiting_payment"]
            if len(waiting) != 1:
                raise ShopError("Open My orders and choose the order this receipt is for")
            oid = waiting[0]["id"]
        photo = bool(message.photo)
        shop.send_receipt(message.from_user.id, oid, message.photo[-1].file_id if photo else message.document.file_id,
                          "photo" if photo else "document")
        await state.clear()
        await message.answer(f"Got it. The shop will check the payment for order #{oid}.", reply_markup=MENU)
        await notify_admins(bot, oid)

    @user.message()
    async def fallback(message: Message):
        await message.answer("Please use the buttons, or press /start", reply_markup=MENU)

    @user.callback_query()
    async def stale(cb: CallbackQuery, bot: Bot):
        await send(bot, cb.from_user.id, "This button is out of date", MENU)

    dp.include_routers(admin, user)
    return dp


async def housekeeping(bot, shop, folder):
    while True:
        try:
            for order in shop.expire_unpaid(UNPAID_HOURS):
                await send(bot, order["user_id"], f"Order #{order['id']} was not paid in time and is cancelled.")
            today = folder / f"shop-{date.today()}.db"
            if not today.exists():
                shop.backup(str(today))
                for old in sorted(folder.glob("shop-*.db"))[:-14]:
                    old.unlink()
        except Exception:
            log.exception("housekeeping failed")
        await asyncio.sleep(3600)


async def main():
    logging.basicConfig(level=logging.INFO)
    admin_ids = {int(x) for x in os.environ["ADMIN_IDS"].split(",")}
    path = Path(os.getenv("DB_PATH", "data/shop.db"))
    backups = path.parent / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    shop, bot = Shop(str(path)), Bot(os.environ["BOT_TOKEN"])
    task = asyncio.create_task(housekeeping(bot, shop, backups))
    try:
        await build(shop, admin_ids).start_polling(bot)
    finally:
        task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
