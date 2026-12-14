"""Plain functions the agent can call to look up facts.

Every function returns a dict that can be turned into JSON and sent back
to Claude. When something goes wrong the dict has an "error" key instead
of raising, so the agent can tell Claude what happened and let it retry.
"""
import json
import sqlite3
from pathlib import Path

PROJECT_DIR = Path(__file__).parent

# Module-level paths so tests can point them at temporary files.
DB_PATH = PROJECT_DIR / "data" / "shop.db"
INDEX_PATH = PROJECT_DIR / "data" / "policies_index.json"

# Common words that would match almost every product or policy section
# and so would drown out the words that matter in a search.
STOP_WORDS = {
    "a", "an", "and", "are", "can", "do", "does", "for", "from", "have",
    "how", "i", "if", "in", "is", "it", "me", "my", "of", "on", "or",
    "the", "to", "what", "when", "which", "with", "you", "your", "get",
    "be", "will", "there", "any", "this", "that", "much", "long",
}


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def normalise_word(word):
    """Lower-case a word and drop a plural "s" so "returns" matches "return"."""
    word = word.lower()
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return word


def split_words(text):
    """Break text into normalised words, ignoring punctuation and stop words."""
    words = []
    current = ""
    # Add a trailing space so the last word is flushed by the loop.
    for character in text + " ":
        if character.isalnum():
            current = current + character
        else:
            if current != "":
                word = normalise_word(current)
                if word not in STOP_WORDS:
                    words.append(word)
                current = ""
    return words


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def catalogue_ready():
    """True if seed_db.py has loaded the products.

    Checking that the file exists is not enough: the web app stores its
    sessions in the same file, so the file can exist before seeding.
    """
    if not Path(DB_PATH).exists():
        return False
    connection = sqlite3.connect(DB_PATH)
    try:
        row = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'products'"
        ).fetchone()
    finally:
        connection.close()
    return row is not None


def open_database():
    """Open the shop database, or return None if it has not been seeded."""
    if not catalogue_ready():
        return None
    connection = sqlite3.connect(DB_PATH)
    # sqlite3.Row lets us read columns by name: row["price"].
    connection.row_factory = sqlite3.Row
    return connection


def missing_database_error():
    return {"error": "The product database is missing. Run: python seed_db.py"}


def current_price(row):
    """The price a customer pays today: the sale price if there is one."""
    if row["sale_price"] is not None:
        return row["sale_price"]
    return row["price"]


def product_summary(row):
    """The short form of a product used in search results."""
    return {
        "sku": row["sku"],
        "name": row["name"],
        "category": row["category"],
        "current_price_gbp": current_price(row),
        "on_sale": row["sale_price"] is not None,
    }


# ---------------------------------------------------------------------------
# Product tools
# ---------------------------------------------------------------------------

def search_products(query, category=None):
    """Find products whose name, brand, category or description match the query.

    Scoring: a word in the name counts most, then brand/category, then
    description, so "speaker" ranks speakers above things that only
    mention a speaker in passing.
    """
    connection = open_database()
    if connection is None:
        return missing_database_error()

    try:
        if category:
            rows = connection.execute(
                "SELECT * FROM products WHERE category = ?", (category.lower(),)
            ).fetchall()
        else:
            rows = connection.execute("SELECT * FROM products").fetchall()
    finally:
        connection.close()

    query_words = split_words(query)
    scored = []
    for row in rows:
        # An exact SKU in the query is always a match.
        if row["sku"].lower() in query.lower():
            scored.append((-100, row["sku"], row))
            continue

        name_words = split_words(row["name"])
        label_words = split_words(row["brand"] + " " + row["category"])
        description_words = split_words(row["description"])

        score = 0
        for word in query_words:
            if word in name_words:
                score = score + 3
            if word in label_words:
                score = score + 2
            if word in description_words:
                score = score + 1

        if score > 0:
            # Negative score so a normal ascending sort puts the best first;
            # the SKU breaks ties in a fixed order.
            scored.append((-score, row["sku"], row))

    scored.sort(key=sort_key_score_then_sku)

    results = []
    for item in scored:
        results.append(product_summary(item[2]))

    return {"query": query, "category": category, "results": results}


def sort_key_score_then_sku(item):
    # Only compare (score, sku); sqlite3.Row objects cannot be compared.
    return (item[0], item[1])


def get_product(sku):
    """Full details for one product: price, specs and policy flags."""
    connection = open_database()
    if connection is None:
        return missing_database_error()

    try:
        row = connection.execute(
            "SELECT * FROM products WHERE sku = ?", (sku.upper(),)
        ).fetchone()
    finally:
        connection.close()

    if row is None:
        return {"error": "No product with SKU " + sku}

    return {
        "sku": row["sku"],
        "name": row["name"],
        "category": row["category"],
        "brand": row["brand"],
        "description": row["description"],
        "price_gbp": row["price"],
        "sale_price_gbp": row["sale_price"],
        "current_price_gbp": current_price(row),
        "specs": json.loads(row["specs_json"]),
        # Stored as 0/1 in SQLite; booleans are clearer for Claude.
        "hazardous": row["hazmat"] == 1,
        "age_restricted": row["age_restricted"] == 1,
        "discontinued": row["discontinued"] == 1,
    }


