"""Characterize insertion behavior using only temporary SQLite databases."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import database


class BrokenTag:
    def __str__(self):
        raise ValueError("tag cannot be converted to text")


class JobInsertionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="job-insertion-tests-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "jobs.db"
        setting = patch.object(database, "DATABASE_PATH", str(self.path))
        setting.start()
        self.addCleanup(setting.stop)
        database.init_db()

    def job(self, identity, **values):
        return {
            "unique_id": identity,
            "title": "Backend Developer",
            "url": "https://example.test/jobs/" + identity,
            **values,
        }

    def rows(self, sql, parameters=()):
        with database.get_db() as conn:
            return [dict(row) for row in conn.execute(sql, parameters)]

    def stored(self, identity):
        return self.rows("SELECT * FROM jobs WHERE unique_id = ?", (identity,))[0]

    def test_single_and_bulk_preserve_tag_serialization_and_field_defaults(self):
        cases = [
            ({}, "[]"),
            ({"tags": ["Python", "عربي", 3, None]}, '["Python", "عربي", "3", "None"]'),
            ({"tags": '["already serialized"]'}, '["already serialized"]'),
            ({"tags": "not JSON"}, "not JSON"),
            ({"tags": ("tuple",)}, "[]"),
            ({"tags": None}, "[]"),
            ({"tags": ["valid", BrokenTag()]}, "[]"),
        ]
        for index, (values, expected_tags) in enumerate(cases):
            with self.subTest(index=index):
                single = self.job(f"single-{index}", **values)
                bulk = self.job(f"bulk-{index}", **values)
                self.assertIsInstance(database.insert_job(single, ["backend"]), int)
                self.assertEqual(database.bulk_insert_jobs([(bulk, ["backend"])]), 1)
                single_row, bulk_row = self.stored(single["unique_id"]), self.stored(bulk["unique_id"])
                for row in (single_row, bulk_row):
                    self.assertEqual(row["tags"], expected_tags)
                    self.assertEqual(row["is_remote"], 0)
                    self.assertEqual(row["emoji"], "💻")
                    self.assertTrue(row["created_at"])
                    self.assertTrue(row["updated_at"])
                    for field in ("url_id", "company", "location", "source", "salary", "job_type", "original_source", "description"):
                        self.assertEqual(row[field], "")
                ignored = {"id", "unique_id", "url", "created_at", "updated_at"}
                self.assertEqual(
                    {key: value for key, value in single_row.items() if key not in ignored},
                    {key: value for key, value in bulk_row.items() if key not in ignored},
                )

    def test_supplied_fields_and_existing_null_coercion_are_preserved(self):
        values = {
            "url_id": "shared-url-id", "company": "شركة", "location": "Riyadh",
            "source": "fixture", "salary": "SAR 100", "job_type": "Full time",
            "tags": ["Python"], "is_remote": True, "original_source": "origin",
            "description": "Complete description", "emoji": "🧑‍💻",
        }
        for identity, bulk in (("single-fields", False), ("bulk-fields", True)):
            with self.subTest(bulk=bulk):
                job = self.job(identity, **values)
                if bulk:
                    self.assertEqual(database.bulk_insert_jobs([(job, [])]), 1)
                else:
                    self.assertIsInstance(database.insert_job(job, []), int)
                row = self.stored(identity)
                self.assertEqual(json.loads(row.pop("tags")), values["tags"])
                for field, value in values.items():
                    if field != "tags":
                        self.assertEqual(row[field], value)
        nulls = {key: None for key in ("salary", "job_type", "original_source", "description", "emoji", "company")}
        database.insert_job(self.job("nulls", **nulls), [])
        row = self.stored("nulls")
        for field in ("salary", "job_type", "original_source", "description"):
            self.assertEqual(row[field], "")
        self.assertIsNone(row["emoji"])
        self.assertIsNone(row["company"])

    def test_duplicate_jobs_do_not_update_fields_or_add_categories(self):
        job = self.job("same", url_id="shared")
        identity = database.insert_job(job, ["backend", None, "backend"])
        before = self.stored("same")
        duplicate = {**job, "title": "Changed title", "tags": ["changed"]}
        self.assertIsNone(database.insert_job(duplicate, ["frontend"]))
        self.assertEqual(database.bulk_insert_jobs([
            (duplicate, ["ios"]),
            (self.job("new", url_id="shared"), ["qa", None, "qa"]),
            (self.job("new", title="Duplicate in same batch"), ["android"]),
        ]), 1)
        self.assertEqual(self.stored("same"), before)
        self.assertEqual(self.rows("SELECT category FROM job_categories WHERE job_id = ?", (identity,)), [{"category": "backend"}])
        self.assertEqual(self.rows("SELECT category FROM job_categories WHERE job_id = ?", (self.stored("new")["id"],)), [{"category": "qa"}])
        self.assertEqual(len(self.rows("SELECT id FROM jobs")), 2)

    def test_bulk_uses_one_connection_and_one_transaction(self):
        statements = []
        connect = sqlite3.connect

        def traced_connection(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn

        with patch.object(database.sqlite3, "connect", side_effect=traced_connection) as opened:
            self.assertEqual(database.bulk_insert_jobs([
                (self.job("one"), ["backend", "frontend"]),
                (self.job("two"), ["qa"]),
            ]), 2)
        self.assertEqual(opened.call_count, 1)
        boundaries = [sql.strip() for sql in statements if sql.startswith(("BEGIN", "COMMIT", "ROLLBACK"))]
        self.assertEqual(boundaries, ["BEGIN", "COMMIT"])
        self.assertEqual(len(self.rows("SELECT id FROM jobs")), 2)
        self.assertEqual(len(self.rows("SELECT job_id FROM job_categories")), 3)

    def test_single_rolls_back_job_and_categories_on_non_integrity_error(self):
        with self.assertRaises(sqlite3.ProgrammingError):
            database.insert_job(self.job("invalid-category"), ["backend", ["not-bindable"]])
        self.assertEqual(self.rows("SELECT id FROM jobs"), [])
        self.assertEqual(self.rows("SELECT job_id FROM job_categories"), [])

    def test_single_integrity_errors_return_none_but_required_key_errors_propagate(self):
        self.assertIsNone(database.insert_job(self.job("null-title", title=None), []))
        missing_title = self.job("missing-title")
        del missing_title["title"]
        with self.assertRaises(KeyError):
            database.insert_job(missing_title, [])
        self.assertEqual(self.rows("SELECT id FROM jobs"), [])

    def test_bulk_continues_after_invalid_rows_and_counts_only_completed_inserts(self):
        missing_title = self.job("missing-title")
        del missing_title["title"]
        self.assertEqual(database.bulk_insert_jobs([
            (self.job("first"), ["backend"]),
            (missing_title, []),
            (self.job("null-title", title=None), []),
            (self.job("last"), ["qa"]),
        ]), 2)
        self.assertEqual(self.rows("SELECT unique_id FROM jobs ORDER BY id"), [{"unique_id": "first"}, {"unique_id": "last"}])

    def test_bulk_rolls_back_failed_item_and_its_categories_but_keeps_siblings(self):
        self.assertEqual(database.bulk_insert_jobs([
            (self.job("before"), ["frontend"]),
            (self.job("partial"), ["backend", ["not-bindable"]]),
            (self.job("after"), ["qa"]),
        ]), 2)
        self.assertEqual(self.rows("SELECT unique_id FROM jobs ORDER BY id"), [{"unique_id": "before"}, {"unique_id": "after"}])
        self.assertEqual(self.rows("SELECT category FROM job_categories ORDER BY job_id"), [{"category": "frontend"}, {"category": "qa"}])

    def test_bulk_can_retry_failed_identity_later_in_the_same_batch(self):
        self.assertEqual(database.bulk_insert_jobs([
            (self.job("retry", title="Incomplete"), ["backend", ["not-bindable"]]),
            (self.job("retry", title="Complete"), ["qa"]),
        ]), 1)
        self.assertEqual(self.stored("retry")["title"], "Complete")
        self.assertEqual(self.rows("SELECT category FROM job_categories"), [{"category": "qa"}])

    def test_bulk_category_constraint_failure_rolls_back_only_that_item(self):
        with database.get_db() as conn:
            conn.execute("""
                CREATE TRIGGER reject_category BEFORE INSERT ON job_categories
                WHEN NEW.category = 'rejected'
                BEGIN SELECT RAISE(ABORT, 'category rejected'); END
            """)
        self.assertEqual(database.bulk_insert_jobs([
            (self.job("before"), ["frontend"]),
            (self.job("partial"), ["backend", "rejected"]),
            (self.job("after"), ["qa"]),
        ]), 2)
        self.assertEqual(self.rows("SELECT unique_id FROM jobs ORDER BY id"), [{"unique_id": "before"}, {"unique_id": "after"}])
        self.assertEqual(self.rows("SELECT category FROM job_categories ORDER BY job_id"), [{"category": "frontend"}, {"category": "qa"}])

    def test_bulk_does_not_commit_released_items_before_batch_completion(self):
        class InterruptedBatch(list):
            def __iter__(self):
                yield self[0]
                raise RuntimeError("batch interrupted")

        batch = InterruptedBatch([(self.job("first"), ["backend"])])
        with self.assertRaisesRegex(RuntimeError, "batch interrupted"):
            database.bulk_insert_jobs(batch)
        self.assertEqual(self.rows("SELECT id FROM jobs"), [])
        self.assertEqual(self.rows("SELECT job_id FROM job_categories"), [])

    def test_bulk_propagates_transaction_abort_instead_of_reporting_rolled_back_jobs(self):
        with database.get_db() as conn:
            conn.execute("""
                CREATE TRIGGER abort_batch BEFORE INSERT ON job_categories
                WHEN NEW.category = 'abort-batch'
                BEGIN SELECT RAISE(ROLLBACK, 'batch aborted'); END
            """)
        with self.assertRaises(sqlite3.DatabaseError):
            database.bulk_insert_jobs([
                (self.job("before"), ["backend"]),
                (self.job("aborted"), ["abort-batch"]),
                (self.job("after"), ["qa"]),
            ])
        self.assertEqual(self.rows("SELECT id FROM jobs"), [])
        self.assertEqual(self.rows("SELECT job_id FROM job_categories"), [])

    def test_empty_batch_returns_zero_without_writes(self):
        self.assertEqual(database.bulk_insert_jobs([]), 0)
        self.assertEqual(self.rows("SELECT id FROM jobs"), [])
        self.assertEqual(self.rows("SELECT job_id FROM job_categories"), [])


if __name__ == "__main__":
    unittest.main()
