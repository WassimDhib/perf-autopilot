#!/usr/bin/env python3
"""
Phase 01 — Discovery orchestrator.

Reads config.yaml, runs all discovery sub-tools in parallel, and merges
everything into a single discovery.json in the output directory.

Usage:
  python3 discover.py [--config config.yaml] [--output-dir ./results] [--verbose]

Sub-tools invoked:
  01-discover/infra/collect-os.sh          (per server)
  01-discover/infra/collect-jvm.sh         (per app server)
  01-discover/infra/collect-appserver.sh   (per app server)
  01-discover/infra/collect-db.sh          (database server)
  01-discover/app/source-scanner.py        (source_code.path if set)
  01-discover/app/openapi-parser.py        (api.openapi_url if set)
  01-discover/datamodel/schema-extractor.py (database)
  adapters/<adapter>.discover()            (adapter-specific enrichment)
"""

import sys
import json
import time
import shlex
import argparse
import subprocess
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = Path(__file__).parent
INFRA_DIR = HERE / "01-discover" / "infra"
APP_DIR = HERE / "01-discover" / "app"
DATAMODEL_DIR = HERE / "01-discover" / "datamodel"


# ── Config loader ─────────────────────────────────────────────────────────────

def load_config(config_path: str) -> dict:
    try:
        import yaml
        with open(config_path) as f:
            return yaml.safe_load(f)
    except ImportError:
        # Fallback: very basic YAML-like parsing via json if PyYAML not available
        raise RuntimeError("PyYAML is required: pip install pyyaml")


# ── Shell script runner ───────────────────────────────────────────────────────

def run_script(script: Path, args: list[str], ssh_target: str = "local",
               timeout: int = 60, verbose: bool = False) -> dict:
    """Run a shell script, capture its JSON stdout. Returns {} on failure."""
    cmd = ["bash", str(script)] + [ssh_target] + args
    if verbose:
        print(f"  → {' '.join(shlex.quote(c) for c in cmd)}", flush=True)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
        if result.returncode != 0 and verbose:
            print(f"    stderr: {result.stderr[:300]}", flush=True)
        return json.loads(result.stdout) if result.stdout.strip() else {}
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
        if verbose:
            print(f"    WARN: {script.name} failed: {e}", flush=True)
        return {"_error": str(e)}


def run_python(script: Path, args: list[str], timeout: int = 120,
               verbose: bool = False) -> dict:
    """Run a Python script, capture its JSON stdout."""
    cmd = [sys.executable, str(script)] + args
    if verbose:
        print(f"  → {' '.join(shlex.quote(c) for c in cmd)}", flush=True)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
        if result.returncode != 0 and verbose:
            print(f"    stderr: {result.stderr[:500]}", flush=True)
        return json.loads(result.stdout) if result.stdout.strip() else {}
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
        if verbose:
            print(f"    WARN: {script.name} failed: {e}", flush=True)
        return {"_error": str(e)}


def ssh_target(server: dict) -> str:
    """Return 'user@host' for SSH or 'local' if no SSH config."""
    user = server.get("ssh_user")
    host = server.get("host", "localhost")
    key = server.get("ssh_key")
    if not user or host in ("localhost", "127.0.0.1"):
        return "local"
    base = f"{user}@{host}"
    # Note: key is handled via SSH config or ssh-agent; add -i flag if needed
    return base


# ── Discovery tasks ───────────────────────────────────────────────────────────

def discover_server(server: dict, verbose: bool) -> dict:
    target = ssh_target(server)
    srv_id = server.get("id", server.get("role", "unknown"))
    print(f"  [{srv_id}] Collecting OS/hardware ...", flush=True)

    os_info = run_script(INFRA_DIR / "collect-os.sh", [], target, verbose=verbose)

    result = {
        "id": srv_id,
        "role": server.get("role"),
        "host": server.get("host"),
        "port": server.get("port"),
        "os": os_info,
    }

    if server.get("role") == "app":
        as_cfg = server.get("appserver", {})
        pattern = as_cfg.get("jvm_process_pattern", "java")
        as_type = as_cfg.get("type", "wildfly")
        as_home = as_cfg.get("home", "/opt/wildfly")

        print(f"  [{srv_id}] Collecting JVM config ...", flush=True)
        result["jvm"] = run_script(
            INFRA_DIR / "collect-jvm.sh", [pattern], target, verbose=verbose
        )
        print(f"  [{srv_id}] Collecting app server config ...", flush=True)
        result["appserver"] = run_script(
            INFRA_DIR / "collect-appserver.sh", [as_type, as_home], target, verbose=verbose
        )

    return result


