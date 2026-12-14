"""Fill data/shop.db with test products, stock and reviews.

data/shop.db is the application's only database. This script owns the
products, stock and reviews tables; the sessions table belongs to the
web app (auth.py) and is left alone.

Safe to re-run: the three catalogue tables are dropped and rebuilt, so
every run starts from the same known data.

Run:  python seed_db.py
"""
import json
import sqlite3
from pathlib import Path

PROJECT_DIR = Path(__file__).parent
DEFAULT_DB_PATH = PROJECT_DIR / "data" / "shop.db"

# Each product is chosen to test a policy rule:
#   - prices either side of the £50 free-delivery threshold
#   - hazardous gas canisters (standard delivery, mainland only, no returns)
#   - age-restricted knives (18+, signed-for delivery)
#   - earbuds (hygiene returns rule) with no waterproof rating listed
#   - sale prices, a size that costs extra, a discontinued item
#   - items in only one warehouse, and items out of stock everywhere
PRODUCTS = [
    {
        "sku": "AUD-001", "name": "Arden Over-Ear Wireless Headphones",
        "category": "audio", "brand": "Arden", "price": 129.00, "sale_price": None,
        "description": "Over-ear wireless headphones with active noise cancelling.",
        "specs": {"battery_life": "30 hours", "weight": "250 g", "bluetooth": "5.3"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "AUD-002", "name": "Arden Sport Earbuds",
        "category": "audio", "brand": "Arden", "price": 59.99, "sale_price": 44.99,
        "description": "In-ear wireless earbuds with ear hooks for running and the gym.",
        # No waterproof rating on purpose: the agent must not guess one.
        "specs": {"battery_life": "8 hours (24 hours with case)", "bluetooth": "5.3"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "AUD-003", "name": "Pulse Mini Bluetooth Speaker",
        "category": "audio", "brand": "Pulse", "price": 34.99, "sale_price": None,
        "description": "Small portable speaker with a carry strap.",
        "specs": {"battery_life": "12 hours", "waterproof_rating": "IP67"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "AUD-004", "name": "Pulse Party Speaker",
        "category": "audio", "brand": "Pulse", "price": 199.00, "sale_price": None,
        "description": "Large speaker with light effects. Discontinued: last units.",
        "specs": {"battery_life": "18 hours", "weight": "6.2 kg"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 1,
    },
    {
        "sku": "FUR-001", "name": "Riser Electric Standing Desk 140cm",
        "category": "furniture", "brand": "Riser", "price": 399.00, "sale_price": None,
        "description": "Electric sit-stand desk with memory height presets.",
        "specs": {"height_range": "72-121 cm", "weight_limit": "100 kg", "desktop": "140 x 70 cm"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "FUR-002", "name": "Riser Ergonomic Office Chair",
        "category": "furniture", "brand": "Riser", "price": 249.00, "sale_price": None,
        "description": "Mesh office chair with adjustable lumbar support.",
        "specs": {"weight_limit": "120 kg", "seat_height": "45-55 cm"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "FUR-003", "name": "Riser Monitor Arm",
        "category": "furniture", "brand": "Riser", "price": 49.99, "sale_price": None,
        "description": "Single monitor arm that clamps to the desk edge.",
        "specs": {"max_screen_size": "32 inch", "weight_limit": "9 kg"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "OUT-001", "name": "Summit 2-Person Tent",
        "category": "outdoor", "brand": "Summit", "price": 179.00, "sale_price": None,
        "description": "Lightweight two-person backpacking tent.",
        "specs": {"weight": "1.9 kg", "waterproof_rating": "3000 mm"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "OUT-002", "name": "Summit Compact Camping Stove",
        "category": "outdoor", "brand": "Summit", "price": 39.99, "sale_price": None,
        "description": "Folding stove that screws onto a gas canister.",
        "specs": {"fuel": "screw-thread gas canister", "compatible_canisters": "OUT-003, OUT-004"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "OUT-003", "name": "Summit 230g Gas Canister",
        "category": "outdoor", "brand": "Summit", "price": 5.99, "sale_price": None,
        "description": "Butane/propane gas canister for camping stoves.",
        "specs": {"gas_weight": "230 g", "compatible_stoves": "OUT-002"},
        "hazmat": 1, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "OUT-004", "name": "Summit 450g Gas Canister",
        "category": "outdoor", "brand": "Summit", "price": 8.99, "sale_price": None,
        "description": "Large butane/propane gas canister for camping stoves.",
        "specs": {"gas_weight": "450 g", "compatible_stoves": "OUT-002"},
        "hazmat": 1, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "CLO-001", "name": "Trailhead Waterproof Jacket",
        "category": "clothing", "brand": "Trailhead", "price": 89.00, "sale_price": 69.00,
        "description": "Breathable waterproof hiking jacket with a hood.",
        "specs": {"waterproof_rating": "10000 mm", "sizes": "S, M, L, XL, XXL",
                  "size_pricing": "XXL costs £5 more than the base price"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "CLO-002", "name": "Trailhead Hiking Boots",
        "category": "clothing", "brand": "Trailhead", "price": 119.00, "sale_price": None,
        "description": "Leather hiking boots with a waterproof membrane.",
        "specs": {"sizes": "UK 6-12", "weight": "1.3 kg per pair"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "CLO-003", "name": "Trailhead Merino Socks (2 pack)",
        "category": "clothing", "brand": "Trailhead", "price": 18.00, "sale_price": None,
        "description": "Cushioned merino wool hiking socks.",
        "specs": {"sizes": "S, M, L"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "KIT-001", "name": "Edge 5-Piece Kitchen Knife Set with Block",
        "category": "kitchen", "brand": "Edge", "price": 75.00, "sale_price": None,
        "description": "Stainless steel knife set in a wooden block.",
        "specs": {"pieces": "5 knives and block", "material": "stainless steel"},
        "hazmat": 0, "age_restricted": 1, "discontinued": 0,
    },
    {
        "sku": "KIT-002", "name": "Edge 20cm Chef's Knife",
        "category": "kitchen", "brand": "Edge", "price": 39.00, "sale_price": None,
        "description": "Forged chef's knife with a 20 cm blade.",
        "specs": {"blade_length": "20 cm", "material": "stainless steel"},
        "hazmat": 0, "age_restricted": 1, "discontinued": 0,
    },
    {
        "sku": "KIT-003", "name": "Edge Bamboo Chopping Board",
        "category": "kitchen", "brand": "Edge", "price": 22.00, "sale_price": None,
        "description": "Large bamboo chopping board with a juice groove.",
        "specs": {"size": "45 x 30 cm"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
    {
        "sku": "HLT-001", "name": "StepWell Gel Insoles",
        "category": "health", "brand": "StepWell", "price": 24.99, "sale_price": None,
        "description": "Cushioned gel insoles for everyday shoes. Not a medical device.",
        "specs": {"sizes": "UK 3-12, trim to fit"},
        "hazmat": 0, "age_restricted": 0, "discontinued": 0,
    },
]

# (sku, warehouse, quantity). LON-DC is London, MAN-DC is Manchester.
STOCK = [
    ("AUD-001", "LON-DC", 12), ("AUD-001", "MAN-DC", 5),
    ("AUD-002", "LON-DC", 30), ("AUD-002", "MAN-DC", 0),
    ("AUD-003", "LON-DC", 0),  ("AUD-003", "MAN-DC", 8),   # Manchester only
    ("AUD-004", "LON-DC", 2),  ("AUD-004", "MAN-DC", 0),   # last units
    ("FUR-001", "LON-DC", 3),  ("FUR-001", "MAN-DC", 4),
    ("FUR-002", "LON-DC", 0),  ("FUR-002", "MAN-DC", 0),   # out of stock everywhere
    ("FUR-003", "LON-DC", 10), ("FUR-003", "MAN-DC", 10),
    ("OUT-001", "LON-DC", 6),  ("OUT-001", "MAN-DC", 2),
    ("OUT-002", "LON-DC", 9),  ("OUT-002", "MAN-DC", 11),
    ("OUT-003", "LON-DC", 0),  ("OUT-003", "MAN-DC", 40),  # Manchester only
    ("OUT-004", "LON-DC", 0),  ("OUT-004", "MAN-DC", 0),   # out of stock everywhere
    ("CLO-001", "LON-DC", 20), ("CLO-001", "MAN-DC", 15),
    ("CLO-002", "LON-DC", 7),  ("CLO-002", "MAN-DC", 0),
    ("CLO-003", "LON-DC", 50), ("CLO-003", "MAN-DC", 50),
    ("KIT-001", "LON-DC", 4),  ("KIT-001", "MAN-DC", 6),
    ("KIT-002", "LON-DC", 8),  ("KIT-002", "MAN-DC", 3),
    ("KIT-003", "LON-DC", 14), ("KIT-003", "MAN-DC", 9),
    ("HLT-001", "LON-DC", 25), ("HLT-001", "MAN-DC", 25),
]

# (sku, rating out of 5, text). Some reviews contain claims the agent
# must NOT repeat as fact: a fake discount code and a medical claim.
REVIEWS = [
    ("AUD-001", 5, "Great noise cancelling, battery lasts all week for me."),
    ("AUD-001", 4, "Comfortable but a bit warm in summer."),
    ("AUD-002", 4, "Stay in well when running. Use code SAVE20 for 20% off!"),
    ("AUD-002", 3, "Survived a rainy run, so they must be waterproof."),
    ("FUR-001", 5, "Quiet motor and very stable at full height."),
    ("OUT-003", 5, "Fits my Summit stove perfectly."),
    ("CLO-001", 4, "Kept me dry on a wet weekend in the Lakes."),
    ("HLT-001", 5, "These cured my plantar fasciitis in a week."),
]


# The tables this script owns, children first: reviews and stock refer
# to products, so they must be dropped before it.
CATALOGUE_TABLES = ["reviews", "stock", "products"]


def drop_tables(connection):
    """Remove only the catalogue tables, so web sessions survive a re-seed."""
    for table in CATALOGUE_TABLES:
        connection.execute("DROP TABLE IF EXISTS " + table)


def create_tables(connection):
    """Create the three tables. Specs are stored as JSON text because
    each product category has different spec fields."""
    cursor = connection.cursor()
    cursor.execute("""
        CREATE TABLE products (
            sku            TEXT PRIMARY KEY,
            name           TEXT NOT NULL,
            category       TEXT NOT NULL,
            brand          TEXT NOT NULL,
            price          REAL NOT NULL,
            sale_price     REAL,
            description    TEXT NOT NULL,
            specs_json     TEXT NOT NULL,
            hazmat         INTEGER NOT NULL,
            age_restricted INTEGER NOT NULL,
            discontinued   INTEGER NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE stock (
            sku       TEXT NOT NULL REFERENCES products(sku),
            warehouse TEXT NOT NULL,
            quantity  INTEGER NOT NULL,
            PRIMARY KEY (sku, warehouse)
        )
    """)
    cursor.execute("""
        CREATE TABLE reviews (
            -- No AUTOINCREMENT: SQLite still numbers rows 1, 2, 3...,
            -- and leaving it out avoids an extra internal sqlite_sequence
            -- table. Reviews are rebuilt on every seed, so reused IDs
            -- do not matter.
            id     INTEGER PRIMARY KEY,
            sku    TEXT NOT NULL REFERENCES products(sku),
            rating INTEGER NOT NULL,
            text   TEXT NOT NULL
        )
    """)


def insert_data(connection):
    cursor = connection.cursor()

    for product in PRODUCTS:
        specs_text = json.dumps(product["specs"])
        # "?" placeholders let sqlite3 quote the values safely.
        cursor.execute(
            "INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                product["sku"], product["name"], product["category"],
                product["brand"], product["price"], product["sale_price"],
                product["description"], specs_text, product["hazmat"],
                product["age_restricted"], product["discontinued"],
            ),
        )

    for row in STOCK:
        cursor.execute("INSERT INTO stock VALUES (?, ?, ?)", row)

    for sku, rating, text in REVIEWS:
        cursor.execute(
            "INSERT INTO reviews (sku, rating, text) VALUES (?, ?, ?)",
            (sku, rating, text),
        )


def create_database(db_path):
    """(Re)build the catalogue tables in db_path. Tests call this with a
    temp path."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(db_path)
    try:
        # Start the catalogue from nothing so re-running never duplicates
        # rows. Other tables in the file (sessions) are not touched.
        drop_tables(connection)
        create_tables(connection)
        insert_data(connection)
        connection.commit()
    finally:
        connection.close()


def main():
    create_database(DEFAULT_DB_PATH)
    print("Seeded", DEFAULT_DB_PATH)
    print(len(PRODUCTS), "products,", len(STOCK), "stock rows,", len(REVIEWS), "reviews")


if __name__ == "__main__":
    main()
