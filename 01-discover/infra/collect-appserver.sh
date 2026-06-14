#!/usr/bin/env bash
# Collect application server configuration (WildFly / JBoss / Tomcat / Liberty).
# Usage:  collect-appserver.sh [ssh-target] [as-type] [as-home]
#   ssh-target: user@host or "local"
#   as-type:    wildfly | tomcat | liberty | spring-boot
#   as-home:    installation directory
# Output: JSON to stdout

set -euo pipefail
TARGET="${1:-local}"
AS_TYPE="${2:-wildfly}"
AS_HOME="${3:-/opt/wildfly}"

run() {
    if [ "$TARGET" = "local" ]; then
        bash -c "$1" 2>/dev/null || true
    else
        ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 "$TARGET" "$1" 2>/dev/null || true
    fi
}

xpath_val() {
    # Extract first value matching an XPath-like grep pattern from XML
    run "grep -oP '(?<=$1>)[^<]+' $2 2>/dev/null | head -1"
}

attr_val() {
    # Extract attribute value from XML tag
    run "grep -oP '(?<=$1=\")[^\"]+' $2 2>/dev/null | head -1"
}

# ── WildFly / JBoss ──────────────────────────────────────────────────────────
if [ "$AS_TYPE" = "wildfly" ] || [ "$AS_TYPE" = "jboss" ]; then
    STANDALONE="$AS_HOME/standalone/configuration/standalone.xml"

    AS_VERSION=$(run "cat '$AS_HOME/version.txt' 2>/dev/null \
        || grep -oP '(?<=WildFly )[0-9.]+' '$AS_HOME/version.txt' 2>/dev/null \
        || ls '$AS_HOME/modules/system/layers/base/org/jboss/as/version/main/' 2>/dev/null \
        || echo unknown")

    # Datasource pool
    DS_MIN=$(run "grep -oP '(?<=<min-pool-size>)[0-9]+' '$STANDALONE' 2>/dev/null | head -1 || echo unknown")
    DS_MAX=$(run "grep -oP '(?<=<max-pool-size>)[0-9]+' '$STANDALONE' 2>/dev/null | head -1 || echo unknown")
    DS_URL=$(run "grep -oP '(?<=<connection-url>)[^<]+' '$STANDALONE' 2>/dev/null | head -1 || echo unknown")

    # Undertow / IO subsystem
    IO_WORKERS=$(run "grep -oP '(?<=io-threads=\")[0-9]+' '$STANDALONE' 2>/dev/null | head -1 || echo unknown")
    TASK_MAX=$(run "grep -oP '(?<=task-max-threads=\")[0-9]+' '$STANDALONE' 2>/dev/null | head -1 || echo unknown")
    HTTP_LISTENERS=$(run "grep -c '<http-listener ' '$STANDALONE' 2>/dev/null || echo 0")
    HTTPS_LISTENERS=$(run "grep -c '<https-listener ' '$STANDALONE' 2>/dev/null || echo 0")

    # EJB thread pool
    EJB_MAX=$(run "grep -oP '(?<=max-threads value=\")[0-9]+' '$STANDALONE' 2>/dev/null | head -1 || echo unknown")

    # Transaction timeout
    TX_TIMEOUT=$(run "grep -oP '(?<=<default-timeout>)[0-9]+' '$STANDALONE' 2>/dev/null | head -1 || echo 300")

    cat <<EOF
{
  "type": "$AS_TYPE",
  "version": "$(echo $AS_VERSION | xargs | sed 's/"/\\"/g')",
  "home": "$AS_HOME",
  "datasource": {
    "pool_min": "$(echo $DS_MIN | xargs)",
    "pool_max": "$(echo $DS_MAX | xargs)",
    "connection_url": "$(echo $DS_URL | xargs | sed 's/"/\\"/g')"
  },
  "undertow": {
    "io_workers": "$(echo $IO_WORKERS | xargs)",
    "task_max_threads": "$(echo $TASK_MAX | xargs)",
    "http_listeners": $(echo $HTTP_LISTENERS | xargs),
    "https_listeners": $(echo $HTTPS_LISTENERS | xargs)
  },
  "ejb": {
    "thread_pool_max": "$(echo $EJB_MAX | xargs)"
  },
  "transaction": {
    "default_timeout_s": "$(echo $TX_TIMEOUT | xargs)"
  }
}
EOF

# ── Tomcat ───────────────────────────────────────────────────────────────────
elif [ "$AS_TYPE" = "tomcat" ]; then
    SERVER_XML="$AS_HOME/conf/server.xml"
    AS_VERSION=$(run "cat '$AS_HOME/RELEASE-NOTES' 2>/dev/null | grep 'Apache Tomcat' | head -1 || echo unknown")
    MAX_THREADS=$(run "grep -oP '(?<=maxThreads=\")[0-9]+' '$SERVER_XML' 2>/dev/null | head -1 || echo 200")
    MIN_SPARE=$(run "grep -oP '(?<=minSpareThreads=\")[0-9]+' '$SERVER_XML' 2>/dev/null | head -1 || echo 10")
    CONN_TIMEOUT=$(run "grep -oP '(?<=connectionTimeout=\")[0-9]+' '$SERVER_XML' 2>/dev/null | head -1 || echo 20000")
    MAX_CONN=$(run "grep -oP '(?<=maxConnections=\")[0-9]+' '$SERVER_XML' 2>/dev/null | head -1 || echo 10000")

    cat <<EOF
{
  "type": "tomcat",
  "version": "$(echo $AS_VERSION | xargs | sed 's/"/\\"/g')",
  "home": "$AS_HOME",
  "connector": {
    "max_threads": "$(echo $MAX_THREADS | xargs)",
    "min_spare_threads": "$(echo $MIN_SPARE | xargs)",
    "connection_timeout_ms": "$(echo $CONN_TIMEOUT | xargs)",
    "max_connections": "$(echo $MAX_CONN | xargs)"
  }
}
EOF

# ── Spring Boot (embedded) ───────────────────────────────────────────────────
elif [ "$AS_TYPE" = "spring-boot" ]; then
    PROPS="$AS_HOME/application.properties"
    YAML_PROPS="$AS_HOME/application.yml"
    MAX_THREADS=$(run "grep 'server.tomcat.threads.max\|server.undertow.worker-threads' '$PROPS' '$YAML_PROPS' 2>/dev/null | grep -oP '[0-9]+' | head -1 || echo unknown")
    PORT=$(run "grep 'server.port' '$PROPS' '$YAML_PROPS' 2>/dev/null | grep -oP '[0-9]+' | head -1 || echo 8080")

    cat <<EOF
{
  "type": "spring-boot",
  "version": "embedded",
  "home": "$AS_HOME",
  "server": {
    "port": "$(echo $PORT | xargs)",
    "max_threads": "$(echo $MAX_THREADS | xargs)"
  }
}
EOF

else
    echo '{"type": "'"$AS_TYPE"'", "version": "unknown", "home": "'"$AS_HOME"'"}'
fi
