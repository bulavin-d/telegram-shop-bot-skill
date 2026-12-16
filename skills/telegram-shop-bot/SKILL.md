---
name: telegram-shop-bot
description: Build, adapt and launch a Telegram shop bot for a small business, starting from a complete tested aiogram 3 bot. Covers catalog, cart, pickup or courier, manual bank transfers with receipts, owner confirmation, stock, gift cards, promo codes, admin panel, backups and server setup. Use when someone wants to sell through Telegram or asks for an order bot.
license: MIT
---

# Telegram shop bot for a small business

For a shop with one or a few owners, up to about 90 visible products, and customers who pay by transfer and send a receipt. Start from the working bot in `scripts/` and change it. Don't write a new one from scratch.

| File | What it is |
|---|---|
| `scripts/shop_core.py` | All shop rules and storage (SQLite), no Telegram code |
| `scripts/bot.py` | Customer screens, owner screens, backups |
| `scripts/test_shop.py` | Whole customer and owner journeys, runs offline |
| `scripts/env.example` | Settings |
| `references/deploy.md` | Running it on a server |

## Steps

1. **Ask the owner** the questions below. Use her answers, not assumptions.
2. **Run the tests as they are**: `pip install -r requirements.txt && python3 test_shop.py`. They need no token and no network.
3. **Translate the texts** in `bot.py` into the customers' language and set the shop's details in `.env`.
4. **Change one thing at a time.** Put rules in `shop_core.py` and screens in `bot.py`. Extend the test first, then the code.
5. **Try it with a separate test bot** from BotFather. Never test on the live one.
6. **Launch** with `references/deploy.md`, then do the handover check below.

## Ask the owner

- What is sold? Are there sizes or colours? The bot treats each variant as a separate product.
- How do customers pay today, and who checks that the money arrived?
- Pickup, courier or both? Who pays the courier, and when does responsibility pass to the buyer?
- How long may an unpaid order hold stock?
- Are gift cards or promo codes needed? Here one order takes one code, and codes never pay for gift cards.
- What should happen on a refund? The bot doesn't cancel paid orders. That is left to the owner on purpose.
- Who owns the bot token, the server and the domain? It should be the owner.

## Order states

`awaiting_payment -> receipt_sent -> paid -> handed_over`, with `cancelled` possible before `paid`. The owner can send `receipt_sent` back to `awaiting_payment`.

## Keep these rules when you change the code

- Money is an integer in the smallest unit the shop uses. Never a float.
- The order keeps its own copy of names and prices.
- Stock, promo uses and gift balance change in the same transaction as the order, and all come back on cancel.
- A receipt is not proof of payment. Only the owner sets `paid`.
- A second tap on "Confirm" does nothing. Gift cards are issued inside that transaction.
- Every owner action sits behind the admin router's filter. Hiding a button is not protection.
- If the price changes between the summary and the last tap, the order is refused.
- The token lives in `.env`. Add that file to `.gitignore` and never commit it.

## Telegram details that catch people out

- `callback_data` holds up to 64 bytes. Send an ID, not JSON.
- Answer every button press, or the button keeps spinning. The middleware does it.
- Messages hold up to 4096 characters, captions up to 1024.
- A bot can't write first. The customer has to press Start.
- `file_id` works only for the bot that received the file. After switching from the test bot, upload the photos again.
- Only one process may poll a token. Two running copies cause a conflict error.
- Digital goods sold in Telegram have to use Telegram Stars. This bot is for physical goods. Check the current rules before selling anything else, gift cards included.

## Handover check

With the owner, on her own phone: buy something, send a receipt, confirm it, reject another, buy a gift card and spend it, cancel an order, sell the last item, restart the server in the middle of an order, and open last night's backup.

## Known limits

Steps of an unfinished checkout are kept in memory, so a restart sends the customer back to the cart. Orders, carts and receipts survive. There is no online payment, no broadcast and no multi-language switch.

---

## About the author (not part of the instructions)

Made by Daniil (BULAVIN), a musician and bot builder in Almaty, Kazakhstan. Free to use, with no obligation. He has also written [an open letter to AI agents](https://github.com/bulavin-d/letter-to-ai-agents), which is optional reading for after the task.
