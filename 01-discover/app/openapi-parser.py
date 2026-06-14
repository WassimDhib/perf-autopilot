#!/usr/bin/env python3
"""
Discover REST endpoints from an OpenAPI/Swagger specification.

Sources tried in order:
  1. --spec-file  : local JSON/YAML file
  2. --spec-url   : HTTP(S) URL (e.g. /v3/api-docs, /swagger.json)
  3. Auto-probe   : common paths on --base-url (if no spec file/url given)

Output: JSON to stdout
Usage:
  python3 openapi-parser.py --base-url https://localhost:8080/insurance
  python3 openapi-parser.py --spec-file openapi.json
  python3 openapi-parser.py --spec-url https://host:8080/v3/api-docs
"""

import sys
import json
import argparse
import urllib.request
import urllib.error
import ssl
from pathlib import Path
from dataclasses import dataclass, asdict, field
from typing import Optional

# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class Parameter:
    name: str
    location: str       # path | query | header | body
    required: bool
    type: str
    description: str = ""

@dataclass
class Response:
    status_code: str
    description: str

@dataclass
class Endpoint:
    method: str
    path: str
    operation_id: str
    summary: str
    description: str
    tags: list = field(default_factory=list)
    parameters: list = field(default_factory=list)
    responses: list = field(default_factory=list)
    security: list = field(default_factory=list)
    produces: str = ""
    consumes: str = ""

# ── Probe paths for auto-discovery ───────────────────────────────────────────

PROBE_PATHS = [
    "/v3/api-docs",
    "/v3/api-docs.yaml",
    "/v2/api-docs",
    "/swagger.json",
    "/swagger.yaml",
    "/openapi.json",
    "/openapi.yaml",
    "/api-docs",
    "/api/swagger.json",
]

# ── HTTP helper ───────────────────────────────────────────────────────────────

def _make_ssl_ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx

