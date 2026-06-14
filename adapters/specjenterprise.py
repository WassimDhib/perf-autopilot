"""
SPECjEnterprise2018 Web Profile adapter.

All constants are taken directly from the project source rather than hard-coded
here: the source-scanner already extracted them into discovery.json at scan time.
This adapter provides the authoritative fallback values and knows how to
interpret the benchmark-specific structure (StatefulSequenceMix, audit endpoints,
data loader Gradle task, etc.)
"""

from __future__ import annotations
from dataclasses import asdict
from .base import (
    BaseAdapter, AppDiscovery,
    OperationSpec, SequenceSpec, LoadProfileSpec, DataLoaderSpec,
)

# ── Hard-coded benchmark constants (mirrors WebProfileConstants.java) ─────────
# These are the reference values; the source scanner will overwrite them if it
# finds different values in the actual codebase.

_JSF_MIX = 0.15
_REST_MIX = 0.85
_MAX90TH_S = 2.0           # seconds
_MAX90TH_MS = _MAX90TH_S * 1000

_THREADS_PER_SCALE = 10
_POLICYHOLDERS_PER_THREAD = 4
_VEHICLE_DESCRIPTIONS_PER_THREAD = 20
_VEHICLE_PROBABILITY = 0.8

_RAMP_UP = 600
_STEADY_STATE = 3600
_RAMP_DOWN = 300
_CYCLE_MEAN_S = 10

# Sequence mix (WebProfileConstants.INSURANCE_SEQUENCE_*)
_SEQUENCES = [
    ("Register Invalid",                          0.02),
    ("Register",                                  0.08),
    ("Remove Policy Holder",                      0.05),
    ("View User",                                 0.05),
    ("View User + Update User",                   0.10),
    ("Vehicle Add + Quote View",                  0.25),
    ("Vehicle Delete",                            0.10),
    ("Quote Accept + Vehicle View",               0.20),
    ("Quote Accept WebSocket + Vehicle View",     0.05),
    ("Vehicle View + Insurance View",             0.10),
]

# Operations with their REST endpoint (path, method) — from WebProfileConstants
_OPERATIONS = [
    # name                           path                                    method   mode
    ("REST - Login",                 "/authentication/getToken",             "POST",  "rest"),
    ("REST - Logout",                "/logout",                              "GET",   "rest"),
    ("REST - Register",              "/registration/add",                    "POST",  "rest"),
    ("REST - Register Invalid",      "/registration/add",                    "POST",  "rest"),
    ("REST - Unregister",            "/secure/policyHolder/remove",          "DELETE","rest"),
    ("REST - View User",             "/secure/policyHolder/get",             "GET",   "rest"),
    ("REST - Update User",           "/secure/policyHolder/update",          "PUT",   "rest"),
    ("REST - Add Vehicle",           "/secure/policyVehicle/add/{email}",    "POST",  "rest"),
    ("REST - View Vehicle",          "/secure/policyHolder/vehicle/{vin}",   "GET",   "rest"),
    ("REST - Delete Vehicle",        "/secure/policyVehicle/{vin}",          "DELETE","rest"),
    ("REST - View Quote",            "/secure/insuranceAgent/quotes",        "GET",   "rest"),
    ("REST - Accept Quote",          "/secure/policyHolder/quote/add",       "POST",  "rest"),
    ("REST - Accept Quote + WebSocket", "/insurance/quotews",               "WS",    "websocket"),
    ("REST - View Insurance",        "/secure/policyHolder/get/{email}",     "GET",   "rest"),
    ("JSF - Login",                  "/login.xhtml",                         "POST",  "jsf"),
    ("JSF - Logout",                 "/logout.xhtml",                        "GET",   "jsf"),
    ("JSF - Register",               "/register.xhtml",                      "POST",  "jsf"),
    ("JSF - Register Invalid",       "/register.xhtml",                      "POST",  "jsf"),
    ("JSF - Unregister",             "/unregister.xhtml",                    "POST",  "jsf"),
    ("JSF - View User",              "/user.xhtml",                          "GET",   "jsf"),
    ("JSF - Update User",            "/user.xhtml",                          "POST",  "jsf"),
    ("JSF - Add Vehicle",            "/vehicles.xhtml",                      "POST",  "jsf"),
    ("JSF - View Vehicle",           "/vehicle.xhtml",                       "GET",   "jsf"),
    ("JSF - Delete Vehicle",         "/vehicles.xhtml",                      "POST",  "jsf"),
    ("JSF - View Quote",             "/quote.xhtml",                         "GET",   "jsf"),
    ("JSF - Accept Quote",           "/quote.xhtml",                         "POST",  "jsf"),
    ("JSF - Accept Quote + WebSocket", "/quotews.xhtml",                    "POST",  "jsf"),
    ("JSF - View Insurance",         "/policy.xhtml",                        "GET",   "jsf"),
]

