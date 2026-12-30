[ -n "${CORE_LIB_LOADED:-}" ] && return 0
CORE_LIB_LOADED=1

: "${OSMOCOM_CFG:=/etc/osmocom}"
: "${RUN_DIR:=/tmp/calypso}"
: "${LOG_DIR:=$RUN_DIR/logs}"
: "${CORE_VTY_HOST:=127.0.0.1}"

# [2026-12-06] PATH order first (/usr/local/bin: the bench's compiled stack), and only a binary
# whose libraries all load: /usr/bin first took the OBS osmo-pcu whose libosmoabis.so.17 is gone
# (two stacks on one machine, osmo-operator 0b979ce), « le second osmo-pcu s'est arrete aussitot lance ».
core_bin() {
    local n="$1" p first=""
    for p in "$(command -v "$n" 2>/dev/null)" "/usr/local/bin/$n" "/usr/bin/$n"; do
        [ -n "$p" ] && [ -x "$p" ] || continue
        [ -n "$first" ] || first="$p"
        if ! ldd "$p" 2>/dev/null | grep -q "not found"; then printf '%s\n' "$p"; return 0; fi
    done
    [ -n "$first" ] && { printf '%s\n' "$first"; return 0; }
    return 1
}

core_cfg() { printf '%s/%s.cfg\n' "$OSMOCOM_CFG" "$1"; }

core_cfg_field() {
    local f="$1" re="$2" n="$3" def="${4:-}" v=""
    if [ -r "$f" ]; then
        v="$(grep -aE "$re" "$f" 2>/dev/null | head -n1 | awk -v k="$n" '{print $k}')"
    fi
    printf '%s\n' "${v:-$def}"
}

core_has_systemd() { [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; }
core_unit_exists() { core_has_systemd && systemctl cat "$1" >/dev/null 2>&1; }
core_unit_active() { core_has_systemd && systemctl is-active --quiet "$1"; }
core_nrestarts()   { core_has_systemd && systemctl show -p NRestarts --value "$1" 2>/dev/null || echo 0; }
core_pidfile()     { printf '%s/%s.pid\n' "$RUN_DIR" "$1"; }

# [2026-12-30] the unit runs, but was started BEFORE its configuration was written: it still has the old
# one, and « systemctl start » does nothing on a running unit. Seen on a fresh install: apt starts osmo-bsc
# on its stock file (BTS 6969) 14 s before the bench writes its own (BTS 6010); the BSC then refuses the
# BTS for ever, and the PCU says « BTS not available ».
core_unit_perimee() {   # core_unit_perimee UNIT CONFIG
    local t m
    [ -r "${2:-}" ] && core_unit_active "$1" || return 1
    t="$(systemctl show -p ActiveEnterTimestamp --timestamp=unix --value "$1" 2>/dev/null)"; t="${t#@}"
    m="$(stat -c %Y "$2" 2>/dev/null)"
    [[ "$t" =~ ^[0-9]+$ && "$m" =~ ^[0-9]+$ ]] && [ "$m" -ge "$t" ]
}

# the same for a module: its unit (MOD_JOURNAL) and its configuration (MOD_CONFIG), when it has one of each
mod_perime() {
    local u="${MOD_JOURNAL[$1]:-}" c="${MOD_CONFIG[$1]:-}"
    [ -n "$u" ] && [ -n "$c" ] || return 1
    case "$u$c" in *" "*) return 1 ;; esac
    core_unit_perimee "$u" "$OSMOCOM_CFG/$c"
}

core_svc_start() {
    local unit="$1" bin="$2" cfg="" a prec=""; shift 2
    for a in "$@"; do [ "$prec" = -c ] && cfg="$a"; prec="$a"; done
    mkdir -p "$RUN_DIR" "$LOG_DIR" 2>/dev/null || true
    core_nrestarts "$unit" > "$RUN_DIR/$unit.nrestarts" 2>/dev/null || true
    if core_unit_exists "$unit"; then
        if core_unit_perimee "$unit" "$cfg"; then
            mod_say "systemctl restart $unit (démarré avant l'écriture de $cfg)"
            systemctl restart "$unit" || return 1
            return 0
        fi
        mod_say "systemctl start $unit"
        systemctl start "$unit" || return 1
        return 0
    fi
    mod_say "systemd indisponible — lancement direct : $bin $*"
    setsid "$bin" "$@" >>"$LOG_DIR/$unit.log" 2>&1 </dev/null &
    printf '%s\n' "$!" > "$(core_pidfile "$unit")"
    return 0
}

