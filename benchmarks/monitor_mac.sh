#!/bin/bash
# =============================================================================
# Monitorização no Mac durante uma série (correr num segundo terminal).
#
#   ./monitor_mac.sh <série>      ex.: ./monitor_mac.sh rq2_latency
#
# Encontra os serviços pela porta (8080 = stub, 8081 = agregador) e escreve em
# results/<série>/:
#   mac_monitor_<data>.csv     a cada 1 s: CPU (%), RSS (KB) e threads do SO
#   jstat_<serviço>_<data>.csv a cada 1 s: heap (KB) e recolhas de lixo (jstat -gc)
# Impede o Mac de entrar em repouso. Ctrl+C pára tudo.
# =============================================================================
set -u
SERIES="${1:-}"
[ -n "$SERIES" ] || { echo "Uso: ./monitor_mac.sh <série>   (ex.: rq1, rq2_latency, rq2_cpu, rq2_calls)"; exit 1; }
cd "$(dirname "$0")"
export LC_ALL=C   # ponto decimal no %cpu (o locale pt usa vírgula e parte o CSV)

OUT_DIR="results/$SERIES"
mkdir -p "$OUT_DIR"
TS="$(date -u +%Y%m%d_%H%M%S)"
OUT="$OUT_DIR/mac_monitor_$TS.csv"

pid_on_port() { lsof -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null | head -1; }
STUB_PID="$(pid_on_port 8080)"
AGG_PID="$(pid_on_port 8081)"
[ -n "$STUB_PID" ] && [ -n "$AGG_PID" ] || { echo "[ERRO] Stub (8080) e/ou agregador (8081) não estão a correr. Corre primeiro ./start_services.sh"; exit 1; }

# jstat do mesmo JDK que corre o serviço (fallback: o do PATH).
JAVA_BIN="$(ps -o comm= -p "$AGG_PID" | sed 's/^ *//')"
JSTAT="$(dirname "$JAVA_BIN")/jstat"
[ -x "$JSTAT" ] || JSTAT="${JAVA_HOME:+$JAVA_HOME/bin/jstat}"
[ -n "$JSTAT" ] && [ -x "$JSTAT" ] || JSTAT="$(/usr/libexec/java_home -v 21+ 2>/dev/null)/bin/jstat"
[ -x "$JSTAT" ] || JSTAT="$(command -v jstat || true)"

BG_PIDS=""
cleanup() {
    # Mata também os filhos (o jstat corre dentro de um subshell; matar só o
    # subshell deixava o jstat órfão a escrever no ficheiro).
    for p in $BG_PIDS; do pkill -P "$p" 2>/dev/null; kill "$p" 2>/dev/null; done
    echo
    echo "[MONITOR] Parado. Ficheiros em $OUT_DIR/"
    exit 0
}
trap cleanup INT TERM

caffeinate -dims -w $$ &
BG_PIDS="$BG_PIDS $!"

# jstat -gc: uma única ligação a cada JVM, uma linha por segundo; prefixa a hora UTC.
start_jstat() {   # $1 = nome do serviço, $2 = PID
    local file="$OUT_DIR/jstat_$1_$TS.csv"
    (
        # -J-Duser.language/country: ponto decimal (o locale pt do Java usa vírgula).
        "$JSTAT" -J-Duser.language=en -J-Duser.country=US -gc "$2" 1000 | while read -r line; do
            case "$line" in
                S0C*) echo "timestamp_utc,$(echo "$line" | tr -s ' ' ',')" ;;
                *)    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ),$(echo "$line" | tr -s ' ' ',')" ;;
            esac
        done
    ) > "$file" &
    BG_PIDS="$BG_PIDS $!"
}
if [ -n "$JSTAT" ]; then
    start_jstat aggregate "$AGG_PID"
    start_jstat stub "$STUB_PID"
else
    echo "[AVISO] jstat não encontrado: o heap e o GC não vão ser registados."
fi

echo "timestamp_utc,service,pid,rss_kb,cpu_percent,threads" > "$OUT"
echo "[MONITOR] Série '$SERIES' | agregador PID $AGG_PID | stub PID $STUB_PID"
echo "[MONITOR] A registar em $OUT_DIR/ (Ctrl+C para parar)"

while true; do
    ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    for entry in "aggregate:$AGG_PID" "stub:$STUB_PID"; do
        svc="${entry%%:*}"; pid="${entry##*:}"
        stats="$(ps -o rss=,%cpu= -p "$pid" 2>/dev/null)"
        if [ -z "$stats" ]; then
            echo "[AVISO] $svc (PID $pid) já não está a correr."
            continue
        fi
        rss="$(echo "$stats" | awk '{print $1}')"
        cpu="$(echo "$stats" | awk '{print $2}')"
        threads="$(( $(ps -M -p "$pid" 2>/dev/null | wc -l) - 1 ))"
        echo "$ts,$svc,$pid,$rss,$cpu,$threads" >> "$OUT"
    done
    sleep 1
done
