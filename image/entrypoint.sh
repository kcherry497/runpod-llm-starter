#!/usr/bin/env bash
set +xv   # tracing would print the key from PID 1's own stderr (SHELLOPTS=xtrace in the pod env)
set -uo pipefail

log() { printf 'LLMSTARTER %s\n' "$*" >&2; }

write_key_file() {
    local directory candidate filesystem
    for directory in /dev/shm /run; do
        [[ -d "$directory" && -w "$directory" ]] || continue
        # /run is not tmpfs on every host; never fall back to overlay storage.
        if ! filesystem=$(env -u TS_AUTHKEY -u LLMSTARTER_AUTHKEY_FILE -u LLMSTARTER_REEXEC stat -f -c '%T' -- "$directory"); then continue; fi
        [[ "$filesystem" == tmpfs ]] || continue
        # A private runtime file keeps the secret out of argv and image layers.
        if candidate=$(umask 077; env -u TS_AUTHKEY -u LLMSTARTER_AUTHKEY_FILE -u LLMSTARTER_REEXEC mktemp --tmpdir="$directory" --suffix=.llmstarter-auth); then
            if printf '%s' "$TS_AUTHKEY" > "$candidate"; then
                authkey_file="$candidate"
                return 0
            fi
            if ! env -u TS_AUTHKEY rm -f -- "$candidate"; then
                log 'TAILNET_JOIN_FAILED reason=key_write_cleanup_failed'
            fi
        fi
    done
    return 1
}

authkey_file=''
# Our own re-exec always drops TS_AUTHKEY, so a key that is still present means this is the first pass,
# even if the pod environment also sets LLMSTARTER_REEXEC.
if [[ "${LLMSTARTER_REEXEC:-}" != 1 || -n "${TS_AUTHKEY+x}" ]]; then
    # Ignore caller-supplied file paths unless this is our re-exec path.
    unset LLMSTARTER_AUTHKEY_FILE LLMSTARTER_REEXEC
    if [[ -n "${TS_AUTHKEY:-}" ]]; then
        if ! write_key_file; then
            log 'TAILNET_JOIN_FAILED reason=key_file_write_failed'
            authkey_file=''
        fi
        # Replacing PID 1 removes the original secret-bearing environ. This also runs when no key
        # file could be written: the key-based join is skipped, but the key must not linger in PID 1's environ.
        exec /usr/bin/env -u TS_AUTHKEY LLMSTARTER_REEXEC=1 LLMSTARTER_AUTHKEY_FILE="$authkey_file" "$0" "$@"
    fi
else
    authkey_file="${LLMSTARTER_AUTHKEY_FILE:-}"
fi
# No daemon, CLI, filter, or model process inherits these variables.
unset TS_AUTHKEY LLMSTARTER_AUTHKEY_FILE LLMSTARTER_REEXEC

if [[ -n "$authkey_file" ]]; then
    # Only accept private regular files in the two runtime locations we use.
    case "$authkey_file" in
        /dev/shm/tmp.*.llmstarter-auth|/run/tmp.*.llmstarter-auth)
            if [[ ! -f "$authkey_file" || -L "$authkey_file" || ! -O "$authkey_file" || ! -r "$authkey_file" ]]; then
                log 'TAILNET_JOIN_FAILED reason=invalid_key_file'
                authkey_file=''
            elif ! key_mode=$(stat -c '%a' -- "$authkey_file") || [[ "$key_mode" != 600 ]]; then
                log 'TAILNET_JOIN_FAILED reason=invalid_key_file_mode'
                authkey_file=''
            fi
            ;;
        *) log 'TAILNET_JOIN_FAILED reason=invalid_key_file_path'; authkey_file='' ;;
    esac
fi

ollama_pid=''
tailscaled_pid=''
task_pid=''
pause_pid=''
ip_file=''
shutdown_requested=0
tailnet_ip=off
tailnet_ip6=''
ready_model=none

remove_key_file() {
    if [[ -n "$authkey_file" ]]; then
        if ! rm -f -- "$authkey_file"; then
            log 'TAILNET_JOIN_FAILED reason=key_cleanup_failed'
            # Empty the secret as a backstop if removal unexpectedly fails.
            if ! printf '%s' '' > "$authkey_file"; then
                log 'TAILNET_JOIN_FAILED reason=key_erase_failed'
            fi
        fi
        authkey_file=''
    fi
}

cleanup_files() {
    remove_key_file
    if [[ -n "$ip_file" ]]; then
        if ! rm -f -- "$ip_file"; then log 'WARNING reason=ip_file_cleanup_failed'; fi
        ip_file=''
    fi
}
trap cleanup_files EXIT

