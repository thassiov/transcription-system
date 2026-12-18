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

heals=()          # epoch seconds of the restarts this script made
last_heal=0
streak=0
prev_state=""
last_beat=0
given_up_at=0

log info "gpu-watch started target=$TARGET interval=${INTERVAL}s fails=$FAILS cooldown=${COOLDOWN}s max_heals=$MAX_HEALS/${HEAL_WINDOW}s $(metrics)"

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
    # forget restarts that are older than the window
    recent=(); for t in "${heals[@]:-}"; do [ -n "$t" ] && [ $((now - t)) -lt "$HEAL_WINDOW" ] && recent+=("$t"); done
    heals=("${recent[@]:-}")
    count=0; for t in "${heals[@]:-}"; do [ -n "$t" ] && count=$((count + 1)); done

    if [ "$count" -ge "$MAX_HEALS" ]; then
      if [ $((now - given_up_at)) -ge "$COOLDOWN" ]; then
        log error "not restarting $TARGET: already restarted $count times in the last ${HEAL_WINDOW}s; the GPU needs a person (local=$local_state)"
        given_up_at=$now
      fi
    elif [ $((now - last_heal)) -lt "$COOLDOWN" ]; then
      :  # restarted a short while ago; give it time
    else
      log warn "restarting $TARGET: GPU probe failed $streak times in a row (local=$local_state) $(metrics)"
      if docker restart "$TARGET" >/dev/null 2>&1; then log info "restarted $TARGET"; else log error "docker restart $TARGET failed"; fi
      heals+=("$now"); last_heal=$now; streak=0
    fi
  fi

  if [ $((now - last_beat)) -ge "$HEARTBEAT" ]; then
    log info "heartbeat $state target_uptime=${up}s restarts_in_window=${count:-0} $(metrics)"
    last_beat=$now
  fi

  touch "$ALIVE_FILE" 2>/dev/null || true
  n=$((n + 1)); [ "$LOOPS" -gt 0 ] && [ "$n" -ge "$LOOPS" ] && break
  sleep "$INTERVAL"
done
