# AGENTS.md

Guidance for AI agents (and humans) working on this repository.

## What this project is

`samutev` launches/tears down Ubuntu test VMs (provider: multipass or GCP)
that come up as salt masterless minions, or as a salt master with minions.
Live-sync between host and VMs runs via mutagen; minion keys are pre-seeded
on the master (no manual key acceptance).

## Hard structural constraint

The runtime footprint is exactly **three files** - do not grow it without an
explicit decision by the maintainer:

| file | role |
|---|---|
| `samutev` | executable: argparse CLI + orchestration (phases, parallelism) |
| `samutev_lib.py` | everything else: config, cloud-init builder, providers, ssh, mutagen, state |
| `samutev.toml(.template)` | the only config file |

`tests/` and `.github/` are development-only and acceptable. Do not add
runtime dependencies beyond python>=3.11 stdlib + mutagen (host-side, via
`--install-mutagen`).

## Layout rules

- New logic goes into `samutev_lib.py` behind the existing seams:
  `Provider` (Multipass/Gcp), `Ssh`, `Mutagen`, `State`, `Config`.
  Provider-specific behaviour belongs in the provider subclass, never in
  `if provider == ...` branches in the executable.
- All subprocess calls go through `sl.run()` (no `shell=True`, honors
  `--dry-run` and timeouts).
- Errors are `AppError(msg, exit_code)`; raise with `fail()`. Keep the
  EXIT_* codes stable.
- The config is TOML only - never reintroduce "source the config" behavior.
- Cloud-init is built as a python dict and serialized with `json.dumps`
  (JSON is valid YAML); user extras are deep-merged from `[cloud_init]`.

## Environment gotchas (all actually bitten - check these first when debugging)

1. **multipass JSON**: `multipass info --format json` nests data under
   `info` (>=1.16) and `instance_info` (older). Handle both.
2. **MUTAGEN_SSH_PATH is a directory** that must contain `ssh`, `scp` and
   `sftp` executables - mutagen looks them up *inside* it. samutev writes
   wrappers to `~/.samutev/ssh/` (root, BatchMode, own known_hosts).
3. **Mutagen permissions**: default `portable` permissions strip group/other
   bits (644->600) -> the salt master reads files as user `salt` and breaks.
   Sessions must use `--permissions-mode=manual` with beta file/dir modes
   0644/0755 (beta only: never mutate host repo permissions).
