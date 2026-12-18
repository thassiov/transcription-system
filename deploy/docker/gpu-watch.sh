#!/usr/bin/env bash
# gpu-watch: notices when the GPU stops working inside the Speaches container, says so, and restarts Speaches.
#
# Background: on 2026-12-14 and again on 2026-12-17 the GPU became unreachable inside the long-running Speaches container
# ("Failed to initialize NVML: GPU access blocked by the operating system"). The host and brand-new containers still saw the GPU,
# nothing was logged on Windows, and jobs stalled until someone restarted the container. The cause is not known yet.
#
# Every INTERVAL seconds this script runs two probes:
#   local   nvidia-smi -L in this container (a fresh process, but in a container that has been up a long time)
#   target  nvidia-smi -L inside the Speaches container (docker exec)
# It logs every change of state and a heartbeat with GPU load, memory, power and performance state, to stdout and to Loki
# ({job="gpu-watch"} in Grafana). When the target probe fails FAILS times in a row it restarts the target, at most MAX_HEALS
# times per HEAL_WINDOW seconds and not twice within COOLDOWN seconds, so a broken GPU does not cause a restart loop.
#
# A third probe, the model load probe, looks for a different fault. On 2026-12-18 Speaches hung while loading the Whisper model
# ("Loading model Systran/faster-whisper-small", then nothing for ten minutes) while nvidia-smi and CUDA worked, so the two probes
# above saw a healthy GPU. Every WORK_INTERVAL seconds the watcher asks Speaches to load the Whisper model (POST /api/ps/<model>,
# which answers 201 in about 2 seconds when it works, and 409 when the model is already loaded). No answer within WORK_TIMEOUT
# seconds, twice in a row, counts as a hang and restarts the target through the same limits. The probe is skipped while the model
# is loaded already, while the GPU is busy (a job is running; loading would take video memory from it), and while the target is
# starting. Set WORK_PROBE=0 to turn it off.
#
# Settings come from the environment; the defaults are the production values. LOOPS=0 means run forever (tests set a number).
set -u

TARGET=${TARGET:-speaches}
INTERVAL=${INTERVAL:-10}
FAILS=${FAILS:-3}
COOLDOWN=${COOLDOWN:-600}
MAX_HEALS=${MAX_HEALS:-3}
HEAL_WINDOW=${HEAL_WINDOW:-3600}
HEARTBEAT=${HEARTBEAT:-300}
MIN_UPTIME=${MIN_UPTIME:-120}
LOKI_URL=${LOKI_URL:-}
HOST_LABEL=${HOST_LABEL:-windows-pc}
LOOPS=${LOOPS:-0}
WORK_PROBE=${WORK_PROBE:-1}
WORK_INTERVAL=${WORK_INTERVAL:-600}
WORK_TIMEOUT=${WORK_TIMEOUT:-60}
WORK_RETRY_DELAY=${WORK_RETRY_DELAY:-5}
WORK_MODEL=${WORK_MODEL:-Systran/faster-whisper-small}
BUSY_UTIL=${BUSY_UTIL:-10}
BUSY_MEM=${BUSY_MEM:-1500}
ALIVE_FILE=${ALIVE_FILE:-/tmp/gpu-watch-alive}

