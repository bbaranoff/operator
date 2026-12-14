. "$(dirname "${BASH_SOURCE[0]}")/_lib/temps_reel.sh"

MOD_REGISTER bts "Station de base BTS#0 (osmo-bts-trx, pont)"
MOD_REQUIRED[bts]=0
MOD_CONFIG[bts]="osmo-bts-trx.cfg"   # posed by run.sh before the check (lib/gabarits.sh gab_poser)
MOD_DEPS[bts]="bsc"
MOD_TIMEOUT[bts]=30

: "${OSMO_BTS_TRX:=}"
: "${BTS_CFG:=${OSMOCOM_CFG:-/etc/osmocom}/osmo-bts-trx.cfg}"
: "${BTS_LOG:=${LOG_DIR}/bts.log}"
: "${BTS_VTY_PORT:=4241}"

mod_bts_check() {
    if [ -z "$OSMO_BTS_TRX" ] || [ ! -x "$OSMO_BTS_TRX" ]; then
        OSMO_BTS_TRX="$(command -v osmo-bts-trx 2>/dev/null)"
    fi
    [ -n "$OSMO_BTS_TRX" ] && [ -x "$OSMO_BTS_TRX" ] || {
        mod_hint "installez osmo-bts (cible trx) ou posez OSMO_BTS_TRX=<chemin>"
        mod_fail "osmo-bts-trx introuvable"
        return $MOD_RC_FAIL
    }
    [ -r "$BTS_CFG" ] || {
        mod_hint "attendu : <OSMOCOM_CFG>/osmo-bts-trx.cfg — ou posez BTS_CFG=<chemin>"
        mod_fail "configuration de la BTS illisible : $BTS_CFG"
        return $MOD_RC_FAIL
    }
    # the unit of the osmo-bts-trx package (enabled at install, Restart=always) runs the same
    # configuration: it would hold the transceiver and the VTY against the BTS started here
    if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet osmo-bts-trx 2>/dev/null; then
        systemctl stop osmo-bts-trx 2>/dev/null && mod_say "unité systemd osmo-bts-trx arrêtée : la BTS est celle de ce module"
    fi
    have_port "${BSC_VTY_PORT:-4242}" || mod_say "AVERTISSEMENT : le VTY du BSC (${BSC_VTY_PORT:-4242}) ne répond pas — l'OML risque de boucler"
    mod_say "binaire=$OSMO_BTS_TRX cfg=$BTS_CFG"
    mod_ok
}

# The transmitter of the BTS is « interface » (its bridge). Ready: the command « interface » does not
# exist (another transmitter: as before, the BTS is started at once), or « interface status » says
# « pont en marche ». BTS_ATTEND_INTERFACE=0: always ready (the BTS never waits).
# The guard below runs this very function: it receives its text (declare -f), so there is one test.
_bts_emetteur_pret() {
    [ "${BTS_ATTEND_INTERFACE:-1}" = 0 ] && return 0
    command -v interface >/dev/null 2>&1 || return 0
    local etat; etat="$(interface status 2>&1)"   # a variable: grep -q in a pipe trips pipefail
    [[ "$etat" == *"pont en marche"* ]]
}

_bts_est_le_notre() {
    tr '\0' ' ' < "/proc/$1/cmdline" 2>/dev/null | grep -qF "$BTS_CFG"
}

mod_bts_status() {
    local pid; pid="$(cat "${RUN_DIR}/bts.pid" 2>/dev/null || echo 0)"
    if [ "$pid" != 0 ] && kill -0 "$pid" 2>/dev/null && _bts_est_le_notre "$pid"; then
        return 0
    fi
    local p
    for p in $(pgrep -x osmo-bts-trx 2>/dev/null); do
        _bts_est_le_notre "$p" && return 0
    done
    return 1
}

