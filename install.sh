#!/bin/bash
# install.sh - the Osmocom network stack of the operator, built from source, and its
# configuration (2026-12-06, from the « osmo-core » stage of osmo-operator's Dockerfile).
#
#   ./install.sh               deps, then the 18 repositories (clone, patch, build, make install),
#                              then the configuration (/etc/osmocom, cp -n)
#   ./install.sh --list        the repositories, versions, options and patches; changes nothing
#   ./install.sh --check       what is installed and what is missing; changes nothing
#   ./install.sh --only NAME   one repository (e.g. --only osmo-bts)
#   ./install.sh --deps        the apt packages only
#   ./install.sh --configs     the configuration only
#   REINSTALL=1 ./install.sh   rebuild what is already installed; configs overwritten
#                              (after a copy /etc/osmocom.<date>)
#
# Sources in SRC_DIR (default $GSM_ROOT, i.e. /opt/GSM/<repo>, as the Dockerfile does).
# An installed repository is marked in /usr/local/share/operator/installed/<name>-<version>:
# it is skipped next time (REINSTALL=1 to build it again).
set -uo pipefail

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
: "${GSM_ROOT:=/opt/GSM}"
: "${SRC_DIR:=$GSM_ROOT}"
: "${REINSTALL:=0}"
MARK_DIR=/usr/local/share/operator/installed

role() { if [ -t 2 ]; then printf '\033[1;33m%s\033[0m\n' "$*" >&2; else printf '%s\n' "$*" >&2; fi; }
say()  { printf '[install] %s\n' "$*"; }
fail() { printf '\033[1;31m[install] ECHEC :\033[0m %s\n' "$*" >&2; exit 1; }

# name:version - ORDER MATTERS (libraries first)
REPOS="libosmocore:1.12.1
libosmo-netif:1.7.0
libosmo-abis:2.1.0
libosmo-asn1-tcap:0.2.1
libosmo-sigtran:2.2.1
libsmpp34:1.14.5
libgtpnl:1.3.3
osmo-hlr:1.9.2
osmo-mgw:1.15.0
osmo-ggsn:1.14.0
osmo-sgsn:1.13.1
osmo-msc:1.15.0
osmo-bsc:1.14.0
osmo-trx:1.7.2
osmo-bts:1.10.0
osmo-pcu:1.5.2
osmo-sip-connector:1.7.2
libosmo-gprs:0.2.1"

# Build packages of the Osmocom stack (Debian/Ubuntu names)
DEPS="build-essential git autoconf automake libtool pkg-config make gcc g++
libtalloc-dev libpcsclite-dev libsctp-dev libmnl-dev liburing-dev libusb-1.0-0-dev
libgnutls28-dev libsqlite3-dev sqlite3 libdbi-dev libdbd-sqlite3 libc-ares-dev
libfftw3-dev libboost-dev libortp-dev libsofia-sip-ua-glib-dev libasound2-dev
libpcap-dev libssl-dev libjansson-dev libnftnl-dev libnetfilter-conntrack-dev
libsystemd-dev python3"

url_of() {
    case "$1" in
        libosmo-asn1-tcap) echo "https://gitea.osmocom.org/ss7-in-c/$1" ;;
        libosmo*|libsmpp34|libgtpnl) echo "https://gitea.osmocom.org/osmocom/$1" ;;
        *) echo "https://gitea.osmocom.org/cellular-infrastructure/$1" ;;
    esac
}
flags_of() {
    case "$1" in
        libosmo-abis)    echo "--disable-dahdi" ;;
        libosmo-sigtran) echo "--enable-tcap-loadsharing" ;;   # tcap-routing in the STP
        osmo-msc)        echo "--enable-smpp" ;;
        osmo-mgw)        echo "--enable-alsa" ;;
        osmo-trx)        echo "--with-ipc" ;;                  # calypso-ipc-device
        osmo-bts)        echo "--enable-virtual --enable-trx" ;;
        osmo-ggsn)       echo "--enable-gtp-linux" ;;
    esac
}
patches_of() {   # the bench's patches (patches/), applied after the checkout
    case "$1" in
        osmo-trx) echo "osmo-trx-ipc-ts-frame-align.patch osmo-trx-rach-per-ra-table.patch" ;;
        osmo-bts) echo "osmo-bts-force-rand-toy.patch" ;;
        osmo-hlr) echo "osmo-hlr-force-rand-toy.patch" ;;
        osmo-msc) echo "osmo-msc-force-rand-toy.patch" ;;
    esac
}
mark_of() { local p; p="$(patches_of "$1")"; echo "$MARK_DIR/$1-$2${p:++patches}"; }
pkg_of()  { local q; for q in "$1" "$1-dev"; do   # libraries: only their -dev package is named after them
                dpkg-query -W -f '${Status} ${Version}' "$q" 2>/dev/null | sed -n 's/^install ok installed //p' | grep . && return
            done; }

