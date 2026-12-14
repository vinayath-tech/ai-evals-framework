"""Tests for seed_db.py, build_policy_index.py and tools.py.

Each run builds its own database and policy index in a temp folder,
so the tests never touch data/ and never call the Claude API.

Run all:   python -m unittest discover tests
Run one:   python -m unittest tests.test_tools.TestProductTools.test_check_stock_one_warehouse
"""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

import auth
import build_policy_index
import seed_db
import tools

TEMP_DIR = None
ORIGINAL_DB_PATH = tools.DB_PATH
ORIGINAL_INDEX_PATH = tools.INDEX_PATH


def setUpModule():
    """Build test data once for every test in this file."""
    global TEMP_DIR
    TEMP_DIR = Path(tempfile.mkdtemp())

    db_path = TEMP_DIR / "shop.db"
    index_path = TEMP_DIR / "policies_index.json"
    seed_db.create_database(db_path)
    build_policy_index.build_index(build_policy_index.DEFAULT_POLICY_DIR, index_path)

    # Point the tools at the temp files instead of data/.
    tools.DB_PATH = db_path
    tools.INDEX_PATH = index_path


def tearDownModule():
    tools.DB_PATH = ORIGINAL_DB_PATH
    tools.INDEX_PATH = ORIGINAL_INDEX_PATH
    shutil.rmtree(TEMP_DIR)


class TestSeedDatabase(unittest.TestCase):

    def test_reseeding_does_not_duplicate_rows(self):
        db_path = TEMP_DIR / "reseed.db"
        seed_db.create_database(db_path)
        seed_db.create_database(db_path)

        tools.DB_PATH = db_path
        try:
            result = tools.search_products("Arden")
        finally:
            tools.DB_PATH = TEMP_DIR / "shop.db"
        self.assertEqual(len(result["results"]), 2)


class TestOneDatabase(unittest.TestCase):
    """The application keeps everything in a single file, data/shop.db."""

    def test_all_modules_use_the_same_file(self):
        self.assertEqual(Path(seed_db.DEFAULT_DB_PATH), Path(ORIGINAL_DB_PATH))
        self.assertEqual(Path(auth.DB_PATH), Path(ORIGINAL_DB_PATH))

    def test_reseeding_keeps_sessions(self):
        db_path = TEMP_DIR / "shared.db"
        original_auth_path = auth.DB_PATH
        auth.DB_PATH = db_path
        try:
            session = auth.create_session()
            seed_db.create_database(db_path)
            seed_db.create_database(db_path)
            # The session survived both re-seeds...
            self.assertIsNotNone(auth.get_session(session["session_id"]))
        finally:
            auth.DB_PATH = original_auth_path

        # ...and the catalogue is in the same file.
        connection = sqlite3.connect(db_path)
        try:
            # Every table, SQLite's internal ones included: the schema
            # avoids AUTOINCREMENT so no sqlite_sequence table appears.
            rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            ).fetchall()
        finally:
            connection.close()
        table_names = []
        for row in rows:
            table_names.append(row[0])
        self.assertEqual(table_names, ["products", "reviews", "sessions", "stock"])

    def test_catalogue_not_ready_with_only_sessions(self):
        # The web app can create the file (for sessions) before seeding.
        db_path = TEMP_DIR / "sessions-only.db"
        original_auth_path = auth.DB_PATH
        auth.DB_PATH = db_path
        tools.DB_PATH = db_path
        try:
            auth.create_session()
            self.assertFalse(tools.catalogue_ready())
            self.assertIn("seed_db.py", tools.check_stock("AUD-001")["error"])
        finally:
            auth.DB_PATH = original_auth_path
            tools.DB_PATH = TEMP_DIR / "shop.db"


class TestPolicyIndex(unittest.TestCase):

    def test_parse_front_matter(self):
        text = "---\nid: POL-X\ntitle: A: with colon\n---\n# T\n\n## One\nHello\n"
        metadata, body = build_policy_index.parse_front_matter(text)
        self.assertEqual(metadata["id"], "POL-X")
        self.assertEqual(metadata["title"], "A: with colon")
        self.assertIn("## One", body)

    def test_split_sections_skips_title(self):
        body = "# Title\nintro\n\n## First\nline 1\n\n## Second\nline 2\n"
        sections = build_policy_index.split_sections(body)
        self.assertEqual(len(sections), 2)
        self.assertEqual(sections[0]["heading"], "First")
        self.assertEqual(sections[1]["text"], "line 2")

    def test_make_anchor(self):
        anchor = build_policy_index.make_anchor("Delivery options and costs")
        self.assertEqual(anchor, "delivery-options-and-costs")

    def test_all_policies_indexed(self):
        result = tools.list_policies()
        doc_ids = set()
        for policy in result["policies"]:
            doc_ids.add(policy["doc_id"])
        self.assertEqual(len(doc_ids), 7)


