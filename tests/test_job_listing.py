"""Listing/detail contracts tested against an isolated SQLite database."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

import api
import database


class JobListingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        database_path = patch.object(database, "DATABASE_PATH", str(Path(temporary.name) / "jobs.db"))
        database_path.start()
        self.addCleanup(database_path.stop)
        database.init_db()
        self.description = "Detailed job description. " * 4000
        self.ids = []
        for number, categories in enumerate((['backend', 'frontend'], ['backend'], ['android'])):
            job_id = database.insert_job({
                "unique_id": f"job-{number}", "url_id": f"url-{number}",
                "title": f"Developer {number}", "company": "Example",
                "location": "Riyadh", "url": f"https://example.test/jobs/{number}",
                "source": "fixture", "salary": "100", "job_type": "Full Time",
                "tags": ["Python", "برمجة"], "is_remote": True,
                "original_source": "Careers", "description": self.description,
                "emoji": "💻",
            }, categories)
            self.ids.append(job_id)
            with database.get_db() as conn:
                conn.execute("UPDATE jobs SET created_at = ? WHERE id = ?",
                             (f"2026-12-09 1{number}:00:00", job_id))

    def _listing_without_detail_reads(self, categories="", page=1, limit=20):
        original_get_db = database.get_db

        @contextmanager
        def guarded_connection():
            with original_get_db() as conn:
                def authorize(action, table, column, _database, _trigger):
                    if action == sqlite3.SQLITE_READ and table == "jobs" and column in {
                        "description", "unique_id", "url_id", "updated_at",
                    }:
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                conn.set_authorizer(authorize)
                yield conn

        with patch.object(database, "get_db", guarded_connection):
            return api.list_jobs(categories=categories, page=page, limit=limit)

    def test_unfiltered_listing_preserves_fields_without_reading_detail_columns(self):
        result = self._listing_without_detail_reads(limit=2)
        self.assertEqual((result["page"], result["limit"], result["total"], result["has_next"]), (1, 2, 3, True))
        self.assertEqual([job["id"] for job in result["jobs"]], self.ids[::-1][:2])
        expected_fields = {
            "id", "title", "company", "location", "url", "source", "salary", "job_type",
            "tags", "is_remote", "original_source", "emoji", "created_at", "categories",
        }
        for job in result["jobs"]:
            self.assertEqual(set(job), expected_fields)
            self.assertEqual(job["tags"], ["Python", "برمجة"])
            self.assertIs(job["is_remote"], True)
            self.assertEqual(job["salary"], "100")

    def test_category_overlap_does_not_duplicate_jobs_or_counts(self):
        first = self._listing_without_detail_reads(categories="backend,frontend", limit=1)
        second = self._listing_without_detail_reads(categories="backend,frontend", page=2, limit=1)
        self.assertEqual(first["total"], 2)
        self.assertTrue(first["has_next"])
        self.assertEqual([job["id"] for job in first["jobs"]], [self.ids[1]])
        self.assertEqual([job["id"] for job in second["jobs"]], [self.ids[0]])
        self.assertEqual(set(second["jobs"][0]["categories"]), {"backend", "frontend"})
        self.assertFalse(second["has_next"])

    def test_empty_filter_and_out_of_range_page_keep_pagination_contract(self):
        empty = self._listing_without_detail_reads(categories="devops")
        self.assertEqual(empty["jobs"], [])
        self.assertEqual(empty["total"], 0)
        self.assertFalse(empty["has_next"])
        past_end = self._listing_without_detail_reads(page=3, limit=2)
        self.assertEqual(past_end["jobs"], [])
        self.assertEqual(past_end["total"], 3)
        self.assertFalse(past_end["has_next"])

    def test_detail_keeps_full_description_and_hides_internal_fields(self):
        detail = api.job_detail(self.ids[0])
        self.assertEqual(detail["description"], self.description)
        self.assertEqual(set(detail["categories"]), {"backend", "frontend"})
        self.assertFalse({"unique_id", "url_id", "updated_at"}.intersection(detail))

    def test_invalid_category_and_missing_detail_keep_error_statuses(self):
        with self.assertRaises(HTTPException) as invalid:
            api.list_jobs(categories="unknown", page=1, limit=20)
        self.assertEqual(invalid.exception.status_code, 400)
        with self.assertRaises(HTTPException) as missing:
            api.job_detail(-1)
        self.assertEqual(missing.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