log() { # level, message (no double quotes or backslashes in messages: they go into JSON as they are)
  local level=$1 msg=${2//\"/\'}
  echo "$(date -u +%FT%TZ) level=$level $msg"
  if [ -n "$LOKI_URL" ]; then
    curl -s -m5 -o /dev/null -H 'Content-Type: application/json' \
      -d "{\"streams\":[{\"stream\":{\"job\":\"gpu-watch\",\"host\":\"$HOST_LABEL\",\"level\":\"$level\"},\"values\":[[\"$(date +%s)000000000\",\"$msg\"]]}]}" \
      "$LOKI_URL" || true
  fi
}

metrics() {
  nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total,power.draw,temperature.gpu,pstate --format=csv,noheader 2>&1 | head -1 | tr -d ' ' \
    | sed 's/^/gpu_util,mem_used,mem_total,power,temp,pstate=/'
}

# Seconds since the target started, or -1 when it is not running.
target_uptime() {
  local info running started
  info=$(docker inspect -f '{{.State.Running}} {{.State.StartedAt}}' "$TARGET" 2>/dev/null) || { echo -1; return; }
  running=${info%% *}; started=${info#* }
  [ "$running" = true ] || { echo -1; return; }
  echo $(( $(date +%s) - $(date -d "$started" +%s 2>/dev/null || echo 0) ))
}

probe_local() { nvidia-smi -L >/dev/null 2>&1; }
probe_target() { docker exec "$TARGET" nvidia-smi -L >/dev/null 2>&1; }

# The model load probe. Sets WORK_RESULT to ok, skip or fail, and WORK_NOTE to the reason or the time taken.
work_probe() {
  WORK_RESULT=skip; WORK_NOTE=""
  local q util mem ps code t0 secs
  q=$(nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
  util=${q%%,*}; mem=${q#*,}
  if [[ "$util" =~ ^[0-9]+$ && "$mem" =~ ^[0-9]+$ ]] && { [ "$util" -ge "$BUSY_UTIL" ] || [ "$mem" -ge "$BUSY_MEM" ]; }; then
    WORK_NOTE="gpu busy util=${util}% mem=${mem}MiB"; return
  fi
  ps=$(docker exec "$TARGET" curl -s -m 10 http://localhost:8000/api/ps 2>/dev/null) \
    || { WORK_RESULT=fail; WORK_NOTE="GET /api/ps gave no answer in 10s"; return; }
  case "$ps" in *"$WORK_MODEL"*) WORK_NOTE="model already loaded"; return;; esac
  t0=$(date +%s)
  code=$(docker exec "$TARGET" curl -s -m "$WORK_TIMEOUT" -o /dev/null -w '%{http_code}' -X POST "http://localhost:8000/api/ps/$WORK_MODEL" 2>/dev/null) || code=none
  secs=$(( $(date +%s) - t0 ))
  case "$code" in
    201|409) WORK_RESULT=ok; WORK_NOTE="model load answered $code in ${secs}s";;
    *)       WORK_RESULT=fail; WORK_NOTE="POST /api/ps/$WORK_MODEL gave ${code} after ${secs}s";;
  esac
}

# Restart the target, within the limits. $1 is the reason. Uses and updates heals, last_heal, given_up_at; sets restarted=1 when it restarts.
try_heal() {
  local now count t recent
  now=$(date +%s); restarted=0
  recent=(); for t in "${heals[@]:-}"; do [ -n "$t" ] && [ $((now - t)) -lt "$HEAL_WINDOW" ] && recent+=("$t"); done
  heals=("${recent[@]:-}")
  count=0; for t in "${heals[@]:-}"; do [ -n "$t" ] && count=$((count + 1)); done
  restarts_in_window=$count

  if [ "$count" -ge "$MAX_HEALS" ]; then
    if [ $((now - given_up_at)) -ge "$COOLDOWN" ]; then
      log error "not restarting $TARGET: already restarted $count times in the last ${HEAL_WINDOW}s; needs a person ($1)"
      given_up_at=$now
    fi
  elif [ $((now - last_heal)) -lt "$COOLDOWN" ]; then
    :  # restarted a short while ago; give it time
  else
    log warn "restarting $TARGET: $1 $(metrics)"
    if docker restart "$TARGET" >/dev/null 2>&1; then log info "restarted $TARGET"; else log error "docker restart $TARGET failed"; fi
    heals+=("$now"); last_heal=$now; restarted=1
  fi
}

heals=()          # epoch seconds of the restarts this script made
last_heal=0
streak=0
prev_state=""
last_beat=0
given_up_at=0
last_work=0
restarts_in_window=0
restarted=0
work_summary=none

log info "gpu-watch started target=$TARGET interval=${INTERVAL}s fails=$FAILS cooldown=${COOLDOWN}s max_heals=$MAX_HEALS/${HEAL_WINDOW}s work_probe=$WORK_PROBE/${WORK_INTERVAL}s $(metrics)"

n=0
while :; do
  now=$(date +%s)

  local_state=ok; probe_local || local_state=fail
  up=$(target_uptime)
  if [ "$up" -lt 0 ]; then target_state=down
  elif [ "$up" -lt "$MIN_UPTIME" ]; then target_state=starting
  else target_state=ok; probe_target || target_state=fail
  fi

  state="local=$local_state target=$target_state"
  if [ "$state" != "$prev_state" ]; then
    level=info; case "$state" in *fail*) level=warn;; esac
    log "$level" "state $state (was ${prev_state:-none}) target_uptime=${up}s $(metrics)"
    prev_state=$state
  fi

  if [ "$target_state" = fail ]; then streak=$((streak + 1)); else streak=0; fi

  if [ "$streak" -ge "$FAILS" ]; then
    try_heal "GPU probe failed $streak times in a row (local=$local_state)"
    [ "$restarted" = 1 ] && streak=0
  fi

  if [ "$WORK_PROBE" = 1 ] && [ "$target_state" = ok ] && [ $((now - last_work)) -ge "$WORK_INTERVAL" ]; then
    work_probe
    if [ "$WORK_RESULT" = fail ]; then
      log warn "model load probe failed: $WORK_NOTE; trying once more in ${WORK_RETRY_DELAY}s"
      sleep "$WORK_RETRY_DELAY"
      work_probe
    fi
    work_summary="$WORK_RESULT ($WORK_NOTE)"
    case "$WORK_RESULT" in
      ok)   log info "model load probe ok: $WORK_NOTE";;
      skip) log info "model load probe skipped: $WORK_NOTE";;
      fail) log warn "model load probe failed twice: $WORK_NOTE"
            try_heal "model load probe failed twice ($WORK_NOTE)";;
    esac
    last_work=$(date +%s)
  fi

  if [ $((now - last_beat)) -ge "$HEARTBEAT" ]; then
    log info "heartbeat $state target_uptime=${up}s restarts_in_window=$restarts_in_window last_work_probe=\"$work_summary\" $(metrics)"
    last_beat=$now
  fi

  touch "$ALIVE_FILE" 2>/dev/null || true
  n=$((n + 1)); [ "$LOOPS" -gt 0 ] && [ "$n" -ge "$LOOPS" ] && break
  sleep "$INTERVAL"
done
