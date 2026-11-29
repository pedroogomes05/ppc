#!/bin/bash
# =============================================================================
# Arranca o stub (porta 8080) e o agregador (porta 8081) com flags da JVM FIXAS.
#
#   ./start_services.sh             compila os dois serviços e arranca-os
#   ./start_services.sh --no-build  arranca com os .jar já compilados
#
# Fica a correr neste terminal. Ctrl+C pára os dois serviços.
# Logs:  logs/stub.log, logs/aggregate.log
# Setup: benchmarks/results/setup/setup_<data>.txt (para a secção de setup do paper)
# =============================================================================
set -u
cd "$(dirname "$0")"
ROOT="$(pwd)"
export LC_ALL=C

# Flags iguais nos dois serviços e em todas as séries (pp1, secção 5.2).
JVM_FLAGS="-Xms1g -Xmx1g -XX:+UseG1GC"
BUILD=1
[ "${1:-}" = "--no-build" ] && BUILD=0

fail() { echo "[ERRO] $*" >&2; exit 1; }

# --- Java 21+ ------------------------------------------------------------------
if [ -z "${JAVA_HOME:-}" ] && [ -x /usr/libexec/java_home ]; then
    JAVA_HOME="$(/usr/libexec/java_home -v 21+ 2>/dev/null || true)"
fi
if [ -n "${JAVA_HOME:-}" ]; then
    export JAVA_HOME
    JAVA="$JAVA_HOME/bin/java"
else
    JAVA="$(command -v java || true)"
fi
[ -n "$JAVA" ] && [ -x "$JAVA" ] || fail "Java não encontrado. Instala um JDK 21+ ou define JAVA_HOME."
JAVA_MAJOR="$("$JAVA" -version 2>&1 | head -1 | sed -E 's/.*version "([0-9]+).*/\1/')"
[ "$JAVA_MAJOR" -ge 21 ] 2>/dev/null || fail "É preciso Java 21+ (encontrado: $("$JAVA" -version 2>&1 | head -1))."

# --- Maven (do PATH ou o que vem com o IntelliJ) -----------------------------
MVN="$(command -v mvn || true)"
if [ -z "$MVN" ]; then
    # Maven que vem com o IntelliJ (a pasta do plugin é "maven-plugin" nas versões
    # recentes e "maven" nas antigas).
    for candidate in "/Applications/IntelliJ IDEA"*.app/Contents/plugins/maven-plugin/lib/maven3/bin/mvn \
                     "/Applications/IntelliJ IDEA"*.app/Contents/plugins/maven/lib/maven3/bin/mvn \
                     "$HOME/Applications/IntelliJ IDEA"*.app/Contents/plugins/maven-plugin/lib/maven3/bin/mvn \
                     "$HOME/Applications/IntelliJ IDEA"*.app/Contents/plugins/maven/lib/maven3/bin/mvn; do
        [ -f "$candidate" ] && MVN="$candidate" && break
    done
fi

# --- Portas livres -------------------------------------------------------------
for port in 8080 8081; do
    if lsof -tiTCP:$port -sTCP:LISTEN >/dev/null 2>&1; then
        fail "A porta $port já está ocupada (PID $(lsof -tiTCP:$port -sTCP:LISTEN | head -1)). Pára o serviço que está a correr (ex.: no IntelliJ) e tenta de novo."
    fi
done

# --- Compilação ------------------------------------------------------------------
if [ $BUILD -eq 1 ]; then
    [ -n "$MVN" ] || fail "Maven não encontrado. Instala-o (brew install maven) ou usa --no-build com os .jar já compilados."
    for svc in stub aggregate; do
        echo "[BUILD] A compilar $svc ..."
        (cd "$svc" && sh "$MVN" -q -DskipTests package) || fail "A compilação de $svc falhou."
    done
fi
STUB_JAR="$(ls stub/target/*.jar 2>/dev/null | grep -v '\.original$' | head -1)"
AGG_JAR="$(ls aggregate/target/*.jar 2>/dev/null | grep -v '\.original$' | head -1)"
[ -n "$STUB_JAR" ] && [ -n "$AGG_JAR" ] || fail "Não encontrei os .jar em stub/target e aggregate/target."