def discover_database(server: dict, verbose: bool) -> dict:
    target = ssh_target(server)
    db_type = server.get("type", "postgresql")
    print(f"  [database] Collecting DB config ({db_type}) ...", flush=True)

    db_info = run_script(
        INFRA_DIR / "collect-db.sh",
        [db_type, server.get("host", "localhost"), str(server.get("port", 5432)),
         server.get("database", "insurance"), server.get("db_user", "specj"),
         server.get("db_password", "specjpass")],
        target,
        verbose=verbose,
    )

    print(f"  [database] Extracting schema ...", flush=True)
    schema_args = [
        "--db-type", db_type,
        "--host", server.get("host", "localhost"),
        "--port", str(server.get("port", 5432)),
        "--database", server.get("database", "insurance"),
        "--user", server.get("db_user", "specj"),
        "--password", server.get("db_password", "specjpass"),
    ]
    schemas = server.get("schemas")
    if schemas:
        schema_args += ["--schemas"] + schemas

    schema_info = run_python(
        DATAMODEL_DIR / "schema-extractor.py", schema_args, verbose=verbose
    )

    return {
        "type": db_type,
        "config": db_info,
        "schema": schema_info,
    }


def discover_source(src_cfg: dict, verbose: bool) -> dict:
    src_path = src_cfg.get("path", ".")
    adapter = src_cfg.get("frameworks", ["javaee"])[0]
    faban_adapter = "faban" if "faban" in src_cfg.get("frameworks", []) else adapter

    print(f"  [source] Scanning Java source at '{src_path}' ...", flush=True)
    result = run_python(
        APP_DIR / "source-scanner.py",
        [src_path, "--adapter", faban_adapter],
        verbose=verbose,
        timeout=180,
    )
    return result


def discover_api(api_cfg: dict, servers: list[dict], verbose: bool) -> dict:
    openapi_url = api_cfg.get("openapi_url")
    base_url = None

    if not openapi_url:
        # Try to build base URL from first app server
        for srv in servers:
            if srv.get("role") == "app":
                proto = srv.get("protocol", "http")
                host = srv.get("host", "localhost")
                port = srv.get("port", 8080)
                ctx = srv.get("context_root", "")
                base_url = f"{proto}://{host}:{port}{ctx}"
                break

    if not openapi_url and not base_url:
        return {"_skipped": "No OpenAPI URL or app server configured"}

    print(f"  [api] Fetching OpenAPI spec ...", flush=True)
    args = []
    if openapi_url:
        args = ["--spec-url", openapi_url]
    else:
        args = ["--base-url", base_url]

    return run_python(APP_DIR / "openapi-parser.py", args, verbose=verbose)


# ── Network latency probe ─────────────────────────────────────────────────────

def probe_latency(host: str, port: int, verbose: bool) -> float:
    """Return average RTT in ms using a TCP connect probe (3 attempts)."""
    import socket
    import time

    latencies = []
    for _ in range(3):
        t0 = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=2):
                pass
            latencies.append((time.monotonic() - t0) * 1000)
        except OSError:
            pass
    return round(sum(latencies) / len(latencies), 2) if latencies else -1


