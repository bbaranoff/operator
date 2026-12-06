# operator

The Osmocom network of the GSM bench, and only it: the core network (STP, HLR, MGW, MSC, BSC,
GGSN, SGSN, PCU, Asterisk, sip-connector, SMSC), the BTS and the side-car, the tmux supervision.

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

## Run

    operator              # the Osmocom services with their configuration (no phone, no bridge)
    operator --status | --stop | --list
    op_norf               # operator, then no_rf (the bridge, from the no_rf repository)

The phone is started by hand: `dspcon` (c54x_exe), `qosmocon` (qosmo), `mobile`.
Each command prints its role in yellow at start.

## Neighbours

osmo-operator (`/opt/GSM/osmo-operator`) orchestrates the bench and finds this repository
through `OPERATOR_ROOT` (default: the clone next to it, else `/opt/GSM/operator`).
The bridge and the air: `no_rf`. The bench scripts: `scripts`.

Taken out of osmo-operator (`configs/`, `scripts/`, `lib/`, `operateur/`, `generate_configs.sh`,
the network patches, the « osmo-core » stage of its Dockerfile) on 2026-12-06, from its commit ac030f6.
