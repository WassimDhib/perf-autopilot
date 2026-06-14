#!/usr/bin/env python3
"""
Scan Java source code to extract performance-relevant metadata:

  - REST endpoints     @Path, @GET/@POST/@PUT/@DELETE (JAX-RS)
  - Faban operations   @BenchmarkOperation, @StatefulSequenceMix
  - SLA constants      double / int fields (INSURANCE_MAX90TH, etc.)
  - Operation names    String constants ending in _OP_, _ENDPOINT_
  - JPA entities       @Entity, @Table

Output: JSON to stdout
Usage:  python3 source-scanner.py <source-root> [--adapter faban|javaee|springboot]
"""

import re
import sys
import json
import argparse
from pathlib import Path
from dataclasses import dataclass, field, asdict
from typing import Optional

# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class Endpoint:
    method: str
    path: str
    java_class: str
    java_method: str
    description: str = ""
    produces: str = ""
    consumes: str = ""

@dataclass
class FabanOperation:
    name: str
    java_method: str
    java_class: str
    mix: float = 0.0
    max90th_ms: float = 0.0

@dataclass
class FabanSequence:
    name: str
    mix: float
    operations: list = field(default_factory=list)

@dataclass
class Constant:
    name: str
    value: str
    type: str
    source_file: str

@dataclass
class Entity:
    class_name: str
    table_name: str
    source_file: str

# ── Regex patterns ────────────────────────────────────────────────────────────

RE_CLASS        = re.compile(r'(?:class|interface)\s+(\w+)')
RE_PATH         = re.compile(r'@Path\s*\(\s*"([^"]+)"\s*\)')
RE_HTTP_VERB    = re.compile(r'@(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\b')
RE_METHOD_DEF   = re.compile(r'(?:public|protected|private)?\s+\S+\s+(\w+)\s*\(')
RE_BENCHMARK_OP = re.compile(r'@BenchmarkOperation\s*\(\s*name\s*=\s*"([^"]+)"')
RE_SEQUENCE_MIX = re.compile(r'@StatefulSequenceMix\s*\(([^)]+(?:\([^)]*\)[^)]*)*)\)')
RE_DOUBLE_CONST = re.compile(r'double\s+(\w+)\s*=\s*([0-9.e+-]+|1\s*-\s*[\w.]+)')
RE_INT_CONST    = re.compile(r'int\s+(\w+)\s*=\s*([0-9]+)')
RE_STRING_CONST = re.compile(r'String\s+(\w+)\s*=\s*"([^"]+)"')
RE_ENTITY       = re.compile(r'@Entity\b')
RE_TABLE        = re.compile(r'@Table\s*\(\s*name\s*=\s*"([^"]+)"')
RE_PRODUCES     = re.compile(r'@Produces\s*\(\s*"([^"]+)"')
RE_CONSUMES     = re.compile(r'@Consumes\s*\(\s*"([^"]+)"')

# ── Scanner ──────────────────────────────────────────────────────────────────

