# operator

The Osmocom network of the GSM bench, and only it: the core network (STP, HLR, MGW, MSC, BSC,
GGSN, SGSN, PCU, Asterisk, sip-connector, SMSC), the BTS and the side-car, the tmux supervision.
## Commands

    osmocom                    # the Osmocom network, in the background (tmux attach -t calypso)
    osmocom skip-bts skip-pcu  # the same, without these modules
    osmocom sip                # the network and osmo-sip-connector (127.0.0.1:5061), without Asterisk
    osmocom start bts          # hot: only these modules, nothing else is touched
    osmocom stop [bts ...]     # everything, or only these modules
    osmocom restart bsc bts    # stop then start of these modules
    osmocom status [bts ...]   # the state of each module
    osmocom list               # the modules (their names: the first column)

The bench, command by command: `interface  osmocom  dspcon  qosmocon  mobile  [grgsm] [pbx]`,
with `interface` and `osmocom` in either order: without `interface` (its transmitter) the BTS
waits, and starts by itself as soon as `sudo interface` runs.
`osmocom` does not start Asterisk nor osmo-sip-connector (`pbx` does; `osmocom sip` starts the connector alone). `operator` (the same
with the PBX) and `op_norf` (osmocom then interface) are kept. `scripts/` also holds
`start-phase.sh`, `ms-flotte.sh`, `banc-repro.sh`, `install-kernel-realtime.sh` (from the
former scripts repository).

| | |
|---|---|
| `configs/`, `globals.conf.example` | the configuration templates (`__MCC__`, `__KI__`, `__ENCRYPTION__`...); `globals.conf` (local, not versioned) is written next to them |
| `scripts/` | the network scripts copied to /etc/osmocom with the configurations (osmo-start, SMS relay and smsc, entrypoint, gapk, audio, call/audio diagnostics, ttcn); the bench scripts are in the `scripts` repository |
| `generate_configs.sh`, `lib/` | the template engine: rendered into /etc/osmocom, /etc/asterisk, ~/.osmocom/bb. Paths are relative to this repository, whatever the caller's directory |
| `operateur/` | the launcher: `run.sh` and one module per service (`run_modules/`) |
| `install.sh`, `patches/` | the Osmocom stack from source (18 repositories, the bench's patches) |
| `operator`, `op_norf` | the commands |

## Install

    sudo make osmo        # ./install.sh: apt deps, 18 repositories built and installed, /etc/osmocom
    ./install.sh --list   # repositories, versions, configure options, patches
    ./install.sh --check  # what is there
    sudo make install     # operator and op_norf in /usr/local/bin

## Packages (.deb, Ubuntu 24.04)

Instead of `make osmo`, the Osmocom stack from Osmocom's own packages (OBS osmocom:latest):

    sudo apt install -y curl      # Ubuntu 24.04 does not ship it
    sudo curl -fsSL https://obs.osmocom.org/projects/osmocom/public_key -o /usr/share/keyrings/osmocom.asc
    echo "deb [signed-by=/usr/share/keyrings/osmocom.asc] https://downloads.osmocom.org/packages/osmocom:/latest/xUbuntu_24.04/ ./" | sudo tee /etc/apt/sources.list.d/osmocom.list
    sudo apt update
    sudo apt install osmo-stp osmo-hlr osmo-mgw osmo-msc osmo-bsc osmo-bts-trx osmo-pcu osmo-ggsn osmo-sgsn osmo-sip-connector

The same packages, frozen (versions in `versions-obs.txt`, sums in `obs-SHA256SUMS`):
https://github.com/bbaranoff/osmo-operator/releases/download/debs-19042026/

One stack only: these packages OR `make osmo` (/usr/local), never both. The packages lack the
bench's patches (`install.sh --list`, e.g. osmo-trx IPC). Two stacks on one machine:
osmo-hlr dies on `libosmoabis.so.17` (osmo-operator 0b979ce).

## Run

    operator              # the Osmocom services with their configuration (no phone, no bridge)
    operator --status | --stop | --list
    op_norf               # operator, then no_rf (the bridge, from the no_rf repository)

The phone is started by hand: `dspcon` (c54x_exe), `qosmocon` (qosmo), `mobile`.
Each command prints its role in yellow at start.

## Data calls (CSD): `osmo-mncc-csd`

The MSC is in `mncc external` and takes one MNCC client. Neither osmo-sip-connector nor Asterisk
carries a data call, so a switch sits between them: `operateur/tools/osmo-mncc-csd.py` connects to
the MSC (`/tmp/msc_mncc`) and offers osmo-sip-connector its own socket (`/tmp/msc_mncc_sip`, the
`socket-path` of `configs/osmo-sip-connector.cfg`). Voice goes through untouched. A data call
(bearer capability other than speech) stays in the switch: a V.110 modem on the host (RTP CLEARMODE
with osmo-mgw) for the service numbers, 9600 (a greeting) and 9601 (echo) by default, or the two
mobiles joined to each other when the called number is a subscriber.

    mobile> call 1 9601 data          # then: socat -,raw,echo=0 UNIX-CONNECT:/tmp/ms_data

It is the unit `osmo-mncc-csd` (installed and enabled by the package, started before
osmo-sip-connector; it only starts when osmo-sip-connector.cfg names `/tmp/msc_mncc_sip`), and
`operateur/run_modules/20-sip-connector.sh` starts it the same way. TCH/F9.6 only (9600 bit/s,
about 750 bytes/s measured), with the free DSP ROM of c54x_exe.

## Neighbours

osmo-operator (`/opt/GSM/osmo-operator`) orchestrates the bench and finds this repository
through `OPERATOR_ROOT` (default: the clone next to it, else `/opt/GSM/operator`).
The bridge and the air: `no_rf`. The bench scripts: `scripts`.

Taken out of osmo-operator (`configs/`, `scripts/`, `lib/`, `operateur/`, `generate_configs.sh`,
the network patches, the « osmo-core » stage of its Dockerfile) on 2026-12-06, from its commit ac030f6.

## The configurations, rendered

The package installs the configurations of the bench itself, at install: `install_configs --auto`
puts in /etc/osmocom, /etc/asterisk and ~/.osmocom/bb/mobile.cfg (the user's and root's) the
templates of `configs/` and of the pbx repository RENDERED with every variable at its default
value (MCC 001, MNC 01, ARFCN, Ki, IMSI...: `rendre_configs DEST` does the rendering). A raw
template (`__MCC__`) is never installed. There is no osmo-banc-configs package any more.

    install_configs --list        # the sets (osmocom, mobile, asterisk) and whether they are in place
    sudo install_configs          # everything again (the previous file kept as FILE.avant-configs)
    sudo install_configs osmocom  # one set

`--auto` (the package, and a dpkg trigger each time another package writes into /etc/osmocom or
/etc/asterisk) writes a file only when it is missing or when what is there is not a
configuration of the bench: a raw template, or the stock file of an Osmocom or Asterisk package.
A file edited by hand, or named in `/etc/osmocom/.proteges`, stays. `osmocom` applies the same
rule at every start (`lib/gabarits.sh`, `gab_etranger`). If apt asks about a configuration file
of /etc/osmocom ("modified"), keep the current one (N, the default).
