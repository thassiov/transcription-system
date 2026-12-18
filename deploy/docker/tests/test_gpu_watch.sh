#!/usr/bin/env bash
# Tests for deploy/docker/gpu-watch.sh with stand-ins for nvidia-smi, docker and curl.
# Each stand-in reads its answer from files in $STUB, so a test sets the scene, runs a few loops and looks at what was logged and restarted.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
SCRIPT=$HERE/gpu-watch.sh
fail=0

setup() {
  STUB=$(mktemp -d); export STUB
  mkdir -p "$STUB/bin"
  echo ok > "$STUB/local"; echo ok > "$STUB/target"; echo old > "$STUB/age"; echo true > "$STUB/running"; : > "$STUB/restarts"; : > "$STUB/curl"
  echo 0 > "$STUB/util"; echo 300 > "$STUB/mem"; echo '{"models":["silero_vad_v5"]}' > "$STUB/ps"; echo 201 > "$STUB/load"; : > "$STUB/posts"; rm -f "$STUB/ps_fail"
  cat > "$STUB/bin/nvidia-smi" <<'S'
#!/usr/bin/env bash
case "$*" in
  *nounits*) echo "$(cat "$STUB/util"), $(cat "$STUB/mem")";;
  -L) [ "$(cat "$STUB/local")" = ok ] && { echo "GPU 0: Test"; exit 0; } || { echo "Failed to initialize NVML"; exit 255; };;
  *) echo "10 %, 1000 MiB, 4096 MiB, 20.00 W, 50, P8";;
esac
S
  cat > "$STUB/bin/docker" <<'S'
#!/usr/bin/env bash
case "$1" in
  inspect) if [ "$(cat "$STUB/age")" = new ]; then echo "$(cat "$STUB/running") $(date -u +%FT%TZ)"; else echo "$(cat "$STUB/running") 2020-01-01T00:00:00Z"; fi;;
  exec)
    if [ "$3" = curl ]; then
      case "$*" in
        *"-X POST"*) echo "$*" >> "$STUB/posts"; l=$(cat "$STUB/load"); [ "$l" = hang ] && exit 28; printf '%s' "$l"; exit 0;;
        *) [ -f "$STUB/ps_fail" ] && exit 28; cat "$STUB/ps"; exit 0;;
      esac
    fi
    [ "$(cat "$STUB/target")" = ok ] && exit 0 || exit 255;;
  restart) echo "$2" >> "$STUB/restarts"; exit 0;;
esac
S
  cat > "$STUB/bin/curl" <<'S'
