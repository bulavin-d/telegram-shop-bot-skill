"""Runs whole customer and owner journeys without touching Telegram.

    python3 test_shop.py
"""
import asyncio
import itertools
import os
import tempfile
from datetime import datetime

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import CallbackQuery, Chat, Document, Message, PhotoSize, Update, User

import bot as app
from shop_core import Shop, ShopError

OWNER, ANN, BOB = 1, 10, 11
ids = itertools.count(1)


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent, self.answered, self.blocked = [], 0, set()

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if name == "AnswerCallbackQuery":
            self.answered += 1
            return True
        if method.chat_id in self.blocked:
            raise TelegramForbiddenError(method=method, message="bot was blocked by the user")
        buttons = [b for row in (method.reply_markup.inline_keyboard if method.reply_markup else []) for b in row]
        assert all(len(b.callback_data.encode()) <= 64 for b in buttons), "callback_data is too long"
        self.sent.append((method.chat_id, getattr(method, "text", None) or method.caption or "",
                          [b.callback_data for b in buttons], name))
        return Message(message_id=next(ids), date=datetime.now(), chat=Chat(id=method.chat_id, type="private"))


class World:
    def __init__(self, path):
        self.path, self.session = path, FakeSession()
        self.bot = Bot("1:TEST", session=self.session)
        self.restart()

    def restart(self):
        self.shop = Shop(self.path)
        self.dp = app.build(self.shop, {OWNER})

    def _user(self, uid):
        return User(id=uid, is_bot=False, first_name="T")

    async def _feed(self, **kw):
        self.session.sent.clear()
        await self.dp.feed_update(self.bot, Update(update_id=next(ids), **kw))
        return list(self.session.sent)

    async def say(self, uid, text=None, **kw):
        return await self._feed(message=Message(message_id=next(ids), date=datetime.now(), text=text,
                                chat=Chat(id=uid, type="private"), from_user=self._user(uid), **kw))

    async def tap(self, uid, data):
        before = self.session.answered
        out = await self._feed(callback_query=CallbackQuery(id=str(next(ids)), chat_instance="x",
                               from_user=self._user(uid), data=data))
        assert self.session.answered == before + 1, f"button {data} was not answered"
        return out

    async def photo(self, uid):
        return await self.say(uid, photo=[PhotoSize(file_id="F", file_unique_id="U", width=1, height=1)])

    async def order(self, uid, product, code=None, courier=False):
        await self.tap(uid, f"add:{product}")
        await self.tap(uid, "checkout")
        await self.tap(uid, "d:courier" if courier else "d:pickup")
        if courier:
            await self.say(uid, "Main street 1")
        await self.say(uid, "+7 700 000 00 00")
        out = await (self.say(uid, code) if code else self.tap(uid, "nocode"))
        assert "place" in out[-1][2], out
        return await self.tap(uid, "place")


async def add_product(w, kind, name, price, stock):
    await w.say(OWNER, "/admin")
    await w.tap(OWNER, "a:new")
    await w.tap(OWNER, f"a:k:{kind}")
    await w.say(OWNER, name)
    await w.say(OWNER, str(price))
    await w.say(OWNER, str(stock))
    out = await w.tap(OWNER, "a:nophoto")
    assert out[-1][1] == f"Added: {name}", out


