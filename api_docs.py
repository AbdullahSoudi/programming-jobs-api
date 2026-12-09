"""OpenAPI-only response contracts; these schemas never validate API responses."""

from config import APP_CATEGORIES, MAX_PAGE_SIZE


def nullable_text(description):
    return {"type": ["string", "null"], "description": description}


JOB_PROPERTIES = {
    "id": {"type": "integer", "minimum": 1},
    "title": {"type": "string"},
    "company": nullable_text("Company name; an empty string or null when unavailable."),
    "location": nullable_text("Location supplied by the source."),
    "url": {"type": "string", "description": "Application URL supplied by the source."},
    "source": nullable_text("Collector/source key."),
    "salary": nullable_text("Source salary text; no numeric currency normalization is applied."),
    "job_type": nullable_text("Source employment-type text."),
    "tags": {
        "description": "Normally an array of tag strings. Legacy serialized JSON is returned as stored; invalid JSON becomes an empty array.",
        "anyOf": [
            {"type": "array", "items": {}},
            {"type": "object", "additionalProperties": {}},
            {"type": "string"}, {"type": "number"}, {"type": "boolean"}, {"type": "null"},
        ],
    },
    "is_remote": {"type": "boolean"},
    "original_source": nullable_text("Original source label, when available."),
    "emoji": nullable_text("Display emoji."),
    "created_at": {
        "type": "string",
        "description": "Stored creation timestamp. New rows use SQLite UTC text: YYYY-MM-DD HH:MM:SS.",
        "examples": ["2026-12-09 09:30:00"],
    },
    "categories": {"type": "array", "items": {"type": "string"}, "description": "All categories assigned to this job, including categories outside the requested filter."},
}

JOB_SUMMARY_SCHEMA = {
    "type": "object", "title": "JobSummary",
    "required": list(JOB_PROPERTIES),
    "properties": JOB_PROPERTIES,
    "additionalProperties": False,
}

JOB_DETAIL_SCHEMA = {
    **JOB_SUMMARY_SCHEMA,
    "title": "JobDetail",
    "required": [*JOB_PROPERTIES, "description"],
    "properties": {
        **JOB_PROPERTIES,
        "description": nullable_text("Complete upstream description, which may contain HTML."),
    },
}

JOBS_PAGE_SCHEMA = {
    "type": "object", "title": "JobsPage",
    "required": ["jobs", "page", "limit", "total", "has_next"],
    "properties": {
        "jobs": {"type": "array", "items": JOB_SUMMARY_SCHEMA},
        "page": {"type": "integer", "minimum": 1},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE_SIZE},
        "total": {"type": "integer", "minimum": 0, "description": "Distinct jobs matching any selected category, before pagination."},
        "has_next": {"type": "boolean", "description": "Request page + 1 while this is true."},
    },
    "additionalProperties": False,
}

CATEGORIES_SCHEMA = {
    "type": "array", "title": "Categories",
    "items": {
        "type": "object", "required": ["key", "name", "icon"],
        "properties": {
            "key": {"type": "string", "enum": list(APP_CATEGORIES)},
            "name": {"type": "string"},
            "icon": {"type": "string"},
        },
        "additionalProperties": False,
    },
}

STATS_SCHEMA = {
    "type": "object", "title": "JobStats",
    "required": ["total", "categories"],
    "properties": {
        "total": {"type": "integer", "minimum": 0},
        "categories": {
            "type": "object", "additionalProperties": {"type": "integer", "minimum": 0},
            "description": "Distinct jobs per category. Zero-count categories are omitted. A job can belong to several categories, so these counts may sum to more than total.",
        },
    },
    "additionalProperties": False,
}

ERROR_SCHEMA = {
    "type": "object", "required": ["detail"],
    "properties": {"detail": {"type": "string"}},
    "additionalProperties": False,
}

JOB_EXAMPLE = {
    "id": 42, "title": "Backend Developer", "company": "Example Company",
    "location": "Riyadh, Saudi Arabia", "url": "https://example.com/jobs/42",
    "source": "fixture", "salary": "SAR 15,000–20,000", "job_type": "Full time",
    "tags": ["Python", "FastAPI"], "is_remote": False, "original_source": "Example Careers",
    "emoji": "💻", "created_at": "2026-12-09 09:30:00", "categories": ["backend"],
}


def json_response(description, schema, examples):
    return {
        "description": description,
        "content": {"application/json": {"schema": schema, "examples": examples}},
    }


CATEGORY_RESPONSES = {
    200: json_response("Available category keys and display labels.", CATEGORIES_SCHEMA, {
        "categories": {"value": [
            {"key": key, "name": category["name"], "icon": category["icon"]}
            for key, category in APP_CATEGORIES.items()
        ]},
    }),
}

JOB_LIST_RESPONSES = {
    200: json_response("A page of job summaries; descriptions are available from the detail endpoint.", JOBS_PAGE_SCHEMA, {
        "page": {"summary": "One matching job", "value": {"jobs": [JOB_EXAMPLE], "page": 1, "limit": 20, "total": 1, "has_next": False}},
        "empty": {"summary": "No matching jobs", "value": {"jobs": [], "page": 1, "limit": 20, "total": 0, "has_next": False}},
    }),
    400: json_response("At least one requested category key is unknown.", ERROR_SCHEMA, {
        "invalid_category": {"value": {"detail": f"Invalid categories: ['unknown']. Valid: {sorted(APP_CATEGORIES)}"}},
    }),
}

JOB_DETAIL_RESPONSES = {
    200: json_response("Complete job details.", JOB_DETAIL_SCHEMA, {
        "job": {"value": {**JOB_EXAMPLE, "description": "Build and maintain Python APIs with the backend team."}},
    }),
    404: json_response("No job has this ID.", ERROR_SCHEMA, {"missing": {"value": {"detail": "Job not found"}}}),
}

STATS_RESPONSES = {
    200: json_response("Current job and category counts.", STATS_SCHEMA, {
        "overlapping_categories": {"summary": "One job belongs to two categories", "value": {"total": 1, "categories": {"android": 1, "ios": 1}}},
        "empty": {"value": {"total": 0, "categories": {}}},
    }),
}