#!/usr/bin/env bash
echo "$*" >> "$STUB/curl"
S
  chmod +x "$STUB"/bin/*
}

run() { # extra env assignments...; prints the log
  env PATH="$STUB/bin:$PATH" INTERVAL=0 LOOPS=${LOOPS:-6} HEARTBEAT=99999 WORK_RETRY_DELAY=0 ALIVE_FILE="$STUB/alive" "$@" bash "$SCRIPT"
}

check() { # name, condition result (0 = pass)
  if [ "$2" -eq 0 ]; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi
}
restarts() { wc -l < "$STUB/restarts" | tr -d ' '; }

setup
out=$(run)
check "healthy: no restart" "$([ "$(restarts)" = 0 ]; echo $?)"
check "healthy: says started and one state line" "$([ "$(echo "$out" | grep -c 'state local=ok target=ok')" = 1 ] && echo "$out" | grep -q 'gpu-watch started'; echo $?)"
check "healthy: metrics are in the log" "$(echo "$out" | grep -q 'pstate=10%,1000MiB,4096MiB,20.00W,50,P8'; echo $?)"
check "healthy: alive file touched" "$([ -f "$STUB/alive" ]; echo $?)"

setup; echo fail > "$STUB/target"
out=$(run FAILS=3 COOLDOWN=600)
check "target fails: restarts it exactly once (cooldown)" "$([ "$(restarts)" = 1 ] && grep -q '^speaches$' "$STUB/restarts"; echo $?)"
check "target fails: warns about the state and the restart" "$(echo "$out" | grep -q 'level=warn state local=ok target=fail'; echo $?)"
check "target fails: logs the restart" "$(echo "$out" | grep -q 'restarting speaches: GPU probe failed 3 times'; echo $?)"

setup; echo fail > "$STUB/target"
out=$(run FAILS=2 COOLDOWN=0 MAX_HEALS=2 LOOPS=20)
check "restart loop is capped at MAX_HEALS" "$([ "$(restarts)" = 2 ]; echo $?)"
check "restart cap is reported as an error" "$(echo "$out" | grep -q 'level=error not restarting speaches: already restarted 2 times'; echo $?)"

setup; echo fail > "$STUB/target"; echo new > "$STUB/age"
out=$(run MIN_UPTIME=120)
check "target just started: not probed, not restarted" "$([ "$(restarts)" = 0 ]; echo $?)"
check "target just started: state says starting" "$(echo "$out" | grep -q 'target=starting'; echo $?)"

setup; echo false > "$STUB/running"
out=$(run)
check "target not running: no restart (someone stopped it)" "$([ "$(restarts)" = 0 ] && echo "$out" | grep -q 'target=down'; echo $?)"

setup; echo fail > "$STUB/local"
out=$(run)
check "only the local probe fails: no restart, but a warning" "$([ "$(restarts)" = 0 ] && echo "$out" | grep -q 'level=warn state local=fail target=ok'; echo $?)"

setup; echo fail > "$STUB/target"
out=$(run LOKI_URL=http://loki.test/push)
check "loki: lines are pushed with job=gpu-watch" "$(grep -q '"job":"gpu-watch"' "$STUB/curl" && grep -q 'http://loki.test/push' "$STUB/curl"; echo $?)"
check "loki: warn level label present" "$(grep -q '"level":"warn"' "$STUB/curl"; echo $?)"

setup; echo ok > "$STUB/target"
out=$(run LOKI_URL=)
check "no loki url: nothing pushed" "$([ ! -s "$STUB/curl" ]; echo $?)"

setup; echo fail > "$STUB/target"; echo fail > "$STUB/local"
run FAILS=2 LOOPS=4 >/dev/null
check "both probes fail: still restarts the target" "$([ "$(restarts)" = 1 ]; echo $?)"


posts() { wc -l < "$STUB/posts" | tr -d ' '; }

# --- model load probe
setup
out=$(run WORK_INTERVAL=0 LOOPS=3)
check "load probe: idle GPU, model not loaded: asks for the load" "$([ "$(posts)" -ge 1 ] && grep -q 'api/ps/Systran/faster-whisper-small' "$STUB/posts"; echo $?)"
check "load probe: success is logged with the answer and time" "$(echo "$out" | grep -q 'model load probe ok: model load answered 201 in'; echo $?)"
check "load probe: success restarts nothing" "$([ "$(restarts)" = 0 ]; echo $?)"

setup; echo 409 > "$STUB/load"
out=$(run WORK_INTERVAL=0 LOOPS=2)
check "load probe: 409 (loaded in between) counts as ok" "$([ "$(restarts)" = 0 ] && echo "$out" | grep -q 'model load probe ok'; echo $?)"

setup; echo '{"models":["Systran/faster-whisper-small","silero_vad_v5"]}' > "$STUB/ps"
out=$(run WORK_INTERVAL=0 LOOPS=3)
check "load probe: model already loaded: skipped, nothing posted" "$([ "$(posts)" = 0 ] && echo "$out" | grep -q 'model load probe skipped: model already loaded'; echo $?)"

setup; echo 60 > "$STUB/util"
out=$(run WORK_INTERVAL=0 LOOPS=3)
check "load probe: GPU busy: skipped, nothing posted" "$([ "$(posts)" = 0 ] && echo "$out" | grep -q 'skipped: gpu busy util=60%'; echo $?)"

setup; echo 3700 > "$STUB/mem"
out=$(run WORK_INTERVAL=0 LOOPS=3)
check "load probe: video memory in use: skipped, nothing posted" "$([ "$(posts)" = 0 ] && echo "$out" | grep -q 'skipped: gpu busy'; echo $?)"

setup; echo hang > "$STUB/load"
out=$(run WORK_INTERVAL=99999 LOOPS=4 COOLDOWN=600)
check "load probe: a hang is confirmed with a second try, then Speaches is restarted once" "$([ "$(restarts)" = 1 ] && [ "$(posts)" = 2 ] && echo "$out" | grep -q 'model load probe failed twice'; echo $?)"
check "load probe: the restart reason names the model load" "$(echo "$out" | grep -q 'restarting speaches: model load probe failed twice'; echo $?)"

setup; touch "$STUB/ps_fail"
out=$(run WORK_INTERVAL=99999 LOOPS=4)
check "load probe: no answer from /api/ps: confirmed, then restarted" "$([ "$(restarts)" = 1 ] && echo "$out" | grep -q 'GET /api/ps gave no answer'; echo $?)"

setup; echo 500 > "$STUB/load"
out=$(run WORK_INTERVAL=99999 LOOPS=4)
check "load probe: an error status counts as a failure" "$([ "$(restarts)" = 1 ] && echo "$out" | grep -q 'gave 500'; echo $?)"

setup; echo hang > "$STUB/load"
out=$(run WORK_INTERVAL=0 LOOPS=30 COOLDOWN=0 MAX_HEALS=2)
check "load probe: restarts share the MAX_HEALS cap" "$([ "$(restarts)" = 2 ] && echo "$out" | grep -q 'level=error not restarting speaches'; echo $?)"

setup; echo hang > "$STUB/load"; echo new > "$STUB/age"
out=$(run WORK_INTERVAL=0 LOOPS=4)
check "load probe: target starting: not probed" "$([ "$(posts)" = 0 ] && [ "$(restarts)" = 0 ]; echo $?)"

setup; echo hang > "$STUB/load"
out=$(run WORK_PROBE=0 WORK_INTERVAL=0 LOOPS=4)
check "load probe: switched off with WORK_PROBE=0" "$([ "$(posts)" = 0 ] && [ "$(restarts)" = 0 ]; echo $?)"

setup; echo hang > "$STUB/load"
out=$(run WORK_INTERVAL=99999 LOOPS=6)
check "load probe: runs once per interval, not every pass" "$([ "$(posts)" = 2 ]; echo $?)"

[ "$fail" = 0 ] && echo "all passed" || { echo "SOME FAILED"; exit 1; }
