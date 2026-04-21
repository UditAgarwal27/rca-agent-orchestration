"""
Contract Validator Tools — fetch OpenAPI specs and validate payloads.

Two functions:
  fetch_openapi_spec        → downloads a service's swagger.json from Azure Repos
  validate_payload_against_spec → compares actual payload vs spec schema
"""

from __future__ import annotations

import base64
import httpx
import structlog

from config import get_settings

logger = structlog.get_logger()


async def fetch_openapi_spec(service_name: str) -> dict:
    """
    Fetch the OpenAPI/Swagger spec for a service from Azure Repos.

    Tries common file paths: swagger.json, openapi.json, openapi.yaml
    in the service's repository.

    Adjust the URL pattern to match how your org stores specs.
    """
    settings = get_settings()

    if not settings.swagger_repo_base_url or not settings.swagger_repo_pat:
        return {"error": "Swagger repo not configured"}

    # Azure Repos REST API uses Basic auth with PAT
    auth_token = base64.b64encode(f":{settings.swagger_repo_pat}".encode()).decode()
    headers = {"Authorization": f"Basic {auth_token}"}

    # Try common spec file paths within the service's repo
    candidate_paths = [
        "swagger.json",
        "openapi.json",
        "docs/swagger.json",
        "docs/openapi.json",
        "api/swagger.json",
    ]

    logger.info("fetch_openapi_spec", service=service_name)

    async with httpx.AsyncClient(timeout=30.0) as client:
        for path in candidate_paths:
            # Azure Repos Items API:
            # GET /repositories/{repo}/items?path={path}&api-version=7.1
            url = (
                f"{settings.swagger_repo_base_url}/{service_name}"
                f"/items?path=/{path}&api-version=7.1"
            )

            try:
                resp = await client.get(url, headers=headers)
                if resp.status_code == 200:
                    # Azure returns the file content directly for JSON files
                    try:
                        spec = resp.json()
                        logger.info("fetch_openapi_spec_found", service=service_name, path=path)
                        return spec
                    except Exception:
                        # Might be raw text, try to parse
                        continue
            except Exception:
                continue

    logger.warning("fetch_openapi_spec_not_found", service=service_name)
    return {"error": f"No OpenAPI spec found for {service_name}"}


def validate_payload_against_spec(
    spec: dict,
    endpoint: str,
    method: str,
    payload: dict,
) -> list[dict]:
    """
    Validate a request payload against the OpenAPI spec.

    Walks the spec's requestBody schema for the given endpoint/method,
    compares it against the actual payload, and returns a list of
    violations (empty list = valid).

    Each violation:
        {
            "field": "voucherType",
            "expected": "enum: [LAB, DOCTOR, PHARMACY]",
            "actual": "UNKNOWN_TYPE",
            "violation": "enum_mismatch"
        }
    """
    violations = []
    method = method.lower()

    # Find the endpoint in the spec
    paths = spec.get("paths", {})

    # Try exact match first, then pattern match
    path_spec = paths.get(endpoint)
    if not path_spec:
        # Try matching with path params: /api/v1/vouchers/{id} vs /api/v1/vouchers/123
        for spec_path, spec_data in paths.items():
            normalised = spec_path
            # Replace {param} with wildcard for simple matching
            import re
            pattern = re.sub(r"\{[^}]+\}", "[^/]+", spec_path)
            if re.fullmatch(pattern, endpoint):
                path_spec = spec_data
                break

    if not path_spec:
        return [{"field": "_endpoint", "expected": "valid endpoint",
                 "actual": endpoint, "violation": "endpoint_not_found"}]

    method_spec = path_spec.get(method)
    if not method_spec:
        return [{"field": "_method", "expected": f"valid method for {endpoint}",
                 "actual": method, "violation": "method_not_found"}]

    # Get the request body schema
    request_body = method_spec.get("requestBody", {})
    content = request_body.get("content", {})
    json_content = content.get("application/json", {})
    schema = json_content.get("schema", {})

    # Resolve $ref if present
    schema = _resolve_ref(spec, schema)

    if not schema:
        return []  # No schema to validate against

    # Validate required fields
    required_fields = schema.get("required", [])
    for field in required_fields:
        if field not in payload:
            violations.append({
                "field": field,
                "expected": "required field present",
                "actual": "missing",
                "violation": "required_field_missing",
            })

    # Validate field types and enums
    properties = schema.get("properties", {})
    for field, value in payload.items():
        if field not in properties:
            violations.append({
                "field": field,
                "expected": "known field",
                "actual": field,
                "violation": "unknown_field",
            })
            continue

        field_schema = _resolve_ref(spec, properties[field])
        field_type = field_schema.get("type")
        field_enum = field_schema.get("enum")

        # Type check
        if field_type:
            actual_type = _json_type(value)
            if actual_type != field_type and not (field_type == "integer" and actual_type == "number"):
                violations.append({
                    "field": field,
                    "expected": f"type: {field_type}",
                    "actual": f"type: {actual_type}, value: {value}",
                    "violation": "type_mismatch",
                })

        # Enum check
        if field_enum and value not in field_enum:
            violations.append({
                "field": field,
                "expected": f"enum: {field_enum}",
                "actual": str(value),
                "violation": "enum_mismatch",
            })

    return violations


def _resolve_ref(spec: dict, schema: dict) -> dict:
    """Resolve a JSON Schema $ref pointer."""
    ref = schema.get("$ref")
    if not ref:
        return schema

    # $ref format: "#/components/schemas/VoucherRequest"
    parts = ref.lstrip("#/").split("/")
    resolved = spec
    for part in parts:
        resolved = resolved.get(part, {})
    return resolved


def _json_type(value) -> str:
    """Map Python type to JSON Schema type."""
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "null"