stop_children() {
    local signal="$1" pid alive deadline
    local -a children=()
    for pid in "$ollama_pid" "$task_pid" "$tailscaled_pid" "$pause_pid"; do
        [[ -n "$pid" ]] && children+=("$pid")
    done
    for pid in "${children[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
            if ! kill -s "$signal" "$pid" 2>/dev/null; then log "WARNING reason=signal_failed pid=$pid"; fi
        fi
    done
    deadline=$((SECONDS + 10))
    # One shared deadline bounds shutdown; short waits keep it responsive.
    while (( SECONDS < deadline )); do
        alive=0
        for pid in "${children[@]}"; do
            if kill -0 "$pid" 2>/dev/null; then alive=1; fi
        done
        (( alive == 0 )) && break
        sleep 0.1 &
        if wait "$!"; then :; else :; fi
    done
    for pid in "${children[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
            log "WARNING reason=shutdown_timeout pid=$pid"
            if ! kill -KILL "$pid" 2>/dev/null; then log "WARNING reason=kill_failed pid=$pid"; fi
        fi
        # Reap children; nonzero statuses are expected after forwarded signals.
        if wait "$pid" 2>/dev/null; then :; else :; fi
    done
}

shutdown() {
    local signal="$1" status="$2"
    shutdown_requested=1
    trap '' TERM INT
    log "SHUTDOWN signal=$signal"
    stop_children "$signal"
    exit "$status"
}
trap 'shutdown TERM 143' TERM
trap 'shutdown INT 130' INT

pause() {
    local rc
    # Background sleep + wait lets Bash run a signal trap immediately.
    sleep "$1" &
    pause_pid=$!
    if wait "$pause_pid"; then rc=0; else rc=$?; fi
    pause_pid=''
    if (( rc != 0 )); then log "WARNING reason=sleep_rc=$rc"; fi
    return "$rc"
}

redact_prefix() {
    # Redact before adding a stable source prefix; never enable shell tracing.
    sed -u -E 's/tskey-[A-Za-z0-9_-]+/tskey-REDACTED/g' | sed -u "s/^/[$1] /"
}

start_tailscaled() {
    local deadline
    if ! mkdir -p /workspace/tailscale || ! chmod 700 /workspace/tailscale; then
        log 'TAILNET_JOIN_FAILED reason=state_directory_failed'
        return 1
    fi
    # Process substitution preserves the daemon PID in $!, unlike a pipeline.
    tailscaled --tun=userspace-networking --statedir=/workspace/tailscale --socket=/tmp/tailscaled.sock > >(redact_prefix tailscaled >&2) 2>&1 &
    tailscaled_pid=$!
    deadline=$((SECONDS + 20))
    # The socket wait is bounded and each sleep is interruptible.
    while (( SECONDS < deadline )); do
        if ! kill -0 "$tailscaled_pid" 2>/dev/null; then break; fi
        if [[ -S /tmp/tailscaled.sock ]]; then return 0; fi
        if ! pause 0.25; then break; fi
    done
    log 'TAILNET_JOIN_FAILED reason=tailscaled_not_ready'
    return 1
}