async def journeys(path):
    w = World(path)
    stock = lambda pid: w.shop.product(pid)["stock"]
    await add_product(w, "item", "Candle", 5000, 3)
    await add_product(w, "gift", "Gift card", 10000, 5)
    assert "p:1" in (await w.tap(ANN, "catalog"))[0][2]

    # ordinary purchase by courier
    out = await w.order(ANN, 1, courier=True)
    assert "rcpt:1" in out[-1][2] and stock(1) == 2
    assert (await w.tap(ANN, "place"))[0][1] == "This button is out of date", "double tap made a second order"
    await w.tap(ANN, "rcpt:1")
    out = await w.photo(ANN)
    assert any(c == OWNER and "a:paid:1" in b and n == "SendPhoto" for c, _, b, n in out), out

    # strangers can't act as the owner or touch someone else's order
    for data in ("a:paid:1", "a:orders", "a:e:price:1", "a:t:1"):
        await w.tap(BOB, data)
    await w.say(BOB, "/promo FREE 100 99")
    await w.tap(BOB, "cx:1")
    await w.tap(BOB, "rcpt:1")
    assert w.shop.order(1)["state"] == "receipt_sent"
    assert w.shop._one("SELECT COUNT(*) n FROM promos")["n"] == 0

    # owner rejects, customer sends again after a restart without pressing anything
    await w.tap(OWNER, "a:awaiting_payment:1")
    w.restart()
    await w.photo(ANN)
    assert w.shop.order(1)["state"] == "receipt_sent"
    assert any(c == ANN for c, *_ in await w.tap(OWNER, "a:paid:1"))
    assert "already" in (await w.tap(OWNER, "a:paid:1"))[0][1]
    await w.tap(OWNER, "a:cancelled:1")
    assert w.shop.order(1)["state"] == "paid", "a paid order was cancelled"

    # gift card: bought, issued once, then used to pay
    await w.order(ANN, 2)
    await w.tap(ANN, "rcpt:2")
    await w.say(ANN, document=Document(file_id="D", file_unique_id="DU"))
    await w.tap(OWNER, "a:paid:2")
    await w.tap(OWNER, "a:paid:2")
    codes = w.shop.gift_codes(2)
    assert len(codes) == 1 and codes[0]["balance"] == 10000
    code = codes[0]["code"]
    await w.order(BOB, 1, code=code.lower())
    assert w.shop.order(3)["total"] == 0 and w.shop.order(3)["state"] == "receipt_sent"
    assert w.shop.gift_codes(2)[0]["balance"] == 5000
    await w.tap(OWNER, "a:cancelled:3")
    assert w.shop.gift_codes(2)[0]["balance"] == 10000 and stock(1) == 2, "cancel didn't return everything"

    # a gift card can't buy a gift card, a wrong code is refused
    w.shop.change_cart(BOB, 2, 1)
    for bad in (code, "NOPE"):
        try:
            w.shop.quote(BOB, bad)
            raise AssertionError("bad code accepted")
        except ShopError:
            pass
    w.shop.change_cart(BOB, 2, -1)

    # promo code: limited uses, returned on cancel
    await w.say(OWNER, "/promo winter 10 1")
    await w.order(BOB, 1, code="Winter")
    assert w.shop.order(4)["total"] == 4500
    assert w.shop._one("SELECT uses_left FROM promos")["uses_left"] == 0
    await w.tap(BOB, "cx:4")
    assert w.shop._one("SELECT uses_left FROM promos")["uses_left"] == 1 and stock(1) == 2

    # price changed between the summary and the last tap
    await w.tap(BOB, "add:1")
    await w.tap(BOB, "checkout")
    await w.tap(BOB, "d:pickup")
    await w.say(BOB, "87000000000")
    await w.tap(BOB, "nocode")
    await w.tap(OWNER, "a:e:price:1")
    await w.say(OWNER, "6000")
    assert "price has changed" in (await w.tap(BOB, "place"))[0][1]
    w.shop.change_cart(BOB, 1, -1)

    # two people want the last one
    await w.tap(OWNER, "a:e:stock:1")
    await w.say(OWNER, "1")
    await w.tap(ANN, "add:1")
    await w.order(BOB, 1)
    assert "Not enough" in (await w.tap(ANN, "checkout"))[0][1] and stock(1) == 0

    # unpaid order expires, a customer who blocked the bot doesn't break anything
    w.shop.db.execute("UPDATE orders SET created_at=datetime('now','-30 hours') WHERE id=5")
    assert [o["id"] for o in w.shop.expire_unpaid(24)] == [5] and stock(1) == 1
    w.session.blocked.add(ANN)
    out = await w.tap(OWNER, "a:handed_over:1")
    assert w.shop.order(1)["state"] == "handed_over" and "didn't get" in out[-1][1]

    # wrong input in admin and a backup that opens
    await w.tap(OWNER, "a:e:price:1")
    assert "whole number" in (await w.say(OWNER, "-5"))[0][1]
    w.shop.backup(path + ".bak")
    assert len(Shop(path + ".bak").orders_of(BOB)) == 3


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(journeys(os.path.join(folder, "shop.db")))
    print("all journeys passed")
