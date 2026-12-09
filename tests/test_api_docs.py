"""Validate the published OpenAPI contracts against isolated router responses."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

import api
import database


class ApiDocumentationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="api-docs-tests-")
        self.addCleanup(directory.cleanup)
        setting = patch.object(database, "DATABASE_PATH", str(Path(directory.name) / "jobs.db"))
        setting.start()
        self.addCleanup(setting.stop)
        database.init_db()
        # Do not import app or start its production collection lifespan.
        self.app = FastAPI()
        self.app.include_router(api.router)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.openapi = self.app.openapi()

    def schema(self, path, status=200):
        return self.openapi["paths"][path]["get"]["responses"][str(status)]["content"]["application/json"]["schema"]

    def assert_contract(self, path, response, status=200):
        self.assertEqual(response.status_code, status)
        Draft202012Validator(self.schema(path, status)).validate(response.json())
        return response.json()

    def insert(self, identity="job", categories=None, **fields):
        job = {
            "unique_id": identity, "title": "مطوّر Python", "company": "Example",
            "location": "Riyadh", "url": "https://example.test/jobs/" + identity,
            "tags": ["Python", "عربي"], "description": "Full <b>description</b>",
            **fields,
        }
        return database.insert_job(job, ["android", "ios"] if categories is None else categories)

    def test_openapi_has_complete_contracts_and_valid_examples(self):
        for path in ("/api/categories", "/api/jobs", "/api/jobs/{job_id}", "/api/stats"):
            with self.subTest(path=path):
                self.assertIn("type", self.schema(path))
                for status in (200, 400, 404):
                    documented = self.openapi["paths"][path]["get"]["responses"].get(str(status))
                    if documented is None:
                        continue
                    content = documented["content"]["application/json"]
                    Draft202012Validator.check_schema(content["schema"])
                    self.assertTrue(content["examples"])
                    for example in content["examples"].values():
                        Draft202012Validator(content["schema"]).validate(example["value"])
        job_properties = self.schema("/api/jobs")["properties"]["jobs"]["items"]["properties"]
        self.assertNotIn("description", job_properties)
        self.assertIn("description", self.schema("/api/jobs/{job_id}")["properties"])
        for internal in ("unique_id", "url_id", "updated_at"):
            self.assertNotIn(internal, job_properties)

    def test_list_detail_and_category_contracts_match_real_responses(self):
        identity = self.insert()
        self.insert("other", categories=["qa"])
        result = self.assert_contract("/api/jobs", self.client.get("/api/jobs?categories=android,ios&page=1&limit=1"))
        self.assertEqual(result["total"], 1)
        self.assertFalse(result["has_next"])
        self.assertEqual(result["jobs"][0]["id"], identity)
        self.assertEqual(result["jobs"][0]["categories"], ["android", "ios"])
        properties = self.schema("/api/jobs")["properties"]["jobs"]["items"]["properties"]
        self.assertEqual(set(result["jobs"][0]), set(properties))
        detail = self.assert_contract("/api/jobs/{job_id}", self.client.get(f"/api/jobs/{identity}"))
        self.assertEqual(detail["description"], "Full <b>description</b>")
        self.assertEqual(set(detail), set(self.schema("/api/jobs/{job_id}")["properties"]))
        categories = self.assert_contract("/api/categories", self.client.get("/api/categories"))
        self.assertEqual(len(categories), 9)

    def test_empty_pages_and_overlapping_statistics_match_contracts(self):
        empty = self.assert_contract("/api/jobs", self.client.get("/api/jobs"))
        self.assertEqual(empty, {"jobs": [], "page": 1, "limit": 20, "total": 0, "has_next": False})
        stats = self.assert_contract("/api/stats", self.client.get("/api/stats"))
        self.assertEqual(stats, {"total": 0, "categories": {}})
        self.insert()
        stats = self.assert_contract("/api/stats", self.client.get("/api/stats"))
        self.assertEqual(stats, {"total": 1, "categories": {"android": 1, "ios": 1}})
        beyond = self.assert_contract("/api/jobs", self.client.get("/api/jobs?page=2&limit=1"))
        self.assertEqual(beyond["jobs"], [])
        self.assertEqual(beyond["total"], 1)
        self.assertFalse(beyond["has_next"])

    def test_nullable_fields_and_legacy_tags_are_described_without_coercion(self):
        for index, tags in enumerate((None, {"language": ["Python"]}, "Python", 3, True)):
            with self.subTest(tags=tags):
                identity = self.insert(str(index), tags=json.dumps(tags), company=None, location=None, source=None, emoji=None)
                with database.get_db() as conn:
                    conn.execute("UPDATE jobs SET salary=NULL, job_type=NULL, original_source=NULL, description=NULL WHERE id=?", (identity,))
                detail = self.assert_contract("/api/jobs/{job_id}", self.client.get(f"/api/jobs/{identity}"))
                self.assertEqual(detail["tags"], tags)
                for field in ("company", "location", "source", "emoji", "salary", "job_type", "original_source", "description"):
                    self.assertIsNone(detail[field])

    def test_existing_error_responses_and_validation_limits_are_preserved(self):
        invalid = self.assert_contract("/api/jobs", self.client.get("/api/jobs?categories=unknown"), 400)
        self.assertIn("Invalid categories", invalid["detail"])
        missing = self.assert_contract("/api/jobs/{job_id}", self.client.get("/api/jobs/999"), 404)
        self.assertEqual(missing, {"detail": "Job not found"})
        for query in ("page=0", "limit=0", "limit=51", "page=invalid"):
            self.assertEqual(self.client.get("/api/jobs?" + query).status_code, 422)
        self.assertIn("422", self.openapi["paths"]["/api/jobs"]["get"]["responses"])

    def test_documentation_never_filters_or_validates_runtime_responses(self):
        # A response_model would reject/coerce these values or remove extra keys.
        result = {"jobs": [{"id": "legacy-id", "diagnostic": "retained"}], "page": 1, "limit": 20, "total": "legacy-total", "has_next": False}
        with patch.object(api, "get_jobs", return_value=result):
            response = self.client.get("/api/jobs")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), result)


if __name__ == "__main__":
    unittest.main()