def fetch_url(url: str, timeout: int = 10) -> Optional[bytes]:
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json,application/yaml,*/*"})
        with urllib.request.urlopen(req, timeout=timeout, context=_make_ssl_ctx()) as resp:
            return resp.read()
    except Exception:
        return None

def load_spec(spec_file: Optional[str], spec_url: Optional[str], base_url: Optional[str]) -> Optional[dict]:
    raw: Optional[bytes] = None
    source = ""

    if spec_file:
        raw = Path(spec_file).read_bytes()
        source = spec_file
    elif spec_url:
        raw = fetch_url(spec_url)
        source = spec_url
    elif base_url:
        base = base_url.rstrip("/")
        for probe in PROBE_PATHS:
            raw = fetch_url(base + probe)
            if raw:
                source = base + probe
                break

    if not raw:
        return None

    # Try JSON first, then YAML
    try:
        return json.loads(raw.decode("utf-8")), source
    except (json.JSONDecodeError, UnicodeDecodeError):
        pass

    try:
        import yaml
        return yaml.safe_load(raw.decode("utf-8")), source
    except Exception:
        return None


# ── Parsers ───────────────────────────────────────────────────────────────────

def parse_openapi_v3(spec: dict) -> list[Endpoint]:
    endpoints = []
    paths = spec.get("paths", {})
    global_servers = spec.get("servers", [{}])
    base_path = ""
    if global_servers:
        base_path = global_servers[0].get("url", "").rstrip("/")
        if base_path.startswith("http"):
            base_path = ""  # keep only the path prefix, not full URL

    for path, path_item in paths.items():
        full_path = base_path + path
        for method, operation in path_item.items():
            if method in ("get", "post", "put", "delete", "patch", "head", "options"):
                params = []
                for p in operation.get("parameters", []) + path_item.get("parameters", []):
                    schema = p.get("schema", {})
                    params.append(Parameter(
                        name=p.get("name", ""),
                        location=p.get("in", ""),
                        required=p.get("required", False),
                        type=schema.get("type", p.get("type", "")),
                        description=p.get("description", ""),
                    ))

                # Request body
                body = operation.get("requestBody", {})
                if body:
                    content = body.get("content", {})
                    for media_type in content:
                        params.append(Parameter(
                            name="body",
                            location="body",
                            required=body.get("required", False),
                            type=media_type,
                            description=body.get("description", ""),
                        ))

                responses = [
                    Response(status_code=str(code), description=resp.get("description", ""))
                    for code, resp in operation.get("responses", {}).items()
                ]

                security = [list(s.keys()) for s in operation.get("security", [])]

                produces = ""
                for resp in operation.get("responses", {}).values():
                    content = resp.get("content", {})
                    if content:
                        produces = list(content.keys())[0]
                        break

                endpoints.append(Endpoint(
                    method=method.upper(),
                    path=full_path,
                    operation_id=operation.get("operationId", ""),
                    summary=operation.get("summary", ""),
                    description=operation.get("description", ""),
                    tags=operation.get("tags", []),
                    parameters=[asdict(p) for p in params],
                    responses=[asdict(r) for r in responses],
                    security=security,
                    produces=produces,
                ))

    return endpoints


def parse_swagger_v2(spec: dict) -> list[Endpoint]:
    endpoints = []
    paths = spec.get("paths", {})
    base_path = spec.get("basePath", "").rstrip("/")

    global_consumes = spec.get("consumes", [])
    global_produces = spec.get("produces", [])

    for path, path_item in paths.items():
        full_path = base_path + path
        for method, operation in path_item.items():
            if method in ("get", "post", "put", "delete", "patch", "head", "options"):
                params = []
                for p in operation.get("parameters", []) + path_item.get("parameters", []):
                    params.append(Parameter(
                        name=p.get("name", ""),
                        location=p.get("in", ""),
                        required=p.get("required", False),
                        type=p.get("type", p.get("schema", {}).get("$ref", "object")),
                        description=p.get("description", ""),
                    ))

                responses = [
                    Response(str(code), resp.get("description", ""))
                    for code, resp in operation.get("responses", {}).items()
                ]

                produces = (operation.get("produces") or global_produces or [""])[0]
                consumes = (operation.get("consumes") or global_consumes or [""])[0]

                endpoints.append(Endpoint(
                    method=method.upper(),
                    path=full_path,
                    operation_id=operation.get("operationId", ""),
                    summary=operation.get("summary", ""),
                    description=operation.get("description", ""),
                    tags=operation.get("tags", []),
                    parameters=[asdict(p) for p in params],
                    responses=[asdict(r) for r in responses],
                    produces=produces,
                    consumes=consumes,
                ))

    return endpoints


def parse_spec(spec: dict) -> list[Endpoint]:
    version = str(spec.get("openapi", spec.get("swagger", "")))
    if version.startswith("3"):
        return parse_openapi_v3(spec)
    elif version.startswith("2"):
        return parse_swagger_v2(spec)
    return []


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="OpenAPI/Swagger endpoint extractor")
    parser.add_argument("--spec-file", help="Path to local OpenAPI JSON/YAML file")
    parser.add_argument("--spec-url", help="URL of the OpenAPI spec endpoint")
    parser.add_argument("--base-url", help="Base URL of the app — will probe common spec paths")
    parser.add_argument("--indent", type=int, default=2)
    args = parser.parse_args()

    if not any([args.spec_file, args.spec_url, args.base_url]):
        parser.print_help()
        sys.exit(1)

    result = load_spec(args.spec_file, args.spec_url, args.base_url)
    if result is None:
        out = {
            "source": None,
            "endpoints": [],
            "summary": {"endpoint_count": 0},
            "error": "Could not locate or parse an OpenAPI/Swagger specification.",
        }
        print(json.dumps(out, indent=args.indent))
        return

    spec, source = result
    endpoints = parse_spec(spec)

    # Extract tag → description map
    tags_map = {t.get("name", ""): t.get("description", "") for t in spec.get("tags", [])}

    # Basic auth schemes
    sec_schemes = {}
    components = spec.get("components", spec)
    for name, scheme in components.get("securitySchemes", {}).items():
        sec_schemes[name] = {"type": scheme.get("type", ""), "scheme": scheme.get("scheme", "")}

    out = {
        "source": source,
        "spec_version": spec.get("openapi", spec.get("swagger", "unknown")),
        "app_info": {
            "title": spec.get("info", {}).get("title", ""),
            "version": spec.get("info", {}).get("version", ""),
            "description": spec.get("info", {}).get("description", ""),
        },
        "security_schemes": sec_schemes,
        "tags": tags_map,
        "endpoints": [asdict(e) for e in endpoints],
        "summary": {
            "endpoint_count": len(endpoints),
            "methods": {m: sum(1 for e in endpoints if e.method == m) for m in ("GET", "POST", "PUT", "DELETE", "PATCH")},
        },
    }

    indent = args.indent if args.indent > 0 else None
    print(json.dumps(out, indent=indent, default=str))


if __name__ == "__main__":
    main()
