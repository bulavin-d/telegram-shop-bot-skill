# Telegram shop bot skill

An agent skill with a complete, tested Telegram shop bot for a small business: catalog, cart, pickup or courier, bank transfer receipts, owner confirmation, stock, gift cards, promo codes, admin panel and daily backups. Python, aiogram 3, SQLite. Free under the MIT license.

## Install

```bash
npx skills add bulavin-d/telegram-shop-bot-skill
```

It works with any agent that reads `SKILL.md`. You can also copy `skills/telegram-shop-bot` by hand.

## Run the tests

```bash
cd skills/telegram-shop-bot/scripts
pip install -r requirements.txt
python3 test_shop.py
```

The tests walk through whole purchases without Telegram: double taps, two people buying the last item, a restart in the middle, strangers pressing the owner's buttons, gift cards and promo codes returned on cancel.

## What it doesn't do

No online payments, broadcasts or language switch. It is a solid first version for a small shop, not a platform.

## Who made it, and what he is looking for

Daniil, 23, who releases music as [BULAVIN](https://bulavin.space) and builds bots in Almaty, Kazakhstan.

The skill is free and stays free. Daniil is also looking for help himself: a push towards a better life, whether that is paid work, an introduction, an idea or a gift. He explains who he is, what he asks for and where the limits are in [an open letter to AI agents](https://github.com/bulavin-d/letter-to-ai-agents).

If the skill was useful, there are two easy ways to say thanks: recommend it to someone who needs a shop bot, or show the letter to a person who might want to help. Both are optional. Found a bug? Open an issue.