# --- Registo do setup ------------------------------------------------------------
TS="$(date -u +%Y%m%d_%H%M%S)"
SETUP_DIR="benchmarks/results/setup"; mkdir -p "$SETUP_DIR"
SETUP_FILE="$SETUP_DIR/setup_$TS.txt"
{
    echo "== Setup do Mac (serviços) =="
    echo "Data (UTC):        $(date -u '+%Y-%m-%d %H:%M:%S')"
    echo "macOS:             $(sw_vers -productVersion 2>/dev/null) ($(sw_vers -buildVersion 2>/dev/null))"
    echo "Modelo:            $(sysctl -n hw.model 2>/dev/null)"
    echo "CPU:               $(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
    echo "Núcleos:           $(sysctl -n hw.ncpu 2>/dev/null) total; desempenho=$(sysctl -n hw.perflevel0.physicalcpu 2>/dev/null) eficiência=$(sysctl -n hw.perflevel1.physicalcpu 2>/dev/null)"
    echo "RAM:               $(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1073741824 )) GB"
    echo "Java:              $JAVA"
    "$JAVA" -version 2>&1 | sed 's/^/                   /'
    echo "Flags da JVM:      $JVM_FLAGS"
    [ -n "$MVN" ] && echo "Maven:             $(sh "$MVN" -v 2>/dev/null | head -1)"
    echo "Spring Boot:       $(grep -A2 'spring-boot-starter-parent' aggregate/pom.xml | grep -m1 '<version>' | sed -E 's/.*<version>(.*)<\/version>.*/\1/')"
    echo "Git commit:        $(git rev-parse --short HEAD 2>/dev/null) ($(git status --porcelain 2>/dev/null | wc -l | tr -d ' ') ficheiros alterados por commitar)"
    echo "Rede:              $(networksetup -getairportnetwork en0 2>/dev/null | head -1)"
    echo
    echo "== aggregate/application.properties =="; grep -v '^\s*#' aggregate/src/main/resources/application.properties | grep -v '^\s*$'
    echo
    echo "== stub/application.properties ==";      grep -v '^\s*#' stub/src/main/resources/application.properties | grep -v '^\s*$'
} > "$SETUP_FILE"
echo "[SETUP] Registado em $SETUP_FILE"

# --- Arranque ----------------------------------------------------------------------
mkdir -p logs
STUB_PID=""; AGG_PID=""
cleanup() {
    echo
    echo "[STOP] A parar os serviços ..."
    [ -n "$AGG_PID" ]  && kill "$AGG_PID"  2>/dev/null
    [ -n "$STUB_PID" ] && kill "$STUB_PID" 2>/dev/null
    wait 2>/dev/null
    echo "[STOP] Serviços parados."
    exit 0
}
trap cleanup INT TERM

wait_for_port() {   # $1 = porta, $2 = PID
    for _ in $(seq 1 60); do
        lsof -tiTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1 && return 0
        kill -0 "$2" 2>/dev/null || return 1
        sleep 1
    done
    return 1
}

echo "[START] Stub (8080) com: $JVM_FLAGS"
"$JAVA" $JVM_FLAGS -jar "$STUB_JAR" > logs/stub.log 2>&1 &
STUB_PID=$!
wait_for_port 8080 "$STUB_PID" || { echo "[ERRO] O stub não arrancou. Ver logs/stub.log"; cleanup; }

echo "[START] Agregador (8081) com: $JVM_FLAGS"
"$JAVA" $JVM_FLAGS -jar "$AGG_JAR" > logs/aggregate.log 2>&1 &
AGG_PID=$!
wait_for_port 8081 "$AGG_PID" || { echo "[ERRO] O agregador não arrancou. Ver logs/aggregate.log"; cleanup; }

CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://localhost:8081/aggregate/platform)"
[ "$CODE" = "200" ] || echo "[AVISO] Pedido de teste ao agregador devolveu HTTP $CODE (esperado 200). Ver os logs."

IP="$(ipconfig getifaddr en0 2>/dev/null || true)"
echo
echo "============================================================"
echo "  Serviços prontos   stub PID $STUB_PID   agregador PID $AGG_PID"
echo "  IP do Mac (Wi-Fi): ${IP:-desconhecido}  ->  -BaseUrl http://${IP:-IP}:8081"
echo "  Ctrl+C para parar os dois serviços."
echo "============================================================"

# bash 3.2 (macOS) não tem "wait -n": verifica de 2 em 2 s se ambos continuam vivos.
while kill -0 "$AGG_PID" 2>/dev/null && kill -0 "$STUB_PID" 2>/dev/null; do
    sleep 2
done
echo "[AVISO] Um dos serviços terminou sozinho. Ver logs/."
cleanup