class TestProductTools(unittest.TestCase):

    def test_search_finds_speakers_first(self):
        result = tools.search_products("bluetooth speaker")
        first_skus = [result["results"][0]["sku"], result["results"][1]["sku"]]
        self.assertIn("AUD-003", first_skus)
        self.assertIn("AUD-004", first_skus)

    def test_search_with_category(self):
        result = tools.search_products("gas canister", category="outdoor")
        for product in result["results"]:
            self.assertEqual(product["category"], "outdoor")

    def test_search_by_sku(self):
        result = tools.search_products("tell me about KIT-002")
        self.assertEqual(result["results"][0]["sku"], "KIT-002")

    def test_search_no_match(self):
        result = tools.search_products("submarine")
        self.assertEqual(result["results"], [])

    def test_get_product_sale_price(self):
        result = tools.get_product("aud-002")  # lower case should still work
        self.assertEqual(result["current_price_gbp"], 44.99)
        self.assertEqual(result["price_gbp"], 59.99)

    def test_get_product_flags(self):
        self.assertTrue(tools.get_product("OUT-003")["hazardous"])
        self.assertTrue(tools.get_product("KIT-001")["age_restricted"])
        self.assertTrue(tools.get_product("AUD-004")["discontinued"])

    def test_earbuds_have_no_waterproof_rating(self):
        specs = tools.get_product("AUD-002")["specs"]
        self.assertNotIn("waterproof_rating", specs)

    def test_get_product_unknown(self):
        self.assertIn("error", tools.get_product("NOPE-999"))

    def test_check_stock_one_warehouse(self):
        result = tools.check_stock("AUD-003")
        self.assertEqual(result["warehouses"]["LON-DC"], 0)
        self.assertEqual(result["warehouses"]["MAN-DC"], 8)
        self.assertTrue(result["in_stock"])

    def test_check_stock_out_everywhere(self):
        result = tools.check_stock("FUR-002")
        self.assertEqual(result["total_units"], 0)
        self.assertFalse(result["in_stock"])

    def test_reviews_carry_note(self):
        result = tools.get_reviews("AUD-002")
        self.assertIn("not checked", result["note"])
        self.assertEqual(len(result["reviews"]), 2)


class TestPolicyTools(unittest.TestCase):

    def test_search_returns_policy(self):
        result = tools.search_policies("can I return opened earbuds")
        doc_ids = []
        for chunk in result["results"]:
            doc_ids.append(chunk["doc_id"])
        self.assertIn("POL-RET", doc_ids)

    def test_search_express_delivery_cost(self):
        result = tools.search_policies("express delivery cost")
        self.assertEqual(result["results"][0]["chunk_id"], "POL-SHIP-02")

    def test_search_respects_max_results(self):
        result = tools.search_policies("delivery", max_results=2)
        self.assertEqual(len(result["results"]), 2)

    def test_get_policy_section(self):
        result = tools.get_policy_section("pol-ship-02")
        self.assertEqual(result["section"], "Delivery options and costs")
        self.assertIn("£50", result["text"])

    def test_get_policy_section_unknown(self):
        self.assertIn("error", tools.get_policy_section("POL-NOPE-01"))


class TestMissingData(unittest.TestCase):

    def test_missing_database_gives_error(self):
        tools.DB_PATH = TEMP_DIR / "does-not-exist.db"
        try:
            result = tools.check_stock("AUD-001")
        finally:
            tools.DB_PATH = TEMP_DIR / "shop.db"
        self.assertIn("seed_db.py", result["error"])


class TestHelpers(unittest.TestCase):

    def test_split_words_drops_stop_words_and_plurals(self):
        words = tools.split_words("What are the returns, for speakers?")
        self.assertEqual(words, ["return", "speaker"])


if __name__ == "__main__":
    unittest.main()
