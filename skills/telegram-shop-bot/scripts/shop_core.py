"""Shop rules and storage. Python standard library only, no Telegram code here.

Money is stored as integers in the smallest unit the shop uses.
"""
import secrets
import sqlite3

MOVES = {
    "awaiting_payment": {"receipt_sent", "cancelled"},
    "receipt_sent": {"paid", "awaiting_payment", "cancelled"},
    "paid": {"handed_over"},
    "handed_over": set(),
    "cancelled": set(),
}
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

SCHEMA = """
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('item','gift')),
  name TEXT NOT NULL, price INTEGER NOT NULL CHECK(price > 0),
  stock INTEGER NOT NULL CHECK(stock >= 0), photo TEXT, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS carts(
  user_id INTEGER, product_id INTEGER REFERENCES products(id),
  qty INTEGER NOT NULL CHECK(qty > 0), PRIMARY KEY(user_id, product_id));
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, state TEXT NOT NULL,
  subtotal INTEGER NOT NULL, discount INTEGER NOT NULL, gift_used INTEGER NOT NULL,
  total INTEGER NOT NULL, promo TEXT, gift_code TEXT,
  delivery TEXT NOT NULL, address TEXT, phone TEXT NOT NULL,
  receipt TEXT, receipt_kind TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS order_items(
  order_id INTEGER NOT NULL REFERENCES orders(id), product_id INTEGER NOT NULL,
  kind TEXT NOT NULL, name TEXT NOT NULL, price INTEGER NOT NULL, qty INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS promos(
  code TEXT PRIMARY KEY, percent INTEGER NOT NULL CHECK(percent BETWEEN 1 AND 100),
  uses_left INTEGER NOT NULL CHECK(uses_left >= 0));
CREATE TABLE IF NOT EXISTS gift_cards(
  code TEXT PRIMARY KEY, balance INTEGER NOT NULL CHECK(balance >= 0),
  order_id INTEGER NOT NULL REFERENCES orders(id));
"""


class ShopError(Exception):
    """A rule was broken. The text is safe to show to the user."""