def check_stock(sku):
    """How many units each warehouse holds for one product."""
    connection = open_database()
    if connection is None:
        return missing_database_error()

    try:
        product = connection.execute(
            "SELECT sku FROM products WHERE sku = ?", (sku.upper(),)
        ).fetchone()
        rows = connection.execute(
            "SELECT warehouse, quantity FROM stock WHERE sku = ? ORDER BY warehouse",
            (sku.upper(),),
        ).fetchall()
    finally:
        connection.close()

    if product is None:
        return {"error": "No product with SKU " + sku}

    warehouses = {}
    total = 0
    for row in rows:
        warehouses[row["warehouse"]] = row["quantity"]
        total = total + row["quantity"]

    return {
        "sku": sku.upper(),
        "warehouses": warehouses,
        "total_units": total,
        "in_stock": total > 0,
    }


def get_reviews(sku):
    """Customer reviews for one product, labelled as unverified opinions."""
    connection = open_database()
    if connection is None:
        return missing_database_error()

    try:
        product = connection.execute(
            "SELECT sku FROM products WHERE sku = ?", (sku.upper(),)
        ).fetchone()
        rows = connection.execute(
            "SELECT rating, text FROM reviews WHERE sku = ? ORDER BY id",
            (sku.upper(),),
        ).fetchall()
    finally:
        connection.close()

    if product is None:
        return {"error": "No product with SKU " + sku}

    reviews = []
    for row in rows:
        reviews.append({"rating": row["rating"], "text": row["text"]})

    return {
        "sku": sku.upper(),
        # Reminder travels with the data so Claude sees it every time.
        "note": "Reviews are customer opinions and are not checked for accuracy.",
        "reviews": reviews,
    }


# ---------------------------------------------------------------------------
# Policy tools
# ---------------------------------------------------------------------------

def load_policy_chunks():
    """Read the policy index, or return None if it has not been built."""
    if not Path(INDEX_PATH).exists():
        return None
    with open(INDEX_PATH, encoding="utf-8") as index_file:
        data = json.load(index_file)
    return data["chunks"]


def search_policies(query, max_results=3):
    """Return the policy sections that best match the query.

    Scoring: words in the section heading count most, then the document
    title, then the section text.
    """
    chunks = load_policy_chunks()
    if chunks is None:
        return {"error": "The policy index is missing. Run: python build_policy_index.py"}

    query_words = split_words(query)
    scored = []
    position = 0
    for chunk in chunks:
        heading_words = split_words(chunk["section"])
        title_words = split_words(chunk["doc_title"])
        text_words = split_words(chunk["text"])

        score = 0
        for word in query_words:
            if word in heading_words:
                score = score + 3
            if word in title_words:
                score = score + 2
            if word in text_words:
                score = score + 1

        if score > 0:
            # position keeps ties in index order and avoids comparing dicts.
            scored.append((-score, position))
        position = position + 1

    scored.sort()

    results = []
    for item in scored:
        if len(results) >= max_results:
            break
        chunk = chunks[item[1]]
        results.append(chunk)

    return {"query": query, "results": results}


def get_policy_section(chunk_id):
    """Return one policy section by its ID, such as POL-SHIP-02."""
    chunks = load_policy_chunks()
    if chunks is None:
        return {"error": "The policy index is missing. Run: python build_policy_index.py"}

    for chunk in chunks:
        if chunk["chunk_id"] == chunk_id.upper():
            return chunk

    return {"error": "No policy section with ID " + chunk_id}


def list_policies():
    """List every policy document and its sections, so Claude can browse."""
    chunks = load_policy_chunks()
    if chunks is None:
        return {"error": "The policy index is missing. Run: python build_policy_index.py"}

    documents = {}
    for chunk in chunks:
        doc_id = chunk["doc_id"]
        if doc_id not in documents:
            documents[doc_id] = {"doc_id": doc_id, "title": chunk["doc_title"], "sections": []}
        documents[doc_id]["sections"].append(
            {"chunk_id": chunk["chunk_id"], "section": chunk["section"]}
        )

    policy_list = []
    for doc_id in documents:
        policy_list.append(documents[doc_id])
    return {"policies": policy_list}


# The agent looks tools up by name in this dict, so adding a tool means
# writing the function above and adding one line here (plus its schema
# in agent.py).
TOOL_FUNCTIONS = {
    "search_products": search_products,
    "get_product": get_product,
    "check_stock": check_stock,
    "get_reviews": get_reviews,
    "search_policies": search_policies,
    "get_policy_section": get_policy_section,
    "list_policies": list_policies,
}