core_svc_stop() {
    local unit="$1" pat="${2:-}" pf
    core_unit_exists "$unit" && systemctl stop "$unit" 2>/dev/null
    pf="$(core_pidfile "$unit")"
    if [ -f "$pf" ]; then
        kill "$(cat "$pf" 2>/dev/null)" 2>/dev/null
        rm -f "$pf"
    fi
    [ -n "$pat" ] && pkill -f "$pat" 2>/dev/null
    rm -f "$RUN_DIR/$unit.nrestarts" 2>/dev/null
    return 0
}

core_alive() {
    local unit="$1" pf
    if core_unit_exists "$unit"; then core_unit_active "$unit"; return $?; fi
    pf="$(core_pidfile "$unit")"
    [ -f "$pf" ] && kill -0 "$(cat "$pf" 2>/dev/null)" 2>/dev/null
}

core_restarted_since() {
    local unit="$1"
    local f="$RUN_DIR/$unit.nrestarts"
    local before now
    [ -f "$f" ] || return 1
    before="$(cat "$f" 2>/dev/null || echo 0)"
    now="$(core_nrestarts "$unit")"
    [ "${now:-0}" -gt "${before:-0}" ] 2>/dev/null
}

core_healthy() { core_alive "$1" && ! core_restarted_since "$1"; }

_core_listen() {
    local opts="$1" port="$2" ip="${3:-}"
    ss -H $opts 2>/dev/null | awk -v want="$port" -v wip="$ip" '
        { a = $4
          if (a == "") next
          if (match(a, /:[0-9]+$/) == 0) next
          p = substr(a, RSTART + 1); h = substr(a, 1, RSTART - 1)
          if (p != want) next
          if (wip == "" || h == wip || h == "0.0.0.0" || h == "*" || h == "[::]" || h == "::") { f = 1; exit }
        }
        END { exit !f }'
}
core_tcp_listen()  { _core_listen "-ltn"      "$@"; }
core_udp_listen()  { _core_listen "-lun"      "$@"; }
core_sctp_listen() { _core_listen "-ln --sctp" "$@"; }
core_vty_listen()  { core_tcp_listen "$1" "$CORE_VTY_HOST"; }

core_sctp_estab() {
    ss -nH --sctp 2>/dev/null | awk -v want="$1" '
        $1 == "ESTAB" { a = $4
            if (match(a, /:[0-9]+$/)) { p = substr(a, RSTART + 1); if (p == want) { f = 1; exit } } }
        END { exit !f }'
}

core_unix_listen() {
    local p="$1"
    ss -xlH 2>/dev/null | awk -v w="$p" '{ for (i = 1; i <= NF; i++) if ($i == w) { f = 1; exit } } END { exit !f }' \
        || [ -S "$p" ]
}

# [2026-12-14] The PCU socket of the BTS, opened to the group of osmo-pcu. osmo-bts-trx is started
# by the bench as ROOT and creates the socket root:root 755; the osmo-pcu of the package runs as
# the user « osmocom » (its systemd unit) and its connect() was refused for ever (« Failed to
# connect to the BTS (/tmp/pcu_bts). Retrying... »). Group osmocom, 660: not world-writable.
core_pcu_socket_droits() {
    local p="${1:-/tmp/pcu_bts}" g
    [ -S "$p" ] || return 0
    g="$(systemctl show -p Group --value osmo-pcu 2>/dev/null)"; g="${g:-osmocom}"
    getent group "$g" >/dev/null 2>&1 || return 0
    chgrp "$g" "$p" 2>/dev/null && chmod 660 "$p" 2>/dev/null || true
}

core_ip_local() {
    local w="$1"
    case "$w" in ""|0.0.0.0|127.*) return 0 ;; esac
    ip -o -4 addr show 2>/dev/null | awk -v w="$w" '{ split($4, a, "/"); if (a[1] == w) { f = 1; exit } } END { exit !f }'
}

core_vty_ask() {
    local port="$1"; shift
    local body="" c t="${CORE_VTY_TIMEOUT:-10}"
    for c in "$@"; do body+="$c"$'\n'; done
    if command -v socat >/dev/null 2>&1; then
        { sleep "${CORE_VTY_OPEN:-1}"; printf '%s' "$body"; sleep "${CORE_VTY_READ:-2}"; } \
            | timeout "$t" socat -T"$t" STDIO "TCP:${CORE_VTY_HOST}:${port},crlf" 2>/dev/null
    elif command -v telnet >/dev/null 2>&1; then
        { sleep "${CORE_VTY_OPEN:-1}"; printf '%s' "$body"; sleep "${CORE_VTY_READ:-2}"; } \
            | timeout "$t" telnet "$CORE_VTY_HOST" "$port" 2>/dev/null
    else
        return 1
    fi
}