# ── Main orchestrator ─────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="perf-autopilot — Phase 01: Discover")
    parser.add_argument("--config", default=str(HERE / "config.yaml"), help="Path to config.yaml")
    parser.add_argument("--output-dir", default=None, help="Override output directory")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--skip-infra", action="store_true", help="Skip server SSH collection")
    parser.add_argument("--skip-source", action="store_true", help="Skip Java source scanning")
    parser.add_argument("--skip-api", action="store_true", help="Skip OpenAPI discovery")
    parser.add_argument("--skip-schema", action="store_true", help="Skip DB schema extraction")
    args = parser.parse_args()

    print("=" * 60)
    print("perf-autopilot — Phase 01: DISCOVERY")
    print("=" * 60)

    cfg = load_config(args.config)
    output_dir = Path(args.output_dir or cfg.get("output", {}).get("dir", "./results"))
    output_dir.mkdir(parents=True, exist_ok=True)

    app_cfg = cfg.get("app", {})
    servers = cfg.get("servers", [])
    src_cfg = cfg.get("source_code", {})
    api_cfg = cfg.get("api", {})

    discovery = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "config_file": str(Path(args.config).resolve()),
        "app": {
            "name": app_cfg.get("name", "unknown"),
            "version": app_cfg.get("version", ""),
            "adapter": app_cfg.get("adapter", "generic"),
            "description": app_cfg.get("description", ""),
        },
        "infra": {"servers": [], "database": {}, "network": {}},
        "source": {},
        "api": {},
        "data_model": {},
        "adapter_discovery": {},
    }

    # ── Infra discovery (parallel per server) ────────────────────────────────
    if not args.skip_infra:
        print("\n[01] Infrastructure discovery")
        app_servers = [s for s in servers if s.get("role") == "app"]
        db_servers = [s for s in servers if s.get("role") == "database"]

        with ThreadPoolExecutor(max_workers=min(4, len(servers))) as pool:
            futures = {
                pool.submit(discover_server, s, args.verbose): s
                for s in app_servers
            }
            for fut in as_completed(futures):
                try:
                    discovery["infra"]["servers"].append(fut.result())
                except Exception as e:
                    discovery["infra"]["servers"].append({"_error": str(e)})

        if db_servers:
            discovery["infra"]["database"] = discover_database(db_servers[0], args.verbose)

        # Network latency probes
        print("  [network] Probing TCP latency ...", flush=True)
        for srv in app_servers:
            host = srv.get("host", "localhost")
            port = srv.get("port", 8080)
            lat = probe_latency(host, port, args.verbose)
            srv_id = srv.get("id", srv.get("role"))
            discovery["infra"]["network"][f"driver_to_{srv_id}_ms"] = lat
            if args.verbose:
                print(f"    {srv_id}: {lat} ms", flush=True)

    # ── Source code discovery ─────────────────────────────────────────────────
    if not args.skip_source and src_cfg.get("path"):
        print("\n[02] Source code discovery")
        discovery["source"] = discover_source(src_cfg, args.verbose)

    # ── OpenAPI discovery ─────────────────────────────────────────────────────
    if not args.skip_api:
        print("\n[03] API discovery")
        if api_cfg.get("web_navigate") or api_cfg.get("openapi_url"):
            discovery["api"] = discover_api(api_cfg, servers, args.verbose)
        else:
            discovery["api"] = {"_skipped": "api.openapi_url and api.web_navigate not set"}
            print("  Skipped (no OpenAPI URL configured)")

    # ── Adapter enrichment ────────────────────────────────────────────────────
    adapter_name = app_cfg.get("adapter", "generic")
    try:
        from adapters import get_adapter
        print(f"\n[04] Adapter enrichment ({adapter_name})")
        adapter = get_adapter(adapter_name, cfg)
        app_disc = adapter.discover()
        discovery["adapter_discovery"] = {
            "operations": app_disc.operations,
            "sequences": app_disc.sequences,
            "load_profile": app_disc.load_profile,
            "data_loader": app_disc.data_loader,
            "sla": app_disc.sla,
            "extra": app_disc.extra,
        }
        # Also generate run config
        discovery["run_config"] = adapter.generate_run_config(discovery)
        print(f"  Loaded {len(app_disc.operations)} operations, {len(app_disc.sequences)} sequences")
    except (ImportError, ValueError) as e:
        print(f"  WARN: Adapter '{adapter_name}' not available: {e}")
        discovery["adapter_discovery"] = {"_error": str(e)}

    # ── Write discovery.json ──────────────────────────────────────────────────
    out_filename = cfg.get("output", {}).get("discovery_file", "discovery.json")
    out_path = output_dir / out_filename
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(discovery, f, indent=2, default=str)

    print(f"\n{'=' * 60}")
    print(f"Discovery complete → {out_path}")
    print(f"  Servers scanned : {len(discovery['infra']['servers'])}")
    ops = len(discovery.get("adapter_discovery", {}).get("operations", []))
    seqs = len(discovery.get("adapter_discovery", {}).get("sequences", []))
    print(f"  Operations found: {ops}")
    print(f"  Sequences found : {seqs}")
    src_ops = discovery.get("source", {}).get("summary", {}).get("faban_operation_count", 0)
    src_ep = discovery.get("source", {}).get("summary", {}).get("endpoint_count", 0)
    if src_ops or src_ep:
        print(f"  Source scan     : {src_ops} Faban ops, {src_ep} REST endpoints")
    print(f"{'=' * 60}\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
