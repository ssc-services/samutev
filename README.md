# Table of content

<!-- TOC -->

- [Table of content](#table-of-content)
- [1. samutev: Salt Multipass Test Vm's](#1-samutev-salt-multipass-test-vms)
  - [1.1. requirements](#11-requirements)
  - [1.2. installation](#12-installation)
  - [1.3. configuration](#13-configuration)
  - [1.4. usage](#14-usage)
  - [1.5. how it works](#15-how-it-works)
    - [1.5.1. bootstrap queue](#151-bootstrap-queue)
    - [1.5.2. live sync (mutagen)](#152-live-sync-mutagen)
    - [1.5.3. minion keys](#153-minion-keys)
    - [1.5.4. directories](#154-directories)
    - [1.5.5. state / data directory](#155-state--data-directory)
  - [1.6. vm defaults](#16-vm-defaults)
    - [multipass](#multipass)
    - [gcp](#gcp)
  - [1.7. performance](#17-performance)
    - [multipass](#multipass-1)
    - [gcp](#gcp-1)
  - [1.8. development](#18-development)
  - [1.9. troubleshooting](#19-troubleshooting)

<!-- /TOC -->

# 1. samutev: Salt Multipass Test Vm's

samutev helps you to deploy local test vm's quickly - either on your machine
via [multipass](https://multipass.run) or in the cloud via Google Cloud (gcp).

Test-vm's can be deployed either as masterless minion or as a master with
minions. The resulting test-vm's are preconfigured with working saltstack.
Inside the test-vm's the salt directories are [live-synced](#152-live-sync-mutagen)
to /srv/salt/*, so state/pillar edits on the host are immediately testable
inside the vm's.

Layout: one executable (`samutev`), one library (`samutev_lib.py`) and one
config file (`samutev.toml`).

## 1.1. requirements

- __python__ 3.11 or newer (on ubuntu 22.04: `apt install python3.11` or newer)
- a [salt-repo-base-directory ($salt_base)](#13-configuration) with cloned repos `salt-states` and `salt-pillars` of your project inside
- __ubuntu__ 22.04 or newer as host
- __multipass__ (`apt install snapd; snap install multipass`)
- enough __space__ for created vm-disks in `/var`
- enough __memory__ for created vm's - according to application needs
- __internet__ connection (for things like package install)
- __mutagen__ for the [live sync](#152-live-sync-mutagen) - one-time install with `samutev --install-mutagen`
- a __working ssh key setup__ for `my_ssh_pub_key`: everything samutev does runs non-interactive (ssh BatchMode), so a passphrase-protected private key must be loaded in the ssh-agent (`ssh-add`), or the key file must be passphrase-free / given via `ssh_private_key`
- In case of a __vmware-vm__ as multipass host, following settings are needed:  
  ![settings vmware-vm](images/vmware_setting.png)
- In case you want to use __"Google Cloud"__ as a provider backend you need:
  - An account and a project in GCP (with allocated budget)
  - The gcloud cli utility installed (`snap install google-cloud-sdk --classic`)
  - Gcloud configured to use the correct account/project (core/account property): (`gcloud init`)

## 1.2. installation

```bash
git clone <this repo> && cd samutev
cp samutev.toml.template samutev.toml      # then edit it, see next section
./samutev --install-mutagen                # one-time, downloads pinned+checksummed binary
```

Coming from the old bash version? Convert your `samutev.conf`:

```bash
./samutev --migrate samutev.conf           # writes samutev.toml next to it
```

(The old CLOUDINIT_* blobs are not migrated - put additional cloud-config
under `[cloud_init]` instead.)

## 1.3. configuration

samutev searches `samutev.toml` in: `--config <FILE>`, current directory,
`~/.config/samutev/`, next to the executable. The most important settings:

1. `salt_base`  
   directory of your salt project, where the git repos `salt-states` and `salt-pillars` reside
2. `my_ssh_pub_key`  
   deployed to `root` and to the user `user` in each vm; samutev reaches every vm via ssh, so this is mandatory
3. `salt_version`  
   salt master/minion version installed via apt (also added to `apt-mark hold`). Defaults to 3006.28
4. `salt_state_repos` / `salt_pillar_repos`  
   lists of repo directory names inside `$salt_base`. Defaults to `["salt-states"]` / `["salt-pillars"]`; every repo is live-synced to `/srv/salt/<name>` and served by the master - earlier entries win for same-named states/pillars, `localstore` and `salt-dev-pillars` override all repos
5. `trusted_ca_certs`  
   absolute paths of PEM CA files that become trusted CAs inside every vm; only the paths go into the config, the certificates themselves stay outside of git
6. `[sync]`  
   [live sync](#152-live-sync-mutagen) mode per directory, defaults to `two-way-resolved`
7. `[vm]`, `[gcp]`, `[timeouts]`  
   resource defaults, gcp zone etc. - see comments in the template
8. `[profiles.<name>]`  
   optional project profiles, selected with `--profile <name>`

Provider selection: `provider` in the config, overridden by `--provider` or `$PROVIDER`.

## 1.4. usage

```bash
samutev -h                                     show help with all options

samutev -n  testvm                             launch new testvm            as masterless minion
samutev -n 'testvm1 testvm2 testvm3'           launch multiple new testvms  as masterless minions
samutev -n 'testvm1:c2:m1:d3 testvm2:c4:m2'    ... with special settings for cpu, memory and disk:
                                                 - testvm1 with: c2 => 2 cpu, m1 => 1GB memory and d3 => 3GB disk
                                                 - testvm2 with: c4 => 4 cpu, m2 => 2GB memory
                                               (defaults from [vm], shown by -h)
samutev -n  newvm --master salt-master1        launch newvm as minion of the existing salt-master1
samutev -s 'salt-master1 testvm1 testvm2'      launch a saltmaster with new testvms (first vm = saltmaster, min. 2 vms)
samutev -d  testvm                             delaunch/delete testvm
samutev -d 'testvm1 testvm2 testvm3'           delaunch/delete multiple testvms
samutev -l                                     list vms
samutev --releases                             list available ubuntu lts releases

samutev -r 24.04 -n testvm                     launch based on a specific release (version, codename or 'lts' = default)
```

Further options: `--provider multipass|gcp`, `--config`, `--profile`,
`--parallel N` (vms bootstrapped at the same time, see [vm defaults](#16-vm-defaults)),
`--releases` (available ubuntu lts releases),
`--dry-run` (show the provider/mutagen/ssh commands instead of running them).

GCP works exactly like multipass, just prefix with `--provider gcp` (or set it
in the config).

## 1.5. how it works

### 1.5.1. bootstrap queue

1. __preflight:__ config/dependency/name-collision checks, image resolution,
   reserved static internal IPs (gcp)
2. __rolling bootstrap queue:__ at most `max_parallel` vms (default 2 for
   multipass, 8 for gcp - `[vm] max_parallel` / `--parallel N`) run their
   heavy work at the same time: launch -> cloud-init (which only bootstraps
   user/ssh-keys/CA-certs and installs the salt packages) ->
   [start live sync](#152-live-sync-mutagen). The next vm starts as soon as
   *any* slot frees up (no waiting in batches); with `-s` the master is
   always first in the queue. The cap matters because on multipass all that
   work happens on *your* host: launch every vm at once and they saturate
   its cpu/disk, making the whole run no faster while the host stalls.
3. __cheap steps run as soon as possible:__ the master starts salt-master and
   [pre-seeds the minion keys](#153-minion-keys) the moment it is up
   (without waiting for the minions); each minion gets its config/keys and
   starts salt-minion as soon as it *and* the master are ready; finally
   `salt -L ... test.ping` verifies everything.
4. a __timings table__ (launch / cloud-init / sync / master / keys / minion
   per vm) is printed at the end, so you can see where a run really spends
   its time.

### 1.5.2. live sync (mutagen)

Every configured repo from `salt_state_repos` / `salt_pillar_repos`, plus
`salt-dev-pillars` and `localstore`, are synced between host and every vm
(master, minions and masterless ones) with [mutagen](https://mutagen.io).
The mutagen binary and
its agent payload live
on the __host__, the agent is pushed to the vms over ssh - the vms never
download anything. Sessions survive vm reboots and are cleaned up on `-d`.

Default mode is `two-way-resolved`: changes on both sides are synced, but on
conflicts the __host (your repo) wins__. Note that this also means deleting
files inside the vm propagates to the host. Per-directory overrides (e.g.
`one-way-replica` to make a repo read-only in the vm) go into `[sync.modes]`.
`.git` is ignored by default.

Useful commands: `mutagen sync list` (status), `mutagen daemon stop` (pause).

### 1.5.3. minion keys

No polling and no blanket key acceptance: samutev generates the key pair of
each minion __on the master__ (`salt-key --gen-keys`), installs the public key
directly into `/etc/salt/pki/master/minions/<id>` (pre-accepted) and pushes the
private key plus the master's public key to the minion over ssh. Adding a
minion to an already running master later works via `-n newvm --master <name>`;
if pre-seeding is not possible samutev falls back to targeted `salt-key -a`.

### 1.5.4. directories

In configured `$salt_base` two directories will be created, if not already there:

- `localstore/` - configured as `file_roots`  
   place to put states or binaries - outside of git repos
- `salt-dev-pillars/devpillars.sls` - configured as `pillar_roots`  
   place to put your dev-pillars - outside of git repos

The salt master and masterless minions are configured with `state_output: changes_id`,
so state runs only print states with changes or errors in full.

### 1.5.5. state / data directory

`~/.samutev/` (override with `$SAMUTEV_HOME`) holds the state of launched vms
(`state.json`), the samutev-owned ssh config/known_hosts (host keys are
recorded with `accept-new`), the mutagen binary and its session data.

## 1.6. vm defaults

### multipass

type          | default
--------------|--------
cpu           | 2
memory        | 1 (GB)
disk          | 4 (GB)
max_parallel  | 2 (vms bootstrapped at the same time)

1 GB memory is tight for a salt master, consider e.g. `-s 'salt-master1:m2 testvm1'`.

### gcp

machine types are derived from cpu/memory as e2 custom types (falling back to
`FALLBACK_GCP_MACH_TYPE` if not mappable), each vm gets a reserved static
internal IP and keeps its external IP.

type          | default
--------------|--------
cpu           | 2
memory        | 1 (GB)
disk          | 10 (GB, gcp minimum)
max_parallel  | 8 (gcp vms run elsewhere, full parallelism is free)

## 1.7. performance

measured times for creating 4 vms, 1 salt-master and 3 minions:  
`samutev -s "project-master project-app project-db project-web"`  

### multipass

environment                 | time      | samutev style
----------------------------|-----------|--------------
vm Testcluster (4GB RAM)    | 10:49 min | old
Lenovo x390 (16GB RAM)      | 04:27 min | old
Lenovo T14 G1 AMD (32GB RAM)| 03:45 min | old
Lenovo P53 (32GB RAM)       | 03:31 min | old
Lenovo T14 G5 AMD (32GB RAM)| 02:09 min | new

old = bash, sequential  
new = python with all 4 vms bootstrapped at once - fastest wall time on that
machine, but the host was near saturation while they installed salt

wall time is printed as `alltogether:` after every run, the per-vm timings
table shows where it went.

why not just launch everything in parallel? the overlap that saves time is
boot/launch *latency*; the cloud-init installs are cpu/disk *throughput* work
on your host - unlimited parallelism just splits the same throughput and
stalls the machine. hence the default `max_parallel = 2`: compare it against
`--parallel 1` and `--parallel 4` on your hardware and keep what the timings
table says is best.

### gcp

environment | time
------------|------
google cloud| 05:38

on gcp the bootstrapping happens on google's machines, so there `max_parallel`
is only a cap against quota - the default of 8 boots all vms in parallel.

## 1.8. development

```bash
pytest tests/ -q                                   # unit tests
ruff check samutev samutev_lib.py tests/           # linting
mypy --ignore-missing-imports samutev samutev_lib.py
```

CI runs all three on every push/PR.

## 1.9. troubleshooting

| symptom                                                                                          | fix                                                                                                                                                                                                                       |
| ------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ssh ... Permission denied (publickey)`                                                          | your private key is passphrase-protected and not in the ssh-agent (samutev runs ssh in BatchMode): `ssh-add`, or set `ssh_private_key` in the config                                                                      |
| mutagen sessions stuck `Disconnected` after a samutev/machine restart                            | `mutagen daemon stop` and rerun the last samutev command (the daemon then starts with a fresh environment)                                                                                                                |
| mutagen uses wrong ssh key                                                                       | samutev points mutagen at its own ssh wrapper/config (`~/.samutev/ssh/ssh`, `~/.samutev/ssh.config`) - check `mutagen daemon stop` if an old daemon keeps running with stale env                                          |
| a vm from an aborted run blocks the name                                                         | `./samutev -d <name>` (or `multipass delete --purge` / `gcloud ... delete` directly)                                                                                                                                      |
| salt can't read files under /srv/salt (PermissionError) or states/pillars are empty              | the mutagen session was created by an old samutev version with wrong permission handling - delete the vm(s) and launch again (or terminate the sessions and wipe /srv/salt/* in the vm so the sync re-creates everything) |
| `Waiting for ssh on <ip>...` never ends / ssh complains `REMOTE HOST IDENTIFICATION HAS CHANGED` | multipass reused the ip of a deleted vm and an old key is stored in `~/.samutev/known_hosts` - samutev purges that on launch and delete, to repair by hand: `ssh-keygen -f ~/.samutev/known_hosts -R <ip>`                |
