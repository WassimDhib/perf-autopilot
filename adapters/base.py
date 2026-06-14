"""
Base adapter interface.

An adapter knows how to extract app-specific metadata that generic scanners
can't derive on their own (operation mix, SLAs, data loader commands, etc.)
and how to translate a discovery.json into test asset configurations.

Concrete adapters inherit from BaseAdapter and override the methods they need.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


# ── Canonical data structures produced by adapters ───────────────────────────

@dataclass
class OperationSpec:
    """One testable operation (maps to a Faban @BenchmarkOperation or a k6 step)."""
    name: str
    method: str               # HTTP method
    path: str                 # URL path
    mode: str                 # rest | jsf | websocket | rpc
    mix_pct: float            # target % of total traffic
    p90_sla_ms: float         # SLA: max allowed 90th-percentile response time (ms)
    description: str = ""
    sequence: str = ""        # which sequence this operation belongs to
    tags: list = field(default_factory=list)


@dataclass
class SequenceSpec:
    """One logical user scenario (Faban StatefulSequence or k6 scenario)."""
    name: str
    mix_pct: float            # % of virtual user sessions executing this sequence
    operations: list = field(default_factory=list)   # list of OperationSpec names
    description: str = ""


@dataclass
class DataLoaderSpec:
    """How to populate the test dataset for a given scale."""
    scale: int
    command: str              # shell command to run the loader
    expected_counts: dict     # entity → expected row count after loading
    description: str = ""


@dataclass
class LoadProfileSpec:
    """Faban / load tool parameters."""
    tool: str                 # faban | k6 | locust | jmeter
    scale: int
    threads_per_scale: int
    ramp_up_s: int
    steady_state_s: int
    ramp_down_s: int
    cycle_mean_s: float = 10.0
    thread_start_delay_ms: int = 100
    stats_interval_s: int = 30
    additional_params: dict = field(default_factory=dict)


@dataclass
class AppDiscovery:
    """
    Normalized output produced by an adapter's discover() method.
    The orchestrator merges this into the global discovery.json.
    """
    adapter_name: str
    operations: list          # list of OperationSpec dicts
    sequences: list           # list of SequenceSpec dicts
    load_profile: dict        # LoadProfileSpec dict
    data_loader: dict         # DataLoaderSpec dict
    sla: dict                 # { p90_max_ms, error_rate_max_pct, cycle_deviation_max_pct }
    extra: dict = field(default_factory=dict)   # adapter-specific extras


# ── Base adapter ─────────────────────────────────────────────────────────────

class BaseAdapter(ABC):
    """
    Abstract adapter. Subclasses must implement discover() and
    optionally override generate_run_config() and generate_loader_command().
    """

    name: str = "base"

    def __init__(self, config: dict):
        """
        config: the app-level section from config.yaml, plus resolved server entries.
        """
        self.config = config
        self.load_cfg = config.get("load", {})
        self.sla_cfg = config.get("sla", {})

    # ── Required ──────────────────────────────────────────────────────────────

    @abstractmethod
    def discover(self) -> AppDiscovery:
        """
        Return normalized app discovery metadata.
        Called once per run, before any external connection is needed.
        Must not fail if source code is unavailable — return best-effort.
        """

    # ── Optional overrides ────────────────────────────────────────────────────

    def generate_run_config(self, discovery: dict) -> dict:
        """
        Return a dict describing how to configure the load tool run.
        Default implementation reads from config.yaml load section.
        Override to produce tool-specific config (e.g. run.xml for Faban).
        """
        return {
            "tool": self.load_cfg.get("tool", "faban"),
            "scale": self.load_cfg.get("scale", 1),
            "ramp_up_s": self.load_cfg.get("ramp_up_s", 600),
            "steady_state_s": self.load_cfg.get("steady_state_s", 3600),
            "ramp_down_s": self.load_cfg.get("ramp_down_s", 300),
        }

    def generate_loader_command(self, scale: int, db_url: str, db_user: str, db_pass: str) -> str:
        """
        Return a shell command that populates the test dataset for the given scale.
        Default: empty — adapter must override if it supports automated loading.
        """
        return ""

    def validate_sla(self, results: dict) -> dict:
        """
        Check a results dict (from results-parser.py) against the SLA.
        Returns { "pass": bool, "violations": [...] }
        """
        p90_max = self.sla_cfg.get("response_time_p90_max_ms", 2000)
        error_max = self.sla_cfg.get("error_rate_max_pct", 1.0)
        violations = []

        for op in results.get("operations", []):
            p90 = op.get("p90_ms", 0)
            if p90 > p90_max:
                violations.append({
                    "operation": op["name"],
                    "metric": "p90_ms",
                    "value": p90,
                    "threshold": p90_max,
                })
            err_pct = op.get("error_rate_pct", 0)
            if err_pct > error_max:
                violations.append({
                    "operation": op["name"],
                    "metric": "error_rate_pct",
                    "value": err_pct,
                    "threshold": error_max,
                })

        return {"pass": len(violations) == 0, "violations": violations}

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _server(self, role: str) -> Optional[dict]:
        for srv in self.config.get("servers", []):
            if srv.get("role") == role or srv.get("id") == role:
                return srv
        return None

    def _db_server(self) -> Optional[dict]:
        return self._server("database")

    def _app_server(self, server_id: str) -> Optional[dict]:
        return self._server(server_id)

    @property
    def scale(self) -> int:
        return int(self.load_cfg.get("scale", 1))