class JavaSourceScanner:

    def __init__(self, root: Path, adapter: str = "faban"):
        self.root = root
        self.adapter = adapter
        self.endpoints: list[Endpoint] = []
        self.faban_operations: list[FabanOperation] = []
        self.constants: list[Constant] = []
        self.entities: list[Entity] = []
        self.sequences: list[FabanSequence] = []
        self._errors: list[str] = []

    def scan(self):
        java_files = list(self.root.rglob("*.java"))
        if not java_files:
            self._errors.append(f"No .java files found under {self.root}")
            return

        for f in java_files:
            try:
                self._scan_file(f)
            except Exception as e:
                self._errors.append(f"{f}: {e}")

        self._resolve_faban_mix()

    def _scan_file(self, path: Path):
        src = path.read_text(encoding="utf-8", errors="replace")
        rel = str(path.relative_to(self.root))

        # Class name
        m = RE_CLASS.search(src)
        class_name = m.group(1) if m else path.stem

        # Class-level @Path
        class_path = ""
        m = RE_PATH.search(src[:src.find("{")])
        if m:
            class_path = m.group(1)

        # JPA entity
        if RE_ENTITY.search(src):
            tbl_m = RE_TABLE.search(src)
            table_name = tbl_m.group(1) if tbl_m else class_name.lower()
            self.entities.append(Entity(class_name, table_name, rel))

        # Constants
        for m in RE_DOUBLE_CONST.finditer(src):
            self.constants.append(Constant(m.group(1), m.group(2).strip(), "double", rel))
        for m in RE_INT_CONST.finditer(src):
            self.constants.append(Constant(m.group(1), m.group(2), "int", rel))
        for m in RE_STRING_CONST.finditer(src):
            name = m.group(1)
            # Only keep constants that look like API/operation names
            if any(kw in name for kw in ("OP_", "ENDPOINT_", "AUDIT_", "CIPHER", "NAME", "UNIT")):
                self.constants.append(Constant(name, m.group(2), "String", rel))

        # JAX-RS endpoints: split into method blocks
        self._scan_jaxrs(src, class_name, class_path, rel)

        # Faban operations
        self._scan_faban_ops(src, class_name, rel)

        # Faban sequence mix
        m = RE_SEQUENCE_MIX.search(src)
        if m:
            self._parse_sequence_mix(m.group(1), class_name)

    def _scan_jaxrs(self, src: str, class_name: str, class_path: str, rel: str):
        # Find method-level annotations by scanning blocks between method signatures
        lines = src.splitlines()
        pending_verbs: list[str] = []
        pending_path = class_path
        pending_produces = ""
        pending_consumes = ""

        for line in lines:
            stripped = line.strip()
            vm = RE_HTTP_VERB.search(stripped)
            pm = RE_PATH.search(stripped)
            prod_m = RE_PRODUCES.search(stripped)
            cons_m = RE_CONSUMES.search(stripped)
            method_m = RE_METHOD_DEF.search(stripped)

            if vm:
                pending_verbs.append(vm.group(1))
            if pm and not class_path:  # method-level path when no class path
                pending_path = pm.group(1)
            elif pm and class_path:
                pending_path = class_path.rstrip("/") + "/" + pm.group(1).lstrip("/")
            if prod_m:
                pending_produces = prod_m.group(1)
            if cons_m:
                pending_consumes = cons_m.group(1)

            if method_m and pending_verbs:
                for verb in pending_verbs:
                    self.endpoints.append(Endpoint(
                        method=verb,
                        path=pending_path or "/",
                        java_class=class_name,
                        java_method=method_m.group(1),
                        produces=pending_produces,
                        consumes=pending_consumes,
                    ))
                pending_verbs = []
                pending_produces = ""
                pending_consumes = ""
                pending_path = class_path  # reset to class path

    def _scan_faban_ops(self, src: str, class_name: str, rel: str):
        for m in RE_BENCHMARK_OP.finditer(src):
            op_name = m.group(1)
            # Find the next method after this annotation
            after = src[m.end():]
            method_m = RE_METHOD_DEF.search(after[:500])
            java_method = method_m.group(1) if method_m else "?"
            self.faban_operations.append(FabanOperation(
                name=op_name,
                java_method=java_method,
                java_class=class_name,
            ))

    def _parse_sequence_mix(self, mix_body: str, class_name: str):
        # Extract mix double[] and name String[] arrays from the annotation
        mix_arr_m = re.search(r'mix\s*=\s*\{([^}]+)\}', mix_body)
        names_arr_m = re.search(r'sequenceNames\s*=\s*\{([^}]+)\}', mix_body)

        if not mix_arr_m:
            return

        mix_vals = [v.strip().rstrip("f") for v in mix_arr_m.group(1).split(",")]
        seq_names = []
        if names_arr_m:
            seq_names = [v.strip().strip('"') for v in names_arr_m.group(1).split(",")]

        for i, mv in enumerate(mix_vals):
            try:
                pct = float(mv)
            except ValueError:
                pct = 0.0
            name = seq_names[i] if i < len(seq_names) else f"Sequence_{i+1}"
            self.sequences.append(FabanSequence(name=name, mix=pct))

    def _resolve_faban_mix(self):
        """Match constants named *_SEQUENCE_* to their sequence names."""
        seq_consts = {c.name: c.value for c in self.constants if "SEQUENCE" in c.name}

        # Build map name → mix from constants
        name_to_mix: dict[str, float] = {}
        for const_name, const_val in seq_consts.items():
            try:
                name_to_mix[const_name] = float(const_val)
            except ValueError:
                pass

        # If sequences were parsed from annotation, mix values are already set
        # Otherwise, try to find sequences from constants
        if not self.sequences and name_to_mix:
            for cname, cval in name_to_mix.items():
                label = cname.replace("INSURANCE_SEQUENCE_", "").replace("_", " ").title()
                self.sequences.append(FabanSequence(name=label, mix=cval))

        # Resolve Faban op max90th from SLA constants
        sla_const = next((c for c in self.constants if "MAX90TH" in c.name), None)
        if sla_const:
            try:
                sla_ms = float(sla_const.value) * 1000  # seconds → ms
                for op in self.faban_operations:
                    op.max90th_ms = sla_ms
            except ValueError:
                pass

    def to_dict(self) -> dict:
        return {
            "endpoints": [asdict(e) for e in self.endpoints],
            "faban_operations": [asdict(o) for o in self.faban_operations],
            "faban_sequences": [asdict(s) for s in self.sequences],
            "constants": [asdict(c) for c in self.constants],
            "entities": [asdict(e) for e in self.entities],
            "scan_errors": self._errors,
            "summary": {
                "endpoint_count": len(self.endpoints),
                "faban_operation_count": len(self.faban_operations),
                "faban_sequence_count": len(self.sequences),
                "entity_count": len(self.entities),
                "constant_count": len(self.constants),
            },
        }


# ── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Java source code performance metadata scanner")
    parser.add_argument("source_root", help="Root directory of the Java source tree")
    parser.add_argument("--adapter", default="faban", choices=["faban", "javaee", "springboot"],
                        help="Framework adapter (default: faban)")
    parser.add_argument("--indent", type=int, default=2, help="JSON indent (0 = compact)")
    args = parser.parse_args()

    root = Path(args.source_root)
    if not root.is_dir():
        print(json.dumps({"error": f"Not a directory: {root}"}), file=sys.stderr)
        sys.exit(1)

    scanner = JavaSourceScanner(root, args.adapter)
    scanner.scan()
    indent = args.indent if args.indent > 0 else None
    print(json.dumps(scanner.to_dict(), indent=indent, default=str))


if __name__ == "__main__":
    main()