mod_bts_start() {
    mkdir -p "${RUN_DIR:-/tmp/calypso}" "$(dirname "$BTS_LOG")" 2>/dev/null || true
    : > "$BTS_LOG" 2>/dev/null || true
    # GUARD (BTS_GARDIEN=1 by default): osmo-bts-trx EXITS (exit 1) on "PC clock skew too high"
    # when the bridge clock, paced by the DSP, stalls for more than 50 frames; without the guard
    # BTS0 is gone, no more downlink, network lost until the bench is restarted.
    # The loop restarts it after BTS_GARDIEN_PAUSE s; it waits if another BTS with the same config
    # is already running (c54x_exe/run.sh also restarts it with --bts). The pid in the file is the
    # loop's: mod_bts_stop kills the loop first, then the BTS.
    # NO ORDER between « interface » and « osmocom »: while the transmitter is not ready
    # (_bts_emetteur_pret) the loop does not start osmo-bts-trx (it would exit during its
    # initialisation) and checks again every second; the same after each exit of the BTS, so
    # interface stopped then started again brings the BTS back by itself.
    if [ "${BTS_GARDIEN:-1}" = 1 ]; then
        setsid bash -c '
            bin="$1" cfg="$2" log="$3" pause="$4" BTS_ATTEND_INTERFACE="$6"; eval "$5"; shift 6
            while :; do
                if pgrep -f -- "osmo-bts-trx -c $cfg\$" >/dev/null 2>&1; then sleep 2; continue; fi
                if ! _bts_emetteur_pret; then
                    printf "\n[gardien bts] %s : interface ne tourne pas : osmo-bts-trx attend son émetteur\n" "$(date +%T)"
                    until _bts_emetteur_pret; do sleep 1; done
                    printf "[gardien bts] %s : émetteur prêt (interface) : lancement de osmo-bts-trx\n" "$(date +%T)"
                fi
                stdbuf -oL -eL "$@" "$bin" -c "$cfg" </dev/null; rc=$?
                printf "\n[gardien bts] %s : osmo-bts-trx sorti (code %s), relance dans %s s\n" "$(date +%T)" "$rc" "$pause"
                sleep "$pause"
            done' gardien-bts "$OSMO_BTS_TRX" "$BTS_CFG" "$BTS_LOG" "${BTS_GARDIEN_PAUSE:-3}" \
            "$(declare -f _bts_emetteur_pret)" "${BTS_ATTEND_INTERFACE:-1}" $(rt_prefixe) \
            >>"$BTS_LOG" 2>&1 </dev/null &
    else
        if ! _bts_emetteur_pret; then
            mod_skip "interface ne tourne pas : BTS non lancée ; après sudo interface : sudo osmocom start bts"
            return $MOD_RC_SKIP
        fi
        setsid stdbuf -oL -eL $(rt_prefixe) "$OSMO_BTS_TRX" -c "$BTS_CFG" >>"$BTS_LOG" 2>&1 </dev/null &
    fi
    printf '%s\n' "$!" > "${RUN_DIR:-/tmp/calypso}/bts.pid"
    # the guard waits for its transmitter: neither a failure nor a wait for the VTY (no _wait)
    if [ "${BTS_GARDIEN:-1}" = 1 ] && ! _bts_emetteur_pret; then
        mod_skip "en attente d'interface : la BTS démarrera seule dès que « sudo interface » tournera"
        return $MOD_RC_SKIP
    fi
    mod_ok
}

mod_bts_wait() {
    local pid; pid="$(cat "${RUN_DIR:-/tmp/calypso}/bts.pid" 2>/dev/null || echo 0)"
    if ! wait_until "${MOD_TIMEOUT[bts]}" "VTY de la BTS ($BTS_VTY_PORT)" have_port "$BTS_VTY_PORT"; then
        modb_tail "$BTS_LOG" 25
        if [ "$pid" != 0 ] && ! kill -0 "$pid" 2>/dev/null; then
            mod_hint "interface tourne-t-elle encore (interface status) ? c'est l'émetteur de la BTS : sudo interface, puis sudo osmocom start bts (avec le gardien, BTS_GARDIEN=1, la BTS l'attend et repart seule). Sinon : phy/instance absente de $BTS_CFG, ou unit-id déjà pris par une autre BTS"
            mod_fail "osmo-bts-trx s'est arrêté pendant son initialisation"
        else
            mod_hint "détail : $BTS_LOG"
            mod_fail "osmo-bts-trx tourne mais n'expose pas son VTY après ${MOD_TIMEOUT[bts]}s"
        fi
        return $MOD_RC_FAIL
    fi
    if [ "$pid" != 0 ] && ! kill -0 "$pid" 2>/dev/null; then
        modb_tail "$BTS_LOG" 25
        mod_hint "une BTS résiduelle (unité systemd ?) tient le VTY : systemctl stop osmo-bts-trx"
        mod_fail "le VTY $BTS_VTY_PORT répond, mais ce n'est PAS notre processus (il est mort)"
        return $MOD_RC_FAIL
    fi
    if grep -qi 'rsl' "$BTS_LOG" 2>/dev/null; then
        mod_say "RSL mentionné dans $BTS_LOG (lien vers le BSC en cours d'établissement)"
    else
        mod_say "aucune mention de RSL dans $BTS_LOG pour l'instant — surveillez l'OML côté BSC"
    fi
    mod_say "ordonnancement : $(rt_etat "$pid")"
    declare -F core_pcu_socket_droits >/dev/null && core_pcu_socket_droits "${PCU_SOCKET:-/tmp/pcu_bts}"    # osmo-pcu (user osmocom) may connect
    mod_ok
}

mod_bts_stop() {
    local pidf="${RUN_DIR:-/tmp/calypso}/bts.pid" pid _p
    pid="$(cat "$pidf" 2>/dev/null || echo 0)"
    [ "$pid" != 0 ] && kill "$pid" 2>/dev/null
    for _p in $(pgrep -f '^bash -c .*gardien-bts' 2>/dev/null) $(pgrep -f "gardien-bts .*$BTS_CFG" 2>/dev/null); do
        _bts_est_le_notre "$_p" && kill "$_p" 2>/dev/null
    done
    for _p in $(pgrep -x osmo-bts-trx 2>/dev/null); do
        _bts_est_le_notre "$_p" && kill "$_p" 2>/dev/null
    done
    rm -f "$pidf"
    return 0
}