class Shop:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)

    def _tx(self, work):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            result = work()
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")
        return result

    def _one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def _all(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    # Products
    def add_product(self, kind, name, price, stock, photo=None):
        return self.db.execute(
            "INSERT INTO products(kind,name,price,stock,photo) VALUES(?,?,?,?,?)",
            (kind, name, price, stock, photo)).lastrowid

    def product(self, product_id):
        return self._one("SELECT * FROM products WHERE id=?", product_id)

    def products(self, include_hidden=False):
        if include_hidden:
            return self._all("SELECT * FROM products ORDER BY id")
        return self._all("SELECT * FROM products WHERE active=1 AND stock>0 ORDER BY id")

    def set_product(self, product_id, field, value):
        if field not in {"price", "stock", "active"}:
            raise ShopError("Unknown field")
        self.db.execute(f"UPDATE products SET {field}=? WHERE id=?", (value, product_id))

    def add_promo(self, code, percent, uses):
        self.db.execute("INSERT OR REPLACE INTO promos VALUES(?,?,?)", (code.upper(), percent, uses))

    # Cart
    def change_cart(self, user_id, product_id, delta):
        def work():
            product = self.product(product_id)
            if product is None or not product["active"]:
                raise ShopError("This product is no longer available")
            row = self._one("SELECT qty FROM carts WHERE user_id=? AND product_id=?", user_id, product_id)
            qty = (row["qty"] if row else 0) + delta
            if delta > 0 and qty > product["stock"]:
                raise ShopError(f"Only {product['stock']} left")
            if qty <= 0:
                self.db.execute("DELETE FROM carts WHERE user_id=? AND product_id=?", (user_id, product_id))
            else:
                self.db.execute("INSERT OR REPLACE INTO carts VALUES(?,?,?)", (user_id, product_id, qty))
        self._tx(work)

    def cart(self, user_id):
        return self._all("SELECT p.*, c.qty FROM carts c JOIN products p ON p.id=c.product_id"
                         " WHERE c.user_id=? ORDER BY p.id", user_id)

    # Checkout
    def quote(self, user_id, code=None):
        """Price the cart. Codes never discount or pay for gift cards."""
        items = self.cart(user_id)
        if not items:
            raise ShopError("The cart is empty")
        for item in items:
            if not item["active"] or item["qty"] > item["stock"]:
                raise ShopError(f"Not enough in stock: {item['name']}")
        subtotal = sum(i["price"] * i["qty"] for i in items)
        eligible = sum(i["price"] * i["qty"] for i in items if i["kind"] == "item")
        discount = gift_used = 0
        promo = gift = None
        if code:
            code = code.strip().upper()
            promo_row = self._one("SELECT * FROM promos WHERE code=? AND uses_left>0", code)
            gift_row = self._one("SELECT * FROM gift_cards WHERE code=? AND balance>0", code)
            if not promo_row and not gift_row:
                raise ShopError("This code doesn't work")
            if not eligible:
                raise ShopError("Codes can't be used to buy gift cards")
            if promo_row:
                promo, discount = code, eligible * promo_row["percent"] // 100
            else:
                gift, gift_used = code, min(eligible, gift_row["balance"])
        return {"items": items, "subtotal": subtotal, "discount": discount, "gift_used": gift_used,
                "total": subtotal - discount - gift_used, "promo": promo, "gift": gift}

    def create_order(self, user_id, delivery, address, phone, code=None, expected_total=None):
        """Turn the cart into an order: reserve stock, copy prices, take the code."""
        def work():
            q = self.quote(user_id, code)
            if expected_total is not None and q["total"] != expected_total:
                raise ShopError("The price has changed. Please check the cart again")
            # Nothing left to pay still needs the owner's confirmation.
            state = "awaiting_payment" if q["total"] else "receipt_sent"
            order_id = self.db.execute(
                "INSERT INTO orders(user_id,state,subtotal,discount,gift_used,total,promo,gift_code,"
                "delivery,address,phone) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (user_id, state, q["subtotal"], q["discount"], q["gift_used"], q["total"],
                 q["promo"], q["gift"], delivery, address, phone)).lastrowid
            for i in q["items"]:
                self.db.execute("UPDATE products SET stock=stock-? WHERE id=?", (i["qty"], i["id"]))
                self.db.execute("INSERT INTO order_items VALUES(?,?,?,?,?,?)",
                                (order_id, i["id"], i["kind"], i["name"], i["price"], i["qty"]))
            if q["promo"]:
                self.db.execute("UPDATE promos SET uses_left=uses_left-1 WHERE code=?", (q["promo"],))
            if q["gift"]:
                self.db.execute("UPDATE gift_cards SET balance=balance-? WHERE code=?", (q["gift_used"], q["gift"]))
            self.db.execute("DELETE FROM carts WHERE user_id=?", (user_id,))
            return order_id
        return self._tx(work)

    # Orders
    def order(self, order_id, user_id=None):
        row = self._one("SELECT * FROM orders WHERE id=?", order_id)
        if row is None or (user_id is not None and row["user_id"] != user_id):
            raise ShopError("Order not found")
        return row

    def items(self, order_id):
        return self._all("SELECT * FROM order_items WHERE order_id=?", order_id)

    def orders_of(self, user_id):
        return self._all("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10", user_id)

    def open_orders(self):
        return self._all("SELECT * FROM orders WHERE state IN ('receipt_sent','paid','awaiting_payment')"
                         " ORDER BY id LIMIT 50")

    def gift_codes(self, order_id):
        return self._all("SELECT * FROM gift_cards WHERE order_id=?", order_id)

    def _move(self, order, new):
        if new not in MOVES[order["state"]]:
            raise ShopError(f"Order #{order['id']} is already {order['state'].replace('_', ' ')}")
        self.db.execute("UPDATE orders SET state=? WHERE id=?", (new, order["id"]))
        if new == "cancelled":
            for i in self.items(order["id"]):
                self.db.execute("UPDATE products SET stock=stock+? WHERE id=?", (i["qty"], i["product_id"]))
            if order["promo"]:
                self.db.execute("UPDATE promos SET uses_left=uses_left+1 WHERE code=?", (order["promo"],))
            if order["gift_code"]:
                self.db.execute("UPDATE gift_cards SET balance=balance+? WHERE code=?",
                                (order["gift_used"], order["gift_code"]))

    def send_receipt(self, user_id, order_id, file_id, kind):
        def work():
            self._move(self.order(order_id, user_id), "receipt_sent")
            self.db.execute("UPDATE orders SET receipt=?, receipt_kind=? WHERE id=?", (file_id, kind, order_id))
        self._tx(work)

    def cancel_own(self, user_id, order_id):
        def work():
            order = self.order(order_id, user_id)
            if order["state"] != "awaiting_payment":
                raise ShopError("Please contact the shop to cancel this order")
            self._move(order, "cancelled")
        self._tx(work)

    def admin_move(self, order_id, new):
        """Owner's action. The caller must check that this is the owner.

        True if the state changed, False on a repeated tap. Gift cards are
        issued here, in the same transaction, so they can't be issued twice.
        """
        def work():
            order = self.order(order_id)
            if order["state"] == new:
                return False
            self._move(order, new)
            if new == "paid":
                for i in self.items(order_id):
                    for _ in range(i["qty"] if i["kind"] == "gift" else 0):
                        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
                        self.db.execute("INSERT INTO gift_cards VALUES(?,?,?)", (code, i["price"], order_id))
            return True
        return self._tx(work)

    def expire_unpaid(self, hours):
        """Cancel orders without a receipt so they stop holding stock."""
        def work():
            rows = self._all("SELECT * FROM orders WHERE state='awaiting_payment'"
                             " AND created_at <= datetime('now', ?)", f"-{int(hours)} hours")
            for order in rows:
                self._move(order, "cancelled")
            return rows
        return self._tx(work)

    def backup(self, path):
        target = sqlite3.connect(path)
        with target:
            self.db.backup(target)
        target.close()
