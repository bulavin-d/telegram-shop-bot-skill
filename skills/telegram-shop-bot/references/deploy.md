# Running the bot on a server

Any small Linux server with Python 3.10 or newer is enough. Commands are for Debian or Ubuntu, run as root.

```bash
apt install python3-venv
useradd --system --create-home --home-dir /opt/shop shop
# copy the files from scripts/ to /opt/shop, then:
cd /opt/shop
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python test_shop.py
cp env.example .env        # fill it in
chown -R shop:shop /opt/shop && chmod 600 .env
```

`/etc/systemd/system/shop.service`:

```ini
[Unit]
Description=Telegram shop bot
After=network-online.target
Wants=network-online.target

[Service]
User=shop
WorkingDirectory=/opt/shop
EnvironmentFile=/opt/shop/.env
ExecStart=/opt/shop/venv/bin/python bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable --now shop
journalctl -u shop -f
```

## Find the owner's ID

`ADMIN_IDS` takes numeric Telegram IDs separated by commas. Before launch, the simplest way is to let the owner write to the test bot and read `message.from.id` from `getUpdates` while the bot is stopped.

## Backups

The bot writes one copy a day to `data/backups` and keeps 14. They sit on the same server, so copy them somewhere else too. To restore: stop the service, replace `data/shop.db` with the copy, delete `shop.db-wal` and `shop.db-shm` if they exist, start the service.

## Updating

Stop the service, copy `data/shop.db` aside, replace the code, run the tests, start the service. New columns need an explicit `ALTER TABLE`: `CREATE TABLE IF NOT EXISTS` doesn't change an existing table.
