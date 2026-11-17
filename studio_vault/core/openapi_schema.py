"""OpenAPI 3.1.0 specification generator for Studio Vault's local read-only /v1 REST API."""

from __future__ import annotations

from typing import Any

from studio_vault import APP_NAME, __version__


def _qparam(name: str, desc: str, typ: str = "string", default: Any = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": typ}
    if default is not None:
        schema["default"] = default
    return {"name": name, "in": "query", "required": False, "description": desc, "schema": schema}


def _pparam(name: str, desc: str) -> dict[str, Any]:
    return {"name": name, "in": "path", "required": True, "description": desc, "schema": {"type": "string"}}


def _get_op(
    op_id: str,
    summary: str,
    params: list[dict[str, Any]] | None = None,
    ctype: str = "application/json",
) -> dict[str, Any]:
    op: dict[str, Any] = {
        "operationId": op_id,
        "summary": summary,
        "responses": {
            "200": {
                "description": summary,
                "content": {ctype: {"schema": {"type": "object" if ctype == "application/json" else "string"}}},
            },
            "401": {"description": "Missing or invalid Bearer token (when token auth is enabled)"},
            "403": {"description": "Forbidden host header or blocked browser cross-origin request"},
            "404": {"description": "Requested resource not found"},
            "405": {"description": "Read-only API: only GET and HEAD requests are permitted"},
        },
    }
    if params:
        op["parameters"] = params
    return {"get": op}


def build_openapi_spec(base_url: str, auth_required: bool = False) -> dict[str, Any]:
    """Build a standalone OpenAPI 3.1.0 schema describing all read-only /v1 endpoints."""
    clean_base = str(base_url or "http://127.0.0.1:48770/v1").rstrip("/")
    pid_param = _pparam("project_id", "Studio Vault project identifier")
    bid_param = _pparam("bounce_id", "Indexed studio bounce identifier")

    spec: dict[str, Any] = {
        "openapi": "3.1.0",
        "info": {
            "title": f"{APP_NAME} Local Read-Only API",
            "version": __version__,
            "summary": "Strictly read-only (GET/HEAD) local loopback API for Ableton project metadata, bounces, notes, feedback, Git timelines, and Doctor health.",
            "x-read-only": True,
        },
        "servers": [{"url": clean_base, "description": "Loopback Read-Only HTTP Server"}],
        "components": {
            "securitySchemes": {
                "BearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "Optional Keychain Bearer token (Authorization: Bearer <LOCAL_API_TOKEN> or X-Studio-Vault-Key).",
                }
            }
        },
        "paths": {
            "/health": _get_op("getHealth", "Server status, mode, auth state, and library counts"),
            "/openapi.json": _get_op("getOpenApiSpec", "OpenAPI 3.1.0 discovery schema"),
            "/stats": _get_op("getStats", "Aggregated counts by status, type, health, collaborators, genres, and labels"),
            "/taxonomy": _get_op("getTaxonomy", "Configured statuses, project types, master types, mix cuts, note/marker categories, and Camelot map"),
            "/projects": _get_op("listProjects", "Filter, sort, and paginate Studio Vault project cards", [
                _qparam("q", "Case-insensitive text search across title, artist, genre, key, credits, and release metadata"),
                _qparam("status", "Filter by lifecycle status key (comma-separated or repeated)"),
                _qparam("type", "Filter by project_type (original, remix, bootleg, edit, radio_show, dj_mix)"),
                _qparam("collaborator", "Filter by collaborator name(s)"),
                _qparam("collab_mode", "Collaborator matching mode: any | all | solo", default="any"),
                _qparam("label", "Filter by release label substring"),
                _qparam("genre", "Filter by genre substring"),
                _qparam("camelot", "Filter by Camelot key (e.g. 8A)"),
                _qparam("health_status", "Filter by Doctor health (healthy, warning, critical, unknown)"),
                _qparam("has_open_feedback", "Set to 1/true for tracks with unresolved feedback markers", "boolean"),
                _qparam("signed_only", "Set to 1/true for signed tracks only", "boolean"),
                _qparam("has_artwork", "Set to 1/true for tracks with artwork", "boolean"),
                _qparam("bpm_min", "Minimum BPM threshold", "number"),
                _qparam("bpm_max", "Maximum BPM threshold", "number"),
                _qparam("sort", "Sort key: updated_at | title | bpm | release_date | bounce_date | status | camelot", default="updated_at"),
                _qparam("order", "Sort order: asc | desc", default="desc"),
                _qparam("limit", "Maximum items to return (1..1000)", "integer", 200),
                _qparam("offset", "Zero-based pagination offset", "integer", 0),
            ]),
            "/projects/{project_id}": _get_op("getProjectDetail", "Full read-only project metadata, mixes, bounces, notes, markers, commits, and cached Doctor report", [pid_param]),
            "/projects/{project_id}/bounces": _get_op("listProjectBounces", "Audio bounces indexed for a project", [
                pid_param,
                _qparam("source_kind", "Filter by managed_master | project_demo | external_bounce"),
                _qparam("master_type", "Filter by master_type"),
                _qparam("format", "Filter by audio format (e.g. WAV, AIFF, MP3)"),
            ]),
            "/projects/{project_id}/versions": _get_op("listProjectVersions", "Discovered .als mix files and active session path", [pid_param]),
            "/projects/{project_id}/notes": _get_op("listProjectNotes", "Session notes attached to a project", [
                pid_param,
                _qparam("category", "Filter by note category"),
                _qparam("pinned_only", "Set to 1/true for pinned notes only", "boolean"),
                _qparam("unresolved_only", "Set to 1/true for unresolved notes only", "boolean"),
            ]),
            "/projects/{project_id}/markers": _get_op("listProjectMarkers", "Timestamped @ MM:SS feedback markers for a project", [
                pid_param,
                _qparam("category", "Filter by marker category"),
                _qparam("bounce_id", "Filter by bounce_id"),
                _qparam("unresolved_only", "Set to 1/true for unresolved markers only", "boolean"),
            ]),
            "/projects/{project_id}/commits": _get_op("listProjectCommits", "Git commit timeline for a project (no cache writes)", [
                pid_param,
                _qparam("limit", "Maximum commit entries (1..250)", "integer", 40),
            ]),
            "/projects/{project_id}/diff": _get_op("diffProjectAls", "In-memory semantic XML musical diff between revisions or WORKTREE", [
                pid_param,
                _qparam("als", "Optional .als filename inside the project"),
                _qparam("old", "Base Git revision", default="HEAD~1"),
                _qparam("new", "Target revision or WORKTREE", default="WORKTREE"),
            ]),
            "/projects/{project_id}/health": _get_op("getProjectHealth", "Cached Doctor dependency report, or live in-memory scan when live=1", [
                pid_param,
                _qparam("live", "Set to 1/true to run a fresh non-persisting .als scan", "boolean"),
                _qparam("als", "Optional .als filename when live=1"),
            ]),
            "/projects/{project_id}/artwork": _get_op("getProjectArtwork", "Binary cover image (image/jpeg, image/png, image/webp)", [pid_param], ctype="image/*"),
            "/bounces": _get_op("listAllBounces", "Cross-library audio bounces enriched with project metadata", [
                _qparam("project_id", "Restrict to one project_id"),
                _qparam("source_kind", "Filter by managed_master | project_demo | external_bounce"),
                _qparam("master_type", "Filter by master_type"),
                _qparam("format", "Filter by audio format"),
                _qparam("q", "Substring filter on bounce name or track title"),
                _qparam("limit", "Maximum items (1..1000)", "integer", 200),
                _qparam("offset", "Zero-based pagination offset", "integer", 0),
            ]),
            "/bounces/{bounce_id}/peaks": _get_op("getBouncePeaks", "8-bit waveform peaks array (0..255), cached or extracted in memory without writing SQLite", [
                bid_param,
                _qparam("bins", "Waveform resolution (16..4096)", "integer", 800),
            ]),
            "/feedback": _get_op("listAllFeedback", "Cross-library feedback markers and track notes", [
                _qparam("project_id", "Restrict to one project_id"),
                _qparam("category", "Filter by category"),
                _qparam("unresolved_only", "Default 1/true; set 0/false to include resolved feedback", "boolean", True),
            ]),
            "/releases": _get_op("listReleases", "Commercial release catalog view (ISRC, UPC, label, release_date, links)", [
                _qparam("q", "Substring search across title, artist, album, label, catalog_number, or ISRC"),
                _qparam("signed_only", "Set to 1/true for signed tracks only", "boolean"),
                _qparam("label", "Filter by label substring"),
                _qparam("isrc", "Exact ISRC filter"),
                _qparam("limit", "Maximum items (1..1000)", "integer", 200),
                _qparam("offset", "Zero-based pagination offset", "integer", 0),
            ]),
        },
    }
    if auth_required:
        spec["security"] = [{"BearerAuth": []}]
    return spec


__all__ = ["build_openapi_spec"]
