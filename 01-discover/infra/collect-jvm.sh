#!/usr/bin/env bash
# Collect JVM version and runtime options from a running Java process.
# Usage:  collect-jvm.sh [ssh-target] [process-grep-pattern]
#   ssh-target: user@host or "local"
#   process-grep-pattern: grep pattern to identify the JVM process (default: java)
# Output: JSON to stdout

set -euo pipefail
TARGET="${1:-local}"
PATTERN="${2:-java}"

run() {
    if [ "$TARGET" = "local" ]; then
        bash -c "$1" 2>/dev/null || true
    else
        ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 "$TARGET" "$1" 2>/dev/null || true
    fi
}

# ── JVM binary ──────────────────────────────────────────────────────────────
JAVA_BIN=$(run 'which java 2>/dev/null || echo /usr/bin/java')
JAVA_VERSION_RAW=$(run "\"$JAVA_BIN\" -version 2>&1 | head -3")
JAVA_VERSION=$(echo "$JAVA_VERSION_RAW" | head -1 | sed 's/openjdk version //;s/java version //;s/"//g' | awk '{print $1}')
JAVA_VENDOR=$(echo "$JAVA_VERSION_RAW" | grep -i 'OpenJDK\|GraalVM\|Azul\|Corretto\|Temurin\|IBM' | head -1 | awk '{print $1}')
JAVA_HOME=$(run 'dirname $(dirname $(readlink -f $(which java) 2>/dev/null)) 2>/dev/null || echo unknown')

# ── Running process ──────────────────────────────────────────────────────────
JVM_PID=$(run "pgrep -f '$PATTERN' 2>/dev/null | head -1")

HEAP_MIN="not_set"
HEAP_MAX="not_set"
META_MAX="not_set"
GC_TYPE="default"
JVM_FLAGS=""
JVM_CMDLINE=""

if [ -n "$JVM_PID" ]; then
    JVM_CMDLINE=$(run "tr '\\0' ' ' < /proc/$JVM_PID/cmdline 2>/dev/null")

    # Heap sizes
    HEAP_MIN=$(echo "$JVM_CMDLINE" | grep -oP '(?<=-Xms)\S+' | head -1 || echo "not_set")
    HEAP_MAX=$(echo "$JVM_CMDLINE" | grep -oP '(?<=-Xmx)\S+' | head -1 || echo "not_set")

    # Metaspace / PermGen
    META_MAX=$(echo "$JVM_CMDLINE" | grep -oP '(?<=-XX:MaxMetaspaceSize=)\S+' | head -1 \
               || echo "$JVM_CMDLINE" | grep -oP '(?<=-XX:MaxPermSize=)\S+' | head -1 \
               || echo "not_set")

    # GC
    GC_TYPE=$(echo "$JVM_CMDLINE" | grep -oP '(?<=-XX:\+Use)\w+GC' | head -1 || echo "default")

    # All -XX: and -D flags (sanitised)
    JVM_FLAGS=$(echo "$JVM_CMDLINE" | grep -oP '(-XX:[^ ]+|-D[^ ]+)' | sort -u | tr '\n' ' ' | sed 's/  */ /g;s/ *$//')
fi

# ── GC log location (if configured) ────────────────────────────────────────
GC_LOG=$(echo "$JVM_CMDLINE" | grep -oP '(?<=-Xloggc:)\S+|(?<=loggcpath=)\S+' | head -1 || echo "")

# ── JVM flags from jvm.options / standalone.conf ───────────────────────────
CONF_OPTS=$(run "grep -h 'JAVA_OPTS\|JAVA_VM_ARGUMENTS\|GC_LOG' /opt/wildfly/bin/standalone.conf \
    /opt/jboss/bin/standalone.conf \
    /etc/wildfly/wildfly.conf 2>/dev/null | grep -v '^#' | head -5" || true)

cat <<EOF
{
  "java_version": "$(echo $JAVA_VERSION | xargs)",
  "java_vendor": "$(echo $JAVA_VENDOR | xargs)",
  "java_home": "$(echo $JAVA_HOME | xargs | sed 's/"/\\"/g')",
  "process": {
    "pid": "$(echo $JVM_PID | xargs)",
    "grep_pattern": "$PATTERN"
  },
  "heap": {
    "min": "$(echo $HEAP_MIN | xargs)",
    "max": "$(echo $HEAP_MAX | xargs)"
  },
  "metaspace_max": "$(echo $META_MAX | xargs)",
  "gc": {
    "type": "$(echo $GC_TYPE | xargs)",
    "log_path": "$(echo $GC_LOG | xargs)"
  },
  "jvm_flags": "$(echo $JVM_FLAGS | sed 's/"/\\"/g')",
  "startup_conf_snippet": "$(echo $CONF_OPTS | head -1 | sed 's/"/\\"/g')"
}
EOF