# Audit endpoints
_AUDIT_ENDPOINTS = [
    "/policyHoldersCount",
    "/vehiclesCount",
    "/vehicleInsuranceCount",
    "/policyCoverageCount",
    "/vehicleDescriptionCount",
    "/atomicityTests",
    "/jpaWriteThroughTest",
    "/phantomDeleteTest",
    "/phantomDeleteReadTest",
]


class SPECjEnterpriseAdapter(BaseAdapter):

    name = "specjenterprise"

    def discover(self) -> AppDiscovery:
        scale = self.scale
        ins_srv = self._server("insurance") or {}
        veh_srv = self._server("vehicle") or {}
        db_srv = self._db_server() or {}

        # Override mix from config SLA section if present
        p90_max_ms = float(self.sla_cfg.get("response_time_p90_max_ms", _MAX90TH_MS))
        error_max = float(self.sla_cfg.get("error_rate_max_pct", 1.0))
        cycle_dev = float(self.sla_cfg.get("cycle_deviation_max_pct", 5.0))

        # Build operations
        operations = []
        for (op_name, path, method, mode) in _OPERATIONS:
            mix = _REST_MIX / 14 if mode != "jsf" else _JSF_MIX / 14  # approximate per-op mix
            operations.append(asdict(OperationSpec(
                name=op_name,
                method=method,
                path=path,
                mode=mode,
                mix_pct=round(mix * 100, 2),
                p90_sla_ms=p90_max_ms,
            )))

        # Build sequences
        sequences = []
        for seq_name, seq_mix in _SEQUENCES:
            sequences.append(asdict(SequenceSpec(
                name=seq_name,
                mix_pct=round(seq_mix * 100, 1),
                description=f"{round(seq_mix*100)}% of virtual user sessions",
            )))

        # Load profile
        load_profile = asdict(LoadProfileSpec(
            tool=self.load_cfg.get("tool", "faban"),
            scale=scale,
            threads_per_scale=_THREADS_PER_SCALE,
            ramp_up_s=int(self.load_cfg.get("ramp_up_s", _RAMP_UP)),
            steady_state_s=int(self.load_cfg.get("steady_state_s", _STEADY_STATE)),
            ramp_down_s=int(self.load_cfg.get("ramp_down_s", _RAMP_DOWN)),
            cycle_mean_s=_CYCLE_MEAN_S,
            thread_start_delay_ms=int(self.load_cfg.get("thread_start_delay_ms", 100)),
            stats_interval_s=int(self.load_cfg.get("stats_interval_s", 30)),
            additional_params={
                "mode_mix": {"rest_pct": _REST_MIX * 100, "jsf_pct": _JSF_MIX * 100},
                "cipher_suite": "TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256",
                "keystorepass": "specjpass",
                "context_root": ins_srv.get("context_root", "/insurance"),
                "audit_endpoints": _AUDIT_ENDPOINTS,
            },
        ))

        # Data loader
        ph_per_scale = _THREADS_PER_SCALE * _POLICYHOLDERS_PER_THREAD
        veh_desc_per_scale = _THREADS_PER_SCALE * _VEHICLE_DESCRIPTIONS_PER_THREAD
        veh_per_scale = int(_THREADS_PER_SCALE * _POLICYHOLDERS_PER_THREAD * _VEHICLE_PROBABILITY)

        db_host = db_srv.get("host", "localhost")
        db_port = db_srv.get("port", 5432)
        db_name = db_srv.get("database", "insurance")
        db_user = db_srv.get("db_user", "specj")
        db_pass = db_srv.get("db_password", "${DB_PASSWORD}")

        loader_cmd = (
            f"./gradlew :insurance-loader:loadInsurance "
            f"-PinsuranceScale={scale} "
            f"-PdbUrl=\"jdbc:postgresql://{db_host}:{db_port}/{db_name}\" "
            f"-PdbUser={db_user} "
            f"-PdbPassword={db_pass}"
        )

        data_loader = asdict(DataLoaderSpec(
            scale=scale,
            command=loader_cmd,
            expected_counts={
                "policy_holders": scale * ph_per_scale,
                "vehicle_descriptions": scale * veh_desc_per_scale,
                "vehicles_insured": scale * veh_per_scale,
                "actuarial_classes": 5,
                "vehicle_classes": 29435,
                "coverage_classes": 96,
                "driver_classes": 1300,
            },
            description=(
                f"JPA loader (insurance-loader module). "
                f"Generates {scale * ph_per_scale} policy holders and "
                f"{scale * veh_desc_per_scale} vehicle descriptions for scale={scale}."
            ),
        ))

        return AppDiscovery(
            adapter_name=self.name,
            operations=operations,
            sequences=sequences,
            load_profile=load_profile,
            data_loader=data_loader,
            sla={
                "response_time_p90_max_ms": p90_max_ms,
                "error_rate_max_pct": error_max,
                "cycle_deviation_max_pct": cycle_dev,
            },
            extra={
                "benchmark_name": "SPECjEnterprise2018 Web Profile",
                "benchmark_version": "1.0.0",
                "metric_name": "WebjOPS",
                "driver_class": "org.spec.jent.driver.insurance.InsuranceDriver",
                "websocket_endpoint": f"wss://{ins_srv.get('host', 'localhost')}/insurance/quotews",
                "servers": {
                    "insurance": {
                        "host": ins_srv.get("host", "localhost"),
                        "port": ins_srv.get("port", 8080),
                        "context": ins_srv.get("context_root", "/insurance"),
                        "protocol": ins_srv.get("protocol", "https"),
                    },
                    "vehicle": {
                        "host": veh_srv.get("host", "localhost"),
                        "port": veh_srv.get("port", 8080),
                        "context": veh_srv.get("context_root", "/vehicle"),
                    },
                },
            },
        )

    def generate_run_config(self, discovery: dict) -> dict:
        """Generate the Faban run.xml parameter dict for this benchmark."""
        load = discovery.get("app", {}).get("load_profile", {})
        extra = discovery.get("app", {}).get("extra", {})
        ins = extra.get("servers", {}).get("insurance", {})
        veh = extra.get("servers", {}).get("vehicle", {})

        return {
            "tool": "faban",
            "benchmark_definition": "org.spec.jent.driver.DriverDef",
            "benchmark_name": "SPECjEnterprise2018_WebProfile",
            "scale": load.get("scale", 10),
            "ramp_up_s": load.get("ramp_up_s", 600),
            "steady_state_s": load.get("steady_state_s", 3600),
            "ramp_down_s": load.get("ramp_down_s", 300),
            "thread_start_delay_ms": load.get("thread_start_delay_ms", 100),
            "stats_interval_s": load.get("stats_interval_s", 30),
            "drivers": [
                {
                    "id": "jEntInsuranceDriver",
                    "class": "org.spec.jent.driver.insurance.InsuranceDriver",
                    "agents": load.get("scale", 10),
                    "params": {
                        "contextRoot": ins.get("context", "/insurance"),
                        "insHost": ins.get("host", "localhost"),
                        "insPort": str(ins.get("port", 8080)),
                        "vehicleHost": veh.get("host", "localhost"),
                        "vehiclePort": str(veh.get("port", 8080)),
                        "driverProtocol": ins.get("protocol", "https"),
                        "keystorepass": "specjpass",
                    },
                }
            ],
        }

    def generate_loader_command(self, scale: int, db_url: str, db_user: str, db_pass: str) -> str:
        return (
            f"./gradlew :insurance-loader:loadInsurance "
            f"-PinsuranceScale={scale} "
            f'-PdbUrl="{db_url}" '
            f"-PdbUser={db_user} "
            f"-PdbPassword={db_pass}"
        )