build_one() {   # name version
    local n="$1" v="$2" d="$SRC_DIR/$1" p
    if [ "$REINSTALL" != 1 ] && [ -e "$(mark_of "$n" "$v")" ]; then say "$n $v : déjà installé"; return 0; fi
    # Installed as a package (osmo-deb, or OBS: Dockerfile --fast): kept, unless REINSTALL=1
    if [ "$REINSTALL" != 1 ] && [ -n "$(pkg_of "$n")" ]; then
        say "$n : paquet $(pkg_of "$n") déjà installé, gardé$( [ -n "$(patches_of "$n")" ] && echo " (SANS les patches du banc : REINSTALL=1 ./install.sh --only $n)")"
        return 0
    fi
    say "=== $n $v ==="
    if [ ! -d "$d/.git" ]; then git clone -q "$(url_of "$n")" "$d" || fail "clonage de $n"; fi
    git -C "$d" fetch -q --tags 2>/dev/null || true
    git -C "$d" checkout -q -f "$v" || fail "$n : tag $v introuvable"
    git -C "$d" clean -qfdx
    for p in $(patches_of "$n"); do
        git -C "$d" apply "$HERE/patches/$p" || fail "$n : le patch $p ne s'applique pas"
        say "$n : patch $p"
    done
    ( cd "$d" && autoreconf -fi && ./configure $(flags_of "$n") && make -j"$(nproc)" && make install ) \
        || fail "compilation de $n (voir ci-dessus)"
    ldconfig
    mkdir -p "$MARK_DIR" && rm -f "$MARK_DIR/$n-"* && touch "$(mark_of "$n" "$v")"
    say "$n $v installé"
}

do_deps() {
    command -v apt-get >/dev/null || { say "pas d'apt-get : installez à la main : $(echo $DEPS)"; return 0; }
    # shellcheck disable=SC2086
    local missing; missing="$(for p in $DEPS; do dpkg -s "$p" >/dev/null 2>&1 || echo "$p"; done)"
    [ -z "$missing" ] && { say "paquets : tout est là"; return 0; }
    say "paquets manquants : $(echo $missing)"
    apt-get update -q && apt-get install -y $missing || fail "apt-get install"
}

do_configs() {
    mkdir -p /etc/osmocom /var/log/osmocom "${OSMOCOM_HOME:-$HOME/.osmocom}/bb"
    if [ "$REINSTALL" = 1 ]; then
        local sav="/etc/osmocom.$(date +%Y%m%d-%H%M%S)"
        cp -a /etc/osmocom "$sav" && say "sauvegarde : $sav"
        cp -f "$HERE"/configs/*.cfg /etc/osmocom/
        cp -f "$HERE/configs/mobile.cfg" "${OSMOCOM_HOME:-$HOME/.osmocom}/bb/mobile.cfg"
        say "configurations réécrites dans /etc/osmocom"
    else
        cp -n "$HERE"/configs/*.cfg /etc/osmocom/
        cp -n "$HERE/configs/mobile.cfg" "${OSMOCOM_HOME:-$HOME/.osmocom}/bb/mobile.cfg"
        say "configurations déposées dans /etc/osmocom (les fichiers existants sont gardés)"
    fi
    say "le rendu des gabarits (chiffrement, MCC, Ki...) est fait par operator à chaque démarrage"
}

do_list() {
    local l n v
    while IFS=: read -r n v; do
        printf '  %-20s %-8s %-32s %s\n' "$n" "$v" "$(flags_of "$n")" "$(patches_of "$n")"
    done <<< "$REPOS"
    printf '\nsources : %s/<repo>   marques : %s\n' "$SRC_DIR" "$MARK_DIR"
}

do_check() {
    local n v r=0
    while IFS=: read -r n v; do
        if [ -e "$(mark_of "$n" "$v")" ]; then printf '  ok       %-20s %s (compilé ici, patches du banc)\n' "$n" "$v"
        elif [ -n "$(pkg_of "$n")" ]; then printf '  paquet   %-20s %s (attendu %s%s)\n' "$n" "$(pkg_of "$n")" "$v" "$( [ -n "$(patches_of "$n")" ] && echo ", sans les patches du banc")"
        else printf '  MANQUE   %-20s %s\n' "$n" "$v"; r=1; fi
    done <<< "$REPOS"
    for b in osmo-stp osmo-hlr osmo-mgw osmo-msc osmo-bsc osmo-bts-trx osmo-pcu osmo-ggsn osmo-sgsn osmo-sip-connector; do
        command -v "$b" >/dev/null && printf '  binaire  %-20s %s\n' "$b" "$(command -v "$b")" || { printf '  ABSENT   %s\n' "$b"; r=1; }
    done
    [ -f /etc/osmocom/osmo-bsc.cfg ] && echo "  config   /etc/osmocom" || { echo "  ABSENT   /etc/osmocom/osmo-bsc.cfg"; r=1; }
    return $r
}

role "operator install.sh : la pile Osmocom réseau (STP, HLR, MGW, MSC, BSC, BTS, PCU, GGSN, SGSN, SIP) et sa configuration"
case "${1:-}" in
    -h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    --list)    do_list; exit 0 ;;
    --check)   do_check; exit $? ;;
    --deps)    [ "$(id -u)" = 0 ] || fail "root requis"; do_deps; exit 0 ;;
    --configs) [ "$(id -u)" = 0 ] || fail "root requis"; do_configs; exit 0 ;;
    --only)    [ "$(id -u)" = 0 ] || fail "root requis"
               v="$(sed -n "s/^${2:-}:\(.*\)/\1/p" <<< "$REPOS")"
               [ -n "$v" ] || fail "« ${2:-} » n'est pas dans la liste (--list)"
               build_one "$2" "$v"; exit 0 ;;
    '')        ;;
    *)         fail "option inconnue : $1 (--help)" ;;
esac
[ "$(id -u)" = 0 ] || fail "root requis"
do_deps
while IFS=: read -r n v; do build_one "$n" "$v"; done <<< "$REPOS"
do_configs
say "terminé : ./install.sh --check, puis make install (les commandes operator, op_norf)"