join_tailnet() {
    local host fallback rc line candidate=''
    local -a args
    if [[ -z "$authkey_file" && ! -f /workspace/tailscale/tailscaled.state ]]; then
        log TAILNET_OFF
        return 0
    fi
    if ! start_tailscaled; then remove_key_file; return 0; fi
    if [[ -n "${TS_HOSTNAME:-}" ]]; then
        host="$TS_HOSTNAME"
    elif [[ -n "${RUNPOD_POD_ID:-}" ]]; then
        host="llm-$RUNPOD_POD_ID"
    else
        if ! fallback=$(hostname); then
            log 'WARNING reason=hostname_lookup_failed'
            fallback=pod
        fi
        host="llm-$fallback"
    fi
    if ! host=$(printf '%s' "$host" | LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C sed -E 's/[^a-z0-9-]/-/g; s/^-+//; s/-+$//' | cut -c 1-63 | sed -E 's/-+$//'); then
        log 'WARNING reason=hostname_sanitization_failed'
        host=llm-pod
    fi
    host="${host:-llm-pod}"
    args=(--socket=/tmp/tailscaled.sock up --reset --timeout=60s "--hostname=$host" --accept-dns=false)
    # The CLI receives a file reference, never the secret in argv.
    if [[ -n "$authkey_file" ]]; then args+=("--auth-key=file:$authkey_file"); fi
    timeout --kill-after=5 90 tailscale "${args[@]}" > >(redact_prefix tailscale >&2) 2>&1 &
    task_pid=$!
    # Background CLI + wait makes even the bounded join interruptible.
    if wait "$task_pid"; then rc=0; else rc=$?; fi
    task_pid=''
    remove_key_file
    if (( rc != 0 )); then log "TAILNET_JOIN_FAILED reason=tailscale_up_rc=$rc"; return 0; fi

    if ! ip_file=$(mktemp --tmpdir=/tmp --suffix=.llmstarter-ip); then
        log 'TAILNET_JOIN_FAILED reason=ip_capture_failed'
        return 0
    fi
    # Capture just the IP result; every displayed CLI byte is redacted/prefixed.
    timeout --kill-after=1 10 tailscale --socket=/tmp/tailscaled.sock ip -4 > "$ip_file" 2> >(redact_prefix tailscale >&2) &
    task_pid=$!
    if wait "$task_pid"; then rc=0; else rc=$?; fi
    task_pid=''
    while IFS= read -r line; do
        candidate="${line#'[tailscale] '}"
        break
    done < <(redact_prefix tailscale < "$ip_file")
    if ! rm -f -- "$ip_file"; then log 'WARNING reason=ip_file_cleanup_failed'; fi
    ip_file=''
    if (( rc == 0 )) && [[ "$candidate" =~ ^100\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
        tailnet_ip="$candidate"
        # Clients should use the IPv6 tailnet address: Ollama bound to loopback rejects a 100.x
        # Host header (DNS-rebinding guard) but accepts private addresses, and fd7a::/48 is private.
        if ! tailnet_ip6=$(timeout --kill-after=1 10 tailscale --socket=/tmp/tailscaled.sock ip -6 2>/dev/null); then tailnet_ip6=''; fi
        tailnet_ip6="${tailnet_ip6%%$'\n'*}"
        [[ "$tailnet_ip6" =~ ^fd7a:[0-9a-f:]+$ ]] || tailnet_ip6=''
        log "TAILNET_UP ip=$tailnet_ip ip6=${tailnet_ip6:-none} hostname=$host"
    else
        log 'TAILNET_JOIN_FAILED reason=no_ipv4'
    fi
    return 0
}

positive_seconds() {
    local name="$1" value="$2" default="$3"
    # Normalize leading zeros before arithmetic and reject values that overflow.
    while [[ "$value" == 0* && -n "$value" ]]; do value="${value#0}"; done
    if [[ ! "$value" =~ ^[1-9][0-9]*$ ]] || (( ${#value} > 10 )) || { (( ${#value} == 10 )) && (( value > 2147483647 )); }; then
        log "WARNING reason=invalid_$name using_default=$default"
        value="$default"
    fi
    printf '%s' "$value"
}

start_ollama() {
    OLLAMA_MODELS="${OLLAMA_MODELS:-/workspace/ollama/models}"
    if ! mkdir -p -- "$OLLAMA_MODELS"; then
        log 'OLLAMA_START_FAILED reason=models_directory_failed'
        return 1
    fi
    export OLLAMA_MODELS
    if [[ "${LLMSTARTER_PUBLIC:-}" == 1 ]]; then
        OLLAMA_HOST=0.0.0.0:11434
        log 'WARNING PUBLIC_BIND Ollama has NO authentication; anyone who can reach the port can use it'
    else
        # Tailscale's userspace netstack delivers tailnet inbound traffic to
        # loopback listeners, so the pod public interface needs no listener.
        OLLAMA_HOST=127.0.0.1:11434
    fi
    export OLLAMA_HOST
    ollama serve &
    ollama_pid=$!
    return 0
}

wait_for_ollama() {
    local deadline=$((SECONDS + ready_timeout)) rc
    # Both the overall wait and each probe are bounded; wait is interruptible.
    while (( SECONDS < deadline )); do
        if ! kill -0 "$ollama_pid" 2>/dev/null; then
            if wait "$ollama_pid"; then rc=0; else rc=$?; fi
            ollama_pid=''
            log "OLLAMA_START_FAILED reason=ollama_exited rc=$rc"
            return 1
        fi
        curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags > /dev/null 2>&1 &
        task_pid=$!
        if wait "$task_pid"; then rc=0; else rc=$?; fi
        task_pid=''
        if (( rc == 0 )); then return 0; fi
        if ! pause 0.25; then return 1; fi
    done
    log 'OLLAMA_START_FAILED reason=readiness_timeout'
    return 1
}

model_present() {
    local rc
    # Bound a stalled CLI and keep its wait interruptible as well.
    OLLAMA_HOST=127.0.0.1:11434 timeout --kill-after=1 15 ollama show "$OLLAMA_MODEL" > /dev/null 2>&1 &
    task_pid=$!
    if wait "$task_pid"; then rc=0; else rc=$?; fi
    task_pid=''
    return "$rc"
}

pull_model() {
    local attempt rc=0 delay second
    [[ -n "${OLLAMA_MODEL:-}" ]] || return 0
    if model_present; then ready_model="$OLLAMA_MODEL"; return 0; fi
    for attempt in 1 2 3; do
        log "MODEL_PULL model=$OLLAMA_MODEL attempt=$attempt"
        OLLAMA_HOST=127.0.0.1:11434 timeout --kill-after=5 "$pull_timeout" ollama pull "$OLLAMA_MODEL" &
        task_pid=$!
        # Never foreground the pull: Bash must deliver TERM during downloads.
        if wait "$task_pid"; then rc=0; else rc=$?; fi
        task_pid=''
        if model_present; then ready_model="$OLLAMA_MODEL"; return 0; fi
        log "MODEL_PULL_RETRY model=$OLLAMA_MODEL attempt=$attempt rc=$rc reason=model_absent"
        if (( attempt < 3 )); then
            if (( attempt == 1 )); then delay=5; else delay=15; fi
            # Slice backoff so signals remain interruptible and server death
            # is detected without waiting through the whole retry delay.
            for ((second=0; second<delay; second++)); do
                if ! kill -0 "$ollama_pid" 2>/dev/null; then
                    log "MODEL_PULL_FAILED model=$OLLAMA_MODEL reason=ollama_exited"
                    return 0
                fi
                if ! pause 1; then
                    log "MODEL_PULL_FAILED model=$OLLAMA_MODEL reason=backoff_interrupted"
                    return 0
                fi
            done
        fi
    done
    log "MODEL_PULL_FAILED model=$OLLAMA_MODEL rc=$rc reason=model_absent"
    return 0
}

ollama_exited() {
    local status="$1"
    log "OLLAMA_EXITED rc=$status"
    ollama_pid=''
    stop_children TERM
    exit "$status"
}

tailscaled_exited() {
    log "TAILNET_DOWN rc=$1"
    tailscaled_pid=''
    tailnet_ip=off
    tailnet_ip6=''
}

join_tailnet
# Cleanup precedes Ollama even when joining failed or never started.
remove_key_file
ready_timeout=$(positive_seconds LLMSTARTER_READY_TIMEOUT "${LLMSTARTER_READY_TIMEOUT:-120}" 120)
pull_timeout=$(positive_seconds LLMSTARTER_PULL_TIMEOUT "${LLMSTARTER_PULL_TIMEOUT:-3600}" 3600)
if ! start_ollama || ! wait_for_ollama; then
    stop_children TERM
    exit 1
fi
pull_model
# A daemon may already have exited while a model was downloading. Bash's
# wait -n skips completed jobs, so collect those statuses with wait PID first.
if ! kill -0 "$ollama_pid" 2>/dev/null; then
    if wait "$ollama_pid"; then rc=0; else rc=$?; fi
    ollama_exited "$rc"
fi
if [[ -n "$tailscaled_pid" ]] && ! kill -0 "$tailscaled_pid" 2>/dev/null; then
    if wait "$tailscaled_pid"; then rc=0; else rc=$?; fi
    tailscaled_exited "$rc"
fi
if [[ -n "$tailnet_ip6" ]]; then
    log "READY model=$ready_model tailnet=$tailnet_ip url=http://[$tailnet_ip6]:11434"
else
    log "READY model=$ready_model tailnet=$tailnet_ip"
fi

# Indefinite service supervision is explicitly interruptible by TERM/INT traps.
while (( shutdown_requested == 0 )); do
    exited_pid=''
    if ! kill -0 "$ollama_pid" 2>/dev/null; then
        if wait "$ollama_pid"; then rc=0; else rc=$?; fi
        exited_pid="$ollama_pid"
    elif [[ -n "$tailscaled_pid" ]] && ! kill -0 "$tailscaled_pid" 2>/dev/null; then
        if wait "$tailscaled_pid"; then rc=0; else rc=$?; fi
        exited_pid="$tailscaled_pid"
    elif [[ -n "$tailscaled_pid" ]]; then
        if wait -n -p exited_pid "$ollama_pid" "$tailscaled_pid"; then rc=0; else rc=$?; fi
    else
        if wait -n -p exited_pid "$ollama_pid"; then rc=0; else rc=$?; fi
    fi
    if [[ "${exited_pid:-}" == "$ollama_pid" ]]; then
        ollama_exited "$rc"
    elif [[ -n "$tailscaled_pid" && "${exited_pid:-}" == "$tailscaled_pid" ]]; then
        tailscaled_exited "$rc"
    elif (( rc == 127 )) && { ! kill -0 "$ollama_pid" 2>/dev/null || { [[ -n "$tailscaled_pid" ]] && ! kill -0 "$tailscaled_pid" 2>/dev/null; }; }; then
        # A job may finish between the liveness checks and wait -n. Collect it
        # at the top of the loop instead of discarding its actual exit status.
        continue
    elif (( rc > 128 )); then
        # A trapped signal normally exits inside shutdown; guard interruptions.
        continue
    else
        log "SUPERVISOR_FAILED reason=wait_rc=$rc"
        stop_children TERM
        exit 1
    fi
done