4. **Mutagen does not create the parent of a sync root** - `/srv/salt` must
   exist in the VM before `sync create`; `start_sync` mkdirs it. A broken
   session still shows `Status: Watching for changes` - check
   `sync list -l` for "Transition problems" (samutev's `Mutagen.wait` does).
5. **A long-running mutagen daemon caches its environment** (SSH_AUTH_SOCK,
   MUTAGEN_SSH_PATH). `create_session` restarts+retries once on failure.
6. **cloud-init exit codes**: `cloud-init status --wait` exits rc=2 with
   `status: done` when there are recoverable warnings ("degraded"). Only
   missing `done` is fatal; an empty `write_files: []` and `apt.geoip` fail
   schema validation on modern cloud-init - don't emit them.
7. **salt CLI**: a comma target like `salt 'a,b' ...` is a single glob and
   matches nothing - use `salt -L 'a,b'` (exact ids). `salt-key -a` takes
   single ids, not comma lists.
8. **salt-key --gen-keys** performs file operations as the unprivileged
   `salt` user - the keys dir must be writable by it (we use
   /var/tmp/samutev-keys, mode 0777).
9. **salt-master/minion services are disabled in cloud-init** (`apt-mark
   hold` + `systemctl disable --now`); samutev enables/starts them in phase
   2. Master address is written there, never baked into cloud-init.
10. **ssh into VMs is BatchMode**: passphrase keys must be in the ssh-agent;
    the identity is auto-detected by matching `my_ssh_pub_key` against
    `~/.ssh/*.pub`.
11. **`--dry-run` flows end-to-end**: `run()` fakes an empty rc=0 result, so
    anything that parses command output (`wait_cloudinit` looking for
    `status: done`) needs an explicit `if DRY_RUN: return` - otherwise the
    preview dies midway.
12. **multipass reuses the IPs of deleted VMs**: `~/.samutev/known_hosts`
    then holds an old host key for a new VM's IP and `accept-new` *rejects*
    it ("REMOTE HOST IDENTIFICATION HAS CHANGED" - looks like a hang in
    "Waiting for ssh"). `Ssh.purge_host_key` is called when bootstrapping a
    launched VM and on `-d`; samutev fully owns that known_hosts file, so
    purging is safe.

## Orchestration invariants

- Bootstrap is a *rolling queue* (ThreadPoolExecutor, FIFO): at most
  `max_parallel` VMs (default 2 multipass / 8 gcp, `[vm] max_parallel`,
  `--parallel N`) run their **heavy** work per VM - `launch -> cloud-init
  wait -> /srv/salt + sync sessions + first sync` - one slot spans all of
  it, that is what keeps the host from saturating. With `-s` the master is
  enqueued first. No batch barriers, no uncapped parallel launch.
- cloud-init only bootstraps (users/ssh keys/CA certs/salt packages);
  nothing master-related may move into it.
- Cheap work is uncapped and event-gated: master phase = start salt-master
  + pre-seed keys (does NOT wait for minions); minion setup = waits on a
  `threading.Event` for the master phase, then config/keys/start; finally
  `salt -L ... test.ping`.
- Minions get their mutagen sessions in their own bootstrap phase - all VM
  roles (master/minion/masterless) sync; do not move sync back to a
  master-only or end-of-run step.
- `salt_state_repos`/`salt_pillar_repos` are lists: each repo = one mutagen
  session (`/srv/salt/<name>`) + one `file_roots`/`pillar_roots` entry.
  Precedence: `localstore` (states) / `salt-dev-pillars` (pillars) first,
  then the repos in config order. The old singular keys must keep failing
  with a clear error in `_extract()` - do not silently accept them.
- `Timings` records per-VM stage seconds from every phase and prints the
  table at the end of `-s`/`-n` - keep new stages wired into it.
- Pre-seeding must stay idempotent: existing accepted keys for an id are
  deleted (`salt-key -d`) and regenerated, so re-adding an id works.
- Everything recorded in `~/.samutev/state.json` (ips, roles, mutagen
  session names); `-d` must clean up VM, sessions and reserved GCP addresses.
- GCP reserves a static internal address `<vm>-samutev` before launch and
  releases it on delete.

## Working on the code

    pytest tests/ -q
    ruff check samutev samutev_lib.py tests/
    mypy --ignore-missing-imports samutev samutev_lib.py
    ./samutev --config <toml> --dry-run -s 'm1 v1'    # preview without touching VMs
    ./samutev --config <toml> --print-config [--profile NAME] [--provider X]
        # print the final merged config as TOML (base + profile + overrides,
        # via samutev_lib.dump_config) - the output is itself a valid samutev.toml

CI (`.github/workflows/tests.yml`) runs the three checks above on 3.12.

### Live testing (multipass VMs on your own machine)

- Prefer disposable VM names; always clean up afterwards:
  `./samutev -d '<all vms>'` plus leftover mutagen sessions
  (`MUTAGEN_DATA_HOME=~/.samutev/mutagen mutagen sync list` / `terminate`).
- With `two-way-resolved` sync, deleting files *inside* a synced VM dir
  propagates to the host repo - never delete content under `/srv/salt`
  in a live VM unless you mean it.
- Useful probes: `mutagen sync list -l`, VM side
  `cloud-init status --long`, master logs `/var/log/salt/master`,
  minion logs `/var/log/salt/minion`.

## Compatibility notes

- `$PROVIDER` env var and the `-n/-s/-d/-l/-r` CLI spellings from the bash
  version must keep working.
- Old `samutev.conf` files are converted via `./samutev --migrate`; the
  CLOUDINIT_* blobs map to `[cloud_init]`/`[devpillars]` (usually nothing
  needs migrating - samutev generates them).
- `~/.samutev/` (env `SAMUTEV_HOME`) is samutev-owned: `bin/mutagen` +
  agents payload, `ssh/` wrappers, `ssh.config`, `known_hosts`,
  `mutagen/` (MUTAGEN_DATA_HOME), `state.json`.
