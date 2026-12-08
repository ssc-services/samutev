#
# samutev library - helpers for launching/tearing down test VMs with
# masterless minions or a salt master with minions (providers: multipass, gcp)
#
# 2026-12-04 RO  python rewrite (was a bash script)
#
# This file is imported by the 'samutev' executable, it has no own entry point.
# Requires python >= 3.11 (tomllib).

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

try:
    import tomllib
except ModuleNotFoundError:  # python < 3.11
    tomllib = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# constants / exit codes

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_CONFIG = 2
EXIT_DEPENDENCY = 3
EXIT_RUNTIME = 4

DEFAULT_TIMEOUTS = {
    "ssh": 600,           # wait until ssh into a fresh vm works
    "cloudinit": 900,     # wait until cloud-init has finished
    "first_sync": 300,    # wait until the first mutagen sync has completed
    "minions": 600,       # wait for minions to answer test.ping
}

GCP_MINIMUM_DISK = 10

# bootstrap as many vms at once as the bottleneck allows: multipass vms run
# on this host and saturate its cpu/disk during cloud-init, gcp vms don't
DEFAULT_MAX_PARALLEL = {"multipass": 2, "gcp": 8}

VM_NAME_RE = re.compile(r"^[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$")

SYNC_MODES = ("one-way-safe", "one-way-replica", "two-way-safe", "two-way-resolved")

DEV_PILLARS_DIR = "salt-dev-pillars"
LOCALSTORE_DIR = "localstore"

DEV_PILLARS_TOP = "base:\n  '*':\n    - devpillars\n"
DEV_PILLARS = 'test:\n  pillar:\n    key: "testvalue"\n'

MUTAGEN_VERSION = "0.18.1"
# sha256 of the release tarballs (verified downloads, v0.18.1)
MUTAGEN_SHA256 = {
    "amd64": "7735286c778cc438418209f24d03a64f3a0151c8065ef0fe079cfaf093af6f8f",
    "arm64": "bcba735aebf8cbc11da9b3742118a665599ac697fa06bc5751cac8dcd540db8a",
}

SALT_APT_SOURCE = (
    "deb [signed-by=$KEY_FILE] "
    "https://packages.broadcom.com/artifactory/saltproject-deb/ stable main"
)

SALT_APT_PGP_KEY = """\
-----BEGIN PGP PUBLIC KEY BLOCK-----

mQGNBGPazmABDAC6qc2st6/Uh/5AL325OB5+Z1XMFM2HhQNjB/VcYbLvcCx9AXsU
eaEmNPm6OY3p5+j8omjpXPYSU7DUQ0lIutuAtwkDMROH7uH/r9IY7iu88S6w3q89
bgbnqhu4mrSik2RNH2NqEiJkylz5rwj4F387y+UGH3aXIGryr+Lux9WxfqoRRX7J
WCf6KOaduLSp9lF4qdpAb4/Z5yExXtQRA9HULSJZqNVhfhWInTkVPw+vUo/P9AYv
mJVv6HRNlTb4HCnl6AZGcAYv66J7iWukavmYKxuIbdn4gBJwE0shU9SaP70dh/LT
WqIUuGRZBVH/LCuVGzglGYDh2iiOvR7YRMKf26/9xlR0SpeU/B1g6tRu3p+7OgjA
vJFws+bGSPed07asam3mRZ0Y9QLCXMouWhQZQpx7Or1pUl5Wljhe2W84MfW+Ph6T
yUm/j0yRlZJ750rGfDKA5gKIlTUXr+nTvsK3nnRiHGH2zwrC1BkPG8K6MLRluU/J
ChgZo72AOpVNq9MAEQEAAbQ5U2FsdCBQcm9qZWN0IFBhY2thZ2luZyA8c2FsdHBy
b2plY3QtcGFja2FnaW5nQHZtd2FyZS5jb20+iQHSBBMBCAA8FiEEEIV//dP5Hq5X
eiHWZMu8gXPXaz8FAmPazmACGwMFCwkIBwIDIgIBBhUKCQgLAgQWAgMBAh4HAheA
AAoJEGTLvIFz12s/yf0L/jyP/LfduA4DwpjKX9Vpk26tgis9Q0I54UerpD5ibpTA
krzZxK1yFOPddcOjo+Xqg+I8aA+0nJkf+vsfnRgcpLs2qHZkikwZbPduZwkNUHX7
6YPSXTwyFlzhaRycwPtvBPLFjfmjjjTi/aH4V/frfxfjH/wFvH/xiaiFsYbP3aAP
sJNTLh3im480ugQ7P54ukdte2QHKsjJ3z4tkjnu1ogc1+ZLCSZVDxfR4gLfE6GsN
YFNd+LF7+NtAeJRuJceXIisj8mTQYg+esTF9QtWovdg7vHVPz8mmcsrG9shGr+G9
iwwtCig+hAGtXFAuODRMur9QfPlP6FhJw0FX/36iJ2p6APZB0EGqn7LJ91EyOnWv
iRimLLvlGFiVB9Xxw1TxnQMNj9jmB1CA4oNqlromO/AA0ryh13TpcIo5gbn6Jcdc
fD4Rbj5k+2HhJTkQ78GpZ0q95P08XD2dlaM2QxxKQGqADJOdV2VgjB2NDXURkInq
6pdkcaRgAKme8b+xjCcVjLkBjQRj2s5gAQwAxmgflHInM8oKQnsXezG5etLmaUsS
EkV5jjQFCShNn9zJEF/PWJk5Df/mbODj02wyc749dSJbRlTY3LgGz1AeywOsM1oQ
XkhfRZZqMwqvfx8IkEPjMvGIv/UI9pqqg/TY7OiYLEDahYXHJDKmlnmCBlnU96cL
yh7a/xY3ZC20/JwbFVAFzD4biWOrAm1YPpdKbqCPclpvRP9N6nb6hxvKKmDo7MqS
uANZMaoqhvnGazt9n435GQkYRvtqmqmOvt8I4oCzV0Y39HfbCHhhy64HSIowKYE7
YWIujJcfoIDQqq2378T631BxLEUPaoSOV4B8gk/Jbf3KVu4LNqJive7chR8F1C2k
eeAKpaf2CSAe7OrbAfWysHRZ060bSJzRk3COEACk/UURY+RlIwh+LQxEKb1YQueS
YGjxIjV1X7ScyOvam5CmqOd4do9psOS7MHcQNeUbhnjm0TyGT9DF8ELoE0NSYa+J
PvDGHo51M33s31RUO4TtJnU5xSRb2sOKzIuBABEBAAGJAbYEGAEIACAWIQQQhX/9
0/kerld6IdZky7yBc9drPwUCY9rOYAIbDAAKCRBky7yBc9drP8ctC/9wGi01cBAW
BPEKEnfrKdvlsaLeRxotriupDqGSWxqVxBVd+n0Xs0zPB/kuZFTkHOHpbAWkhPr+
hP+RJemxCKMCo7kT2FXVR1OYej8Vh+aYWZ5lw6dJGtgo3Ebib2VSKdasmIOI2CY/
03G46jv05qK3fP6phz+RaX+9hHgh1XW9kKbdkX5lM9RQSZOof3/67IN8w+euy61O
UhNcrsDKrp0kZxw3S+b/02oP1qADXHz2BUerkCZa4RVK1pM0UfRUooOHiEdUxKKM
DE501hwQsMH7WuvlIR8Oc2UGkEtzgukhmhpQPSsVPg54y9US+LkpztM+yq+zRu33
gAfssli0MvSmkbcTDD22PGbgPMseyYxfw7vuwmjdqvi9Z4jdln2gyZ6sSZdgUMYW
PGEjZDoMzsZx9Zx6SO9XCS7XgYHVc8/B2LGSxj+rpZ6lBbywH88lNnrm/SpQB74U
4QVLffuw76FanTH6advqdWIqtlWPoAQcEkKf5CdmfT2ei2wX1QLatTs=
=ZKPF
-----END PGP PUBLIC KEY BLOCK-----
"""

# ---------------------------------------------------------------------------
# basics


class AppError(Exception):
    """fatal error, the exit code is shown to the caller."""

    def __init__(self, message: str, code: int = EXIT_RUNTIME) -> None:
        super().__init__(message)
        self.code = code


def info(msg: str) -> None:
    print(msg)


def warn(msg: str) -> None:
    print(f"WARNING: {msg}", file=sys.stderr)


def fail(msg: str, code: int = EXIT_RUNTIME) -> NoReturn:
    raise AppError(f"ERROR: {msg}", code)


DRY_RUN = False


def set_dry_run(value: bool) -> None:
    global DRY_RUN
    DRY_RUN = value


def run(
    cmd: list[str],
    *,
    check: bool = True,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    stdin: str | None = None,
    capture: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell; never interpolates user input into a shell."""
    if DRY_RUN:
        info(f"$ {shlex.join(cmd)}")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            input=stdin,
            capture_output=capture,
            text=True,
            env=env,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise AppError(f"command timed out after {timeout}s: {shlex.join(cmd)}") from exc
    except FileNotFoundError as exc:
        raise AppError(f"command not found: {cmd[0]}", EXIT_DEPENDENCY) from exc
    if check and proc.returncode != 0:
        details = (proc.stderr or proc.stdout or "").strip() if capture else ""
        raise AppError(
            f"command failed (exit {proc.returncode}): {shlex.join(cmd)}"
            + (f"\n{details}" if details else "")
        )
    return proc


def which_or_fail(binary: str, hint: str) -> str:
    path = shutil.which(binary)
    if not path:
        fail(f"please install {binary} => {hint}", EXIT_DEPENDENCY)
    return path


# ---------------------------------------------------------------------------
# vm specs


@dataclass
class VmSpec:
    name: str
    cpu: int
    memory: float
    disk: int


def parse_vm_spec(spec: str, cpu: int, memory: float, disk: int) -> VmSpec:
    """Parse '<name>[:c<cpu>[:m<mem>[:d<disk>]]]' into a VmSpec."""
    parts = spec.split(":")
    name = parts[0]
    if not VM_NAME_RE.match(name):
        fail(
            f"invalid vm name '{name}' - allowed: lowercase letters, digits and '-', "
            "starting with a letter, max 63 chars",
            EXIT_USAGE,
        )
    vals: dict[str, str | None] = {"c": None, "m": None, "d": None}
    for opt in parts[1:]:
        m = re.fullmatch(r"([cmd])([0-9]+(?:\.[0-9]+)?)", opt)
        if not m or vals[m[1]] is not None:
            fail(
                f"invalid resource setting '{opt}' in '{spec}' "
                "(expected e.g. myvm:c2:m1:d3)",
                EXIT_USAGE,
            )
        vals[m[1]] = m[2]
    try:
        cpu_v = int(vals["c"]) if vals["c"] else cpu
        mem_v = float(vals["m"]) if vals["m"] else memory
        disk_v = int(vals["d"]) if vals["d"] else disk
    except ValueError:
        fail(f"invalid resource settings in '{spec}' (cpu/disk must be integers)", EXIT_USAGE)
    if cpu_v < 1 or mem_v <= 0 or disk_v < 1:
        fail(f"invalid resource settings in '{spec}' (need cpu>=1, mem>0, disk>=1)", EXIT_USAGE)
    return VmSpec(name=name, cpu=cpu_v, memory=mem_v, disk=disk_v)


def parse_vm_list(specs: str, cpu: int, memory: float, disk: int) -> list[VmSpec]:
    return [parse_vm_spec(s, cpu, memory, disk) for s in specs.split()]


# ---------------------------------------------------------------------------
# configuration


def deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """Return base with extra merged in (nested dicts merged, extra wins)."""
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


@dataclass
class Config:
    path: Path | None = None
    salt_base: str = ""
    provider: str = "multipass"
    salt_version: str = "3006.28"
    salt_state_repos: list[str] = field(default_factory=lambda: ["salt-states"])
    salt_pillar_repos: list[str] = field(default_factory=lambda: ["salt-pillars"])
    trusted_ca_certs: list[str] = field(default_factory=list)
    my_ssh_pub_key: str = ""
    ssh_private_key: str = ""
    # vm defaults
    cpu: int = 2
    memory: float = 1.0
    disk_multipass: int = 4
    disk_gcp: int = GCP_MINIMUM_DISK
    max_parallel: int | None = None  # None -> DEFAULT_MAX_PARALLEL[provider]
    locale: str = "en_US.UTF-8"
    keyboard: str = "de"
    username: str = "user"
    # gcp
    gcp_zone: str = "europe-west4-a"
    fallback_machine_type: str = "e2-micro"
    # sync
    sync_default_mode: str = "two-way-resolved"
    sync_ignore: list[str] = field(default_factory=list)
    sync_modes: dict[str, str] = field(default_factory=dict)
    # raw cloud-init extras (deep-merged into the generated cloud-config)
    cloud_init: dict[str, Any] = field(default_factory=dict)
    devpillars_top: str = DEV_PILLARS_TOP
    devpillars: str = DEV_PILLARS
    timeouts: dict[str, int] = field(
        default_factory=lambda: dict(DEFAULT_TIMEOUTS)
    )

    def timeout(self, name: str) -> int:
        return int(self.timeouts.get(name, DEFAULT_TIMEOUTS[name]))

    def all_repos(self) -> list[str]:
        """All configured state + pillar repo directory names."""
        return [*self.salt_state_repos, *self.salt_pillar_repos]

    def sync_dirs(self) -> list[tuple[str, str, str]]:
        """[(name, host src path, vm dst path)] of the directories to sync."""
        names = [
            *self.salt_state_repos,
            *self.salt_pillar_repos,
            DEV_PILLARS_DIR,
            LOCALSTORE_DIR,
        ]
        result = []
        for name in names:
            result.append((name, str(Path(self.salt_base) / name), f"/srv/salt/{name}"))
        return result

    def vm_defaults(self) -> tuple[int, float, int]:
        disk = self.disk_gcp if self.provider == "gcp" else self.disk_multipass
        return (self.cpu, self.memory, disk)

    def parallel_limit(self) -> int:
        """How many vms may be bootstrapped (launch+cloud-init+sync) at the
        same time. Locally running vms (multipass) compete with the host for
        cpu/disk, so the default is small; gcp vms run elsewhere, so full
        parallelism is free there."""
        if self.max_parallel:
            return self.max_parallel
        return DEFAULT_MAX_PARALLEL.get(self.provider, 8)


def find_config_file(explicit: str | None, script_dir: Path) -> Path:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            fail(f"config file '{path}' not found", EXIT_CONFIG)
        return path
    candidates = [
        Path.cwd() / "samutev.toml",
        Path.home() / ".config" / "samutev" / "samutev.toml",
        script_dir / "samutev.toml",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    fail(
        "no samutev.toml found - copy samutev.toml.template to samutev.toml "
        "and adjust it (or use --config)",
        EXIT_CONFIG,
    )
    raise AssertionError  # unreachable


def _extract(cfg: dict[str, Any]) -> dict[str, Any]:
    """Flatten the TOML sections into Config kwargs.
    (config field, toml section, toml key) - flat keys at top level (merged
    in from a profile section) win over the section values."""
    mapping = [
        ("salt_base", "samutev", "salt_base"),
        ("provider", "samutev", "provider"),
        ("salt_version", "samutev", "salt_version"),
        ("salt_state_repos", "samutev", "salt_state_repos"),
        ("salt_pillar_repos", "samutev", "salt_pillar_repos"),
        ("trusted_ca_certs", "samutev", "trusted_ca_certs"),
        ("my_ssh_pub_key", "samutev", "my_ssh_pub_key"),
        ("ssh_private_key", "samutev", "ssh_private_key"),
        ("cpu", "vm", "cpu"),
        ("memory", "vm", "memory"),
        ("disk_multipass", "vm", "disk_multipass"),
        ("disk_gcp", "vm", "disk_gcp"),
        ("max_parallel", "vm", "max_parallel"),
        ("locale", "vm", "locale"),
        ("keyboard", "vm", "keyboard"),
        ("username", "vm", "username"),
        ("gcp_zone", "gcp", "zone"),
        ("fallback_machine_type", "gcp", "fallback_machine_type"),
        ("sync_default_mode", "sync", "default_mode"),
        ("sync_ignore", "sync", "ignore"),
        ("sync_modes", "sync", "modes"),
    ]
    kwargs: dict[str, Any] = {}
    for old_key, new_key in (
        ("salt_state_repo", "salt_state_repos"),
        ("salt_pillar_repo", "salt_pillar_repos"),
    ):
        if old_key in cfg or old_key in cfg.get("samutev", {}):
            fail(
                f"'{old_key}' is no longer supported - use "
                f"'{new_key} = [\"...\"]' instead",
                EXIT_CONFIG,
            )
    for cfg_key, section, toml_key in mapping:
        if cfg_key in cfg:
            kwargs[cfg_key] = cfg[cfg_key]
        elif toml_key in cfg.get(section, {}):
            kwargs[cfg_key] = cfg[section][toml_key]
    if "timeouts" in cfg:
        kwargs["timeouts"] = deep_merge(dict(DEFAULT_TIMEOUTS), cfg["timeouts"])
    if "cloud_init" in cfg:
        kwargs["cloud_init"] = cfg["cloud_init"]
    if "devpillars" in cfg:
        kwargs["devpillars_top"] = cfg["devpillars"].get("top", DEV_PILLARS_TOP)
        kwargs["devpillars"] = cfg["devpillars"].get("content", DEV_PILLARS)
    return kwargs


def load_config(path: Path, profile: str | None = None) -> Config:
    if tomllib is None:
        fail("python >= 3.11 is required (missing tomllib)", EXIT_DEPENDENCY)
    data = tomllib.loads(path.read_text())
    profiles = data.pop("profiles", {})
    if profile:
        if profile not in profiles:
            fail(f"unknown profile '{profile}' (known: {', '.join(sorted(profiles)) or 'none'})", EXIT_CONFIG)
        data = deep_merge(data, profiles[profile])
    kwargs = _extract(data)
    salt_base = str(kwargs.get("salt_base", "") or "")
    kwargs["salt_base"] = str(Path(salt_base).expanduser()) if salt_base else ""
    try:
        cfg = Config(path=path, **kwargs)
    except TypeError as exc:
        fail(f"invalid option in {path}: {exc}", EXIT_CONFIG)
    if cfg.provider not in ("multipass", "gcp"):
        fail(f"invalid provider '{cfg.provider}' (valid: multipass, gcp)", EXIT_CONFIG)
    if cfg.max_parallel is not None and (
        not isinstance(cfg.max_parallel, int) or isinstance(cfg.max_parallel, bool) or cfg.max_parallel < 1
    ):
        fail(f"invalid max_parallel '{cfg.max_parallel}' (integer >= 1)", EXIT_CONFIG)
    for mode in [cfg.sync_default_mode, *cfg.sync_modes.values()]:
        if mode not in SYNC_MODES:
            fail(f"invalid sync mode '{mode}' (valid: {', '.join(SYNC_MODES)})", EXIT_CONFIG)
    validate_repos(cfg)
    if not cfg.salt_base:
        fail(f"salt_base is not configured in {path}", EXIT_CONFIG)
    return cfg


def validate_repos(cfg: Config) -> None:
    """Repo lists must be lists of plain directory names, unique and not
    colliding with the generated salt-dev-pillars/localstore dirs (each repo
    becomes a mutagen session name and a /srv/salt/<name> sync target)."""
    seen = {DEV_PILLARS_DIR, LOCALSTORE_DIR}
    for attr in ("salt_state_repos", "salt_pillar_repos"):
        value = getattr(cfg, attr)
        if not isinstance(value, list):
            fail(f"{attr} must be a list of repo directory names", EXIT_CONFIG)
        for name in value:
            if not isinstance(name, str) or not name or "/" in name or name in {".", ".."}:
                fail(
                    f"invalid {attr} entry {name!r} (must be a plain directory "
                    "name inside salt_base, without '/')",
                    EXIT_CONFIG,
                )
            if name in seen:
                fail(f"repo '{name}' configured more than once", EXIT_CONFIG)
            seen.add(name)


def dump_config(cfg: Config, profile: str | None = None) -> str:
    """Render the resolved config as TOML (for --print-config). The output is
    a valid samutev.toml showing exactly what a run would use."""

    def toml_key(key: str) -> str:
        return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)

    def toml_value(value: Any) -> str:
        # json.dumps would break nested dicts: TOML inline tables use '=', not ':'
        if isinstance(value, dict):
            return "{" + ", ".join(f"{toml_key(k)} = {toml_value(v)}" for k, v in value.items()) + "}"
        if isinstance(value, list):
            return "[" + ", ".join(toml_value(v) for v in value) + "]"
        return json.dumps(value, ensure_ascii=False)

    def emit(section: str, pairs: list[tuple[str, Any]]) -> list[str]:
        body = [
            f"{toml_key(key)} = {toml_value(value)}"
            for key, value in pairs
            if value is not None
        ]
        if not body:
            return []
        return ["", f"[{section}]", *body]

    header = f"# config: {cfg.path or '(defaults)'}"
    if profile:
        header += f" (profile: {profile})"
    lines = [header]
    lines += emit("samutev", [
        ("salt_base", cfg.salt_base),
        ("provider", cfg.provider),
        ("salt_version", cfg.salt_version),
        ("salt_state_repos", cfg.salt_state_repos),
        ("salt_pillar_repos", cfg.salt_pillar_repos),
        ("trusted_ca_certs", cfg.trusted_ca_certs),
        ("my_ssh_pub_key", cfg.my_ssh_pub_key),
        ("ssh_private_key", cfg.ssh_private_key),
    ])
    lines += emit("vm", [
        ("cpu", cfg.cpu),
        ("memory", cfg.memory),
        ("disk_multipass", cfg.disk_multipass),
        ("disk_gcp", cfg.disk_gcp),
        ("max_parallel", cfg.max_parallel),
        ("locale", cfg.locale),
        ("keyboard", cfg.keyboard),
        ("username", cfg.username),
    ])
    lines += emit("gcp", [
        ("zone", cfg.gcp_zone),
        ("fallback_machine_type", cfg.fallback_machine_type),
    ])
    lines += emit("sync", [
        ("default_mode", cfg.sync_default_mode),
        ("ignore", cfg.sync_ignore),
        ("modes", cfg.sync_modes or None),
    ])
    lines += emit("timeouts", sorted(cfg.timeouts.items()))
    if cfg.cloud_init:
        lines += emit("cloud_init", list(cfg.cloud_init.items()))
    if cfg.devpillars_top != DEV_PILLARS_TOP or cfg.devpillars != DEV_PILLARS:
        lines += emit("devpillars", [
            ("top", cfg.devpillars_top),
            ("content", cfg.devpillars),
        ])
    return "\n".join(lines) + "\n"


def validate_ca_certs(cfg: Config) -> list[str]:
    """Check the configured CA files and return all PEM certificates in them."""
    certs: list[str] = []
    for entry in cfg.trusted_ca_certs:
        cert_path = Path(entry)
        if not cert_path.is_absolute():
            fail(f"trusted_ca_certs entry '{entry}' is not an absolute path", EXIT_CONFIG)
        if not cert_path.is_file():
            fail(f"trusted_ca_certs entry '{entry}' not found", EXIT_CONFIG)
        try:
            content = cert_path.read_text()
        except OSError as exc:
            fail(f"trusted_ca_certs entry '{entry}' is not readable: {exc}", EXIT_CONFIG)
        blocks = re.findall(
            r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
            content,
            re.DOTALL,
        )
        if not blocks:
            fail(f"trusted_ca_certs entry '{entry}' contains no PEM certificate", EXIT_CONFIG)
        certs.extend(blocks)
    return certs


# ---------------------------------------------------------------------------
# cloud-init


def build_cloudinit(cfg: Config, role: str, ca_certs: list[str]) -> str:
    """Build the cloud-config (as JSON, which is valid YAML) for a role."""
    if role not in ("master", "minion", "masterless"):
        fail(f"internal error: unknown role '{role}'")
    pin = cfg.salt_version
    pkg_common = f"salt-common={pin}"
    if role == "master":
        packages = [f"salt-master={pin}", pkg_common]
        hold = ["salt-master", "salt-common"]
        services = ["salt-master"]
        file_roots = {
            "base": [
                f"/srv/salt/{LOCALSTORE_DIR}",
                *[f"/srv/salt/{repo}" for repo in cfg.salt_state_repos],
            ]
        }
        pillar_roots = {
            "base": [
                f"/srv/salt/{DEV_PILLARS_DIR}",
                *[f"/srv/salt/{repo}" for repo in cfg.salt_pillar_repos],
            ]
        }
        minion_conf: dict[str, Any] = {
            "fileserver_backend": ["roots"],
            "file_roots": file_roots,
            "pillar_roots": pillar_roots,
            "state_output": "changes_id",
        }
        write_files = [
            {
                "path": "/etc/salt/master.d/samutev.conf",
                "content": json.dumps(minion_conf),
            }
        ]
    elif role == "masterless":
        packages = [f"salt-minion={pin}", pkg_common]
        hold = ["salt-minion", "salt-common"]
        services = []
        minion_conf = {
            "file_client": "local",
            "fileserver_backend": ["roots"],
            "file_roots": {
                "base": [
                    f"/srv/salt/{LOCALSTORE_DIR}",
                    *[f"/srv/salt/{repo}" for repo in cfg.salt_state_repos],
                ]
            },
            "pillar_roots": {
                "base": [
                    f"/srv/salt/{DEV_PILLARS_DIR}",
                    *[f"/srv/salt/{repo}" for repo in cfg.salt_pillar_repos],
                ]
            },
            "state_output": "changes_id",
        }
        write_files = [
            {
                "path": "/etc/salt/minion.d/masterless_minion.conf",
                "content": json.dumps(minion_conf),
            }
        ]
    else:  # minion: everything master-related happens in phase 2, not here
        packages = [f"salt-minion={pin}", pkg_common]
        hold = ["salt-minion", "salt-common"]
        services = ["salt-minion"]
        write_files = []

    config: dict[str, Any] = {
        "locale": cfg.locale,
        "keyboard": {"layout": cfg.keyboard, "variant": cfg.keyboard},
        "apt": {
            "sources": {
                "salt.list": {"source": SALT_APT_SOURCE, "key": SALT_APT_PGP_KEY}
            }
        },
        "package_update": True,
        "package_upgrade": False,
        "packages": packages,
        "runcmd": [["apt-mark", "hold", *hold]]
        + [["systemctl", "disable", "--now", svc] for svc in services],
        "users": [
            "default",
            {
                "name": cfg.username,
                "gecos": "normal user with sudo right and ssh authorized keys",
                "primary_group": cfg.username,
                "groups": ["users", "admin"],
                "sudo": "ALL=(ALL) NOPASSWD:ALL",
                "shell": "/bin/bash",
                "ssh_authorized_keys": [cfg.my_ssh_pub_key],
            },
            {"name": "root", "ssh_authorized_keys": [cfg.my_ssh_pub_key]},
        ],
    }
    if write_files:  # an empty list fails the cloud-init schema check
        config["write_files"] = write_files
    if ca_certs:
        config["ca_certs"] = {"trusted": ca_certs}
    config = deep_merge(config, cfg.cloud_init)
    return json.dumps(config)


# ---------------------------------------------------------------------------
# providers


@dataclass
class Image:
    launch: str    # what is handed to the provider
    code: str      # e.g. "24.04"
    codename: str  # e.g. "noble"


class Provider:
    name = ""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    # -- interface ---------------------------------------------------------
    def check_deps(self) -> None:
        raise NotImplementedError

    def images(self) -> list[Image]:
        raise NotImplementedError

    def resolve_image(self, req: str | None) -> Image:
        """Map a release request (version/codename/'lts') to an Image -
        the providers override this with their own image matching."""
        fail(f"release '{req or 'lts'}' is not available for provider {self.name}", EXIT_USAGE)
        raise AssertionError  # unreachable

    def min_disk(self) -> int:
        return 1

    def prepare(self, vm: VmSpec) -> str | None:
        """Optional pre-launch step (e.g. reserve a static ip), returns a hint
        which is passed to launch() as the 'prepared' argument."""
        return None

    def launch(self, vm: VmSpec, image: Image, cloudinit_path: str, prepared: str | None = None) -> None:
        raise NotImplementedError

    def ip(self, name: str) -> str:
        raise NotImplementedError

    def exists(self, name: str) -> bool:
        raise NotImplementedError

    def delete(self, name: str) -> None:
        raise NotImplementedError

    def list_vms(self) -> None:
        raise NotImplementedError

    def disk_size(self, vm: VmSpec) -> int:
        return max(vm.disk, self.min_disk())


class Multipass(Provider):
    name = "multipass"

    def check_deps(self) -> None:
        which_or_fail("multipass", "snap install multipass")

    def _rows(self) -> list[tuple[str, str, bool]]:
        """[(launch/version, codename, is_lts)] of all Ubuntu LTS images."""
        proc = run(["multipass", "find", "--format", "csv"], check=False)
        rows = []
        for row in csv.reader(io.StringIO(proc.stdout)):
            if len(row) < 6 or row[3] != "Ubuntu" or "LTS" not in row[4]:
                continue
            aliases = [a for a in row[2].split(";") if a]
            codename = next((a for a in aliases if a not in ("lts", "ubuntu")), "")
            rows.append((row[0], codename, "lts" in aliases))
        return rows

    def images(self) -> list[Image]:
        return [Image(launch=v, code=v, codename=c) for v, c, _ in self._rows()]

    def resolve_image(self, req: str | None) -> Image:
        req = req or "lts"
        if DRY_RUN:
            return Image(launch="<image>", code="lts", codename="")
        rows = self._rows()
        image = None
        for version, codename, is_lts in rows:
            if req in ("lts", "LTS") and is_lts:
                image = (version, codename)
                break
            if req in (version, codename):
                image = (version, codename)
                break
        if image is None:
            fail(
                f"release '{req}' is invalid or unavailable "
                f"(available: {', '.join(v for v, _, _ in rows)})",
                EXIT_USAGE,
            )
        return Image(launch=image[0], code=image[0], codename=image[1])

    def launch(self, vm: VmSpec, image: Image, cloudinit_path: str, prepared: str | None = None) -> None:
        run(
            [
                "multipass", "launch", image.launch,
                "--name", vm.name,
                "--cpus", str(vm.cpu),
                "--disk", f"{self.disk_size(vm)}G",
                "--memory", f"{vm.memory:g}G",
                "--cloud-init", cloudinit_path,
            ]
        )

    def _info(self, name: str) -> dict[str, Any] | None:
        proc = run(["multipass", "info", name, "--format", "json"], check=False)
        if proc.returncode != 0:
            return None
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return None
        # 'instance_info' is used by older multipass versions, 'info' by >= 1.16
        instances = data.get("instance_info") or data.get("info") or {}
        return instances.get(name)

    def ip(self, name: str) -> str:
        if DRY_RUN:
            return "127.0.0.1"
        data = self._info(name)
        ips = (data or {}).get("ipv4") or []
        if not ips:
            fail(f"could not determine the ip of vm '{name}'", EXIT_RUNTIME)
        return str(ips[0])

    def exists(self, name: str) -> bool:
        if DRY_RUN:
            return True
        return self._info(name) is not None

    def delete(self, name: str) -> None:
        run(["multipass", "delete", "--purge", name])

    def list_vms(self) -> None:
        run(["multipass", "list"], capture=False)


class Gcp(Provider):
    name = "gcp"

    def __init__(self, cfg: Config) -> None:
        super().__init__(cfg)
        self.zone = cfg.gcp_zone
        self.region = cfg.gcp_zone.rsplit("-", 1)[0]

    def check_deps(self) -> None:
        which_or_fail("gcloud", "snap install google-cloud-sdk --classic, then 'gcloud init'")

    def min_disk(self) -> int:
        return GCP_MINIMUM_DISK

    def families(self) -> list[str]:
        proc = run(
            [
                "gcloud", "compute", "images", "list",
                "--filter=family~^ubuntu-minimal-[0-9]+-lts",
                "--format=value(family)",
            ],
            check=False,
        )
        fams = {line for line in proc.stdout.split() if "arm64" not in line}

        def key(family: str) -> int:
            digits = re.search(r"\d+", family.split("-")[2])
            return int(digits.group()) if digits else 0

        return sorted(fams, key=key)

    def images(self) -> list[Image]:
        images = []
        for fam in self.families():
            digits = re.search(r"\d+", fam.split("-")[2])
            code = f"{digits.group()[:2]}.{digits.group()[2:]}" if digits else fam
            images.append(Image(launch=fam, code=code, codename=""))
        return images

    def resolve_image(self, req: str | None) -> Image:
        req = req or "lts"
        if DRY_RUN:
            return Image(launch="<image-family>", code="lts", codename="")
        families = self.families()
        if not families:
            fail("could not list ubuntu image families via gcloud", EXIT_RUNTIME)
        family: str | None = None
        if req in ("lts", "LTS"):
            family = families[-1]
        elif req in families:
            family = req
        else:
            wanted = f"ubuntu-minimal-{req.replace('.', '')}-lts"
            family = next((f for f in families if f.startswith(wanted)), None)
        if family is None:
            fail(
                f"release '{req}' is invalid or unavailable "
                f"(available: {', '.join(f.split('-')[2] for f in families)})",
                EXIT_USAGE,
            )
        proc = run(
            [
                "gcloud", "compute", "images", "describe-from-family", family,
                "--project=ubuntu-os-cloud", "--format=value(name)",
            ],
            check=False,
        )
        name = proc.stdout.strip()
        parts = name.split("-")
        codename = parts[3] if len(parts) > 3 else ""
        digits = re.search(r"\d+", family.split("-")[2])
        code = f"{digits.group()[:2]}.{digits.group()[2:]}" if digits else ""
        return Image(launch=family, code=code, codename=codename)

    def _address(self, vm_name: str) -> str:
        return f"{vm_name}-samutev"

    def prepare(self, vm: VmSpec) -> str:
        """Reserve a static internal ip so the address is known before launch."""
        addr = self._address(vm.name)
        proc = run(
            ["gcloud", "compute", "addresses", "describe", addr,
             f"--region={self.region}", "--format=value(address)"],
            check=False,
        )
        if proc.returncode != 0:
            run(["gcloud", "compute", "addresses", "create", addr, f"--region={self.region}"])
            proc = run(
                ["gcloud", "compute", "addresses", "describe", addr,
                 f"--region={self.region}", "--format=value(address)"],
            )
        return proc.stdout.strip()

    def _machine_type(self, vm: VmSpec) -> str:
        if vm.cpu not in (1, 2, 4, 6, 8):
            warn(f"cpu={vm.cpu} not available as e2 custom type, falling back to '{self.cfg.fallback_machine_type}'")
            return self.cfg.fallback_machine_type
        mem_mb = max(512, int((vm.memory * 1024 + 255) // 256 * 256))
        if mem_mb > vm.cpu * 8192:
            warn(
                f"memory={vm.memory}G exceeds the e2 limit for cpu={vm.cpu}, "
                f"falling back to '{self.cfg.fallback_machine_type}'"
            )
            return self.cfg.fallback_machine_type
        return f"custom-{vm.cpu}-{mem_mb}"

    def launch(self, vm: VmSpec, image: Image, cloudinit_path: str, prepared: str | None = None) -> None:
        base = [
            "gcloud", "compute", "instances", "create", vm.name,
            f"--zone={self.zone}",
            "--image-project=ubuntu-os-cloud",
            f"--image-family={image.launch}",
            "--boot-disk-type=pd-standard",
            f"--boot-disk-size={self.disk_size(vm)}GB",
            f"--metadata-from-file=user-data={cloudinit_path}",
        ]
        if prepared:
            base.append(f"--address={prepared}")
        machine = self._machine_type(vm)
        proc = run(base + [f"--machine-type={machine}"], check=False)
        if proc.returncode != 0:
            warn(f"launching with '{machine}' failed, falling back to '{self.cfg.fallback_machine_type}'")
            run(base + [f"--machine-type={self.cfg.fallback_machine_type}"])

    def ip(self, name: str) -> str:
        if DRY_RUN:
            return "127.0.0.1"
        proc = run(
            ["gcloud", "compute", "instances", "describe", name,
             f"--zone={self.zone}",
             "--format=value(networkInterfaces[0].accessConfigs[0].natIP)"],
            check=False,
        )
        ip = proc.stdout.strip()
        if proc.returncode != 0 or not ip:
            fail(f"could not determine the external ip of vm '{name}'", EXIT_RUNTIME)
        return ip

    def exists(self, name: str) -> bool:
        if DRY_RUN:
            return True
        proc = run(
            ["gcloud", "compute", "instances", "describe", name,
             f"--zone={self.zone}", "--format=value(name)"],
            check=False,
        )
        return proc.returncode == 0 and bool(proc.stdout.strip())

    def delete(self, name: str) -> None:
        run(
            ["gcloud", "compute", "instances", "delete", "-q",
             "--delete-disks=all", f"--zone={self.zone}", name],
            check=False,
        )
        run(
            ["gcloud", "compute", "addresses", "delete", "-q",
             self._address(name), f"--region={self.region}"],
            check=False,
        )

    def list_vms(self) -> None:
        run(["gcloud", "compute", "instances", "list"], capture=False)


PROVIDERS: dict[str, type[Provider]] = {"multipass": Multipass, "gcp": Gcp}


def make_provider(cfg: Config) -> Provider:
    provider = PROVIDERS[cfg.provider](cfg)
    if not DRY_RUN:
        provider.check_deps()
    return provider


# ---------------------------------------------------------------------------
# ssh


class Ssh:
    """ssh into the vms as root, using a samutev-owned ssh config and
    known_hosts file (accept-new), so the user's ~/.ssh stays untouched."""

    AUTH_HINT = (
        "hint: your ssh key may be protected by a passphrase and not loaded in\n"
        "  the ssh-agent -> run 'ssh-add' (or set ssh_private_key in samutev.toml);\n"
        "  if the mutagen daemon was started before, reload its environment with:\n"
        "  mutagen daemon stop"
    )

    @staticmethod
    def is_auth_error(text: str) -> bool:
        return "publickey" in text or "Permission denied" in text

    def __init__(self, home: Path, cfg: Config) -> None:
        self.home = home
        self.cfg_file = home / "ssh.config"
        self.known_hosts = home / "known_hosts"
        lines = [
            "Host *",
            "    User root",
            "    StrictHostKeyChecking accept-new",
            f"    UserKnownHostsFile {self.known_hosts}",
            "    BatchMode yes",
            "    ConnectTimeout 10",
            "    ServerAliveInterval 30",
            "    ServerAliveCountMax 4",
            "    LogLevel ERROR",
        ]
        key = self._identity(cfg)
        if key:
            lines += [f"    IdentityFile {key}", "    IdentitiesOnly yes"]
        self.cfg_file.write_text("\n".join(lines) + "\n")
        os.chmod(self.cfg_file, 0o600)
        self.known_hosts.touch()
        os.chmod(self.known_hosts, 0o600)

    @staticmethod
    def _identity(cfg: Config) -> str | None:
        """Private key to use: configured ssh_private_key, else the private key
        whose .pub file matches my_ssh_pub_key (so the ssh agent is asked for
        exactly this key, even when the agent holds several)."""
        if cfg.ssh_private_key:
            return str(Path(cfg.ssh_private_key).expanduser())
        wanted = cfg.my_ssh_pub_key.strip()
        if not wanted:
            return None

        def core(text: str) -> str:
            return " ".join(text.split()[:2])  # <type> <base64>, comment ignored

        try:
            for pub in sorted((Path.home() / ".ssh").glob("*.pub")):
                try:
                    content = pub.read_text().strip()
                except OSError:
                    continue
                if content and core(content) == core(wanted):
                    private = pub.with_suffix("")
                    if private.is_file():
                        return str(private)
        except OSError:
            return None
        return None

    def command(self, ip: str, remote_cmd: str) -> list[str]:
        return [
            "ssh", "-F", str(self.cfg_file),
            "-o", "ConnectTimeout=10",
            f"root@{ip}",
            remote_cmd,
        ]

    def exec(
        self,
        ip: str,
        remote_cmd: str,
        *,
        check: bool = True,
        timeout: float | None = None,
        stdin: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return self._run(self.command(ip, remote_cmd), check=check, timeout=timeout, stdin=stdin)

    def _run(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return run(cmd, **kwargs)

    def purge_host_key(self, ip: str) -> None:
        """Drop stored entries for an ip - samutev owns this known_hosts file
        and a freshly launched vm may reuse the ip (multipass reuses the
        leases of deleted ones); a stale key makes 'accept-new' reject the
        connection as changed and locks samutev out of its own vm."""
        run(["ssh-keygen", "-f", str(self.known_hosts), "-R", ip], check=False)

    def wait_ready(self, ip: str, timeout: int) -> None:
        start = time.monotonic()
        last = ""
        while time.monotonic() - start < timeout:
            proc = self._run(
                self.command(ip, "true"), check=False, capture=True, timeout=30,
            )
            if proc.returncode == 0:
                return
            last = proc.stderr or ""
            if self.is_auth_error(last):
                fail(
                    f"ssh into {ip} was rejected: {last.strip()}\n{self.AUTH_HINT}",
                    EXIT_RUNTIME,
                )
            if "REMOTE HOST IDENTIFICATION HAS CHANGED" in last:
                fail(
                    f"ssh to {ip} was refused: host key changed since samutev last saw this ip "
                    f"- fix with: ssh-keygen -f {self.known_hosts} -R {ip}",
                    EXIT_RUNTIME,
                )
            info(f"Waiting for ssh on {ip}...")
            time.sleep(10)
        fail(f"timed out after {timeout}s waiting for ssh on {ip}", EXIT_RUNTIME)

    def put(self, ip: str, path: str, content: str, mode: int = 0o644) -> None:
        """Write a file inside the vm by piping content via ssh stdin
        (no temp file on the host)."""
        qpath = shlex.quote(path)
        script = (
            f"umask 077; mkdir -p $(dirname {qpath}); "
            f"cat > {qpath}; chmod {mode:o} {qpath}"
        )
        self.exec(ip, script, stdin=content)


# ---------------------------------------------------------------------------
# mutagen


class Mutagen:
    """Live directory sync between host and vms.

    The mutagen binary and its agent payload live on the host, so the vms never
    download anything - the agent is pushed to the vms over ssh.
    """

    def __init__(self, home: Path) -> None:
        self.home = home
        self.bin_dir = home / "bin"
        # mutagen expects MUTAGEN_SSH_PATH to be a directory containing 'ssh'
        self.ssh_dir = home / "ssh"
        self.env = dict(os.environ)
        self.env["MUTAGEN_DATA_HOME"] = str(home / "mutagen")

    # -- binary handling ---------------------------------------------------
    def binary(self) -> str | None:
        for cand in (shutil.which("mutagen"), str(self.bin_dir / "mutagen")):
            if cand and Path(cand).is_file():
                return str(Path(cand).resolve())
        return None

    def require(self) -> str:
        binary = self.binary()
        if not binary:
            if DRY_RUN:
                return "mutagen"
            fail(
                "mutagen is not installed - run: samutev --install-mutagen "
                "(or put mutagen into your PATH)",
                EXIT_DEPENDENCY,
            )
        return binary

    def install(self, force: bool = False) -> None:
        existing = self.bin_dir / "mutagen"
        if existing.is_file() and not force:
            info(f"mutagen is already installed at {existing} (use --force to reinstall)")
            return
        arch_map = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
        arch = arch_map.get(platform.machine())
        if not arch:
            fail(f"unsupported architecture '{platform.machine()}' for the mutagen installer", EXIT_DEPENDENCY)
        url = (
            f"https://github.com/mutagen-io/mutagen/releases/download/"
            f"v{MUTAGEN_VERSION}/mutagen_linux_{arch}_v{MUTAGEN_VERSION}.tar.gz"
        )
        expected = MUTAGEN_SHA256.get(arch)
        info(f"downloading mutagen v{MUTAGEN_VERSION} ({arch})...")
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "mutagen.tar.gz"
            urllib.request.urlretrieve(url, archive)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            if expected and digest != expected:
                fail(
                    f"sha256 mismatch for {url}\n"
                    f"  expected: {expected}\n  got:      {digest}\n"
                    "refusing to install - update MUTAGEN_SHA256 in samutev_lib.py if you bumped the version",
                    EXIT_RUNTIME,
                )
            with tarfile.open(archive) as tar:
                members = tar.getmembers()
                if hasattr(tarfile, "data_filter"):
                    tar.extractall(path=tmp, members=members, filter="data")
                else:
                    tar.extractall(path=tmp)
                self.bin_dir.mkdir(parents=True, exist_ok=True)
                # the tarball holds ./mutagen and ./mutagen-agents.tar.gz at top level
                for fname in ("mutagen", "mutagen-agents.tar.gz"):
                    src_path = Path(tmp) / fname
                    if not src_path.is_file():
                        src_path = next(Path(tmp).rglob(fname), Path(""))
                    if not src_path.is_file():
                        fail(f"mutagen tarball is malformed - '{fname}' is missing", EXIT_RUNTIME)
                    dst = self.bin_dir / fname
                    shutil.copyfile(str(src_path), dst)
                    os.chmod(dst, 0o755 if fname == "mutagen" else 0o644)
        info(f"mutagen v{MUTAGEN_VERSION} installed to {existing}")

    # -- sessions ----------------------------------------------------------
    @staticmethod
    def session_name(vm: str, directory: str) -> str:
        return re.sub(r"[^a-z0-9-]+", "-", f"samutev-{vm}-{directory}".lower()).strip("-")

    def _ssh_wrapper(self, ssh: Ssh) -> None:
        """mutagen calls the 'ssh'/'scp' binaries from MUTAGEN_SSH_PATH (a
        directory containing them) - hand it wrappers that apply our samutev
        ssh config (root, key, known_hosts)."""
        if self.ssh_dir.is_file():  # cleanup of an old samutev version
            self.ssh_dir.unlink()
        self.ssh_dir.mkdir(parents=True, exist_ok=True)
        for tool in ("ssh", "scp", "sftp"):
            wrapper = self.ssh_dir / tool
            wrapper.write_text(
                "#!/bin/sh\n"
                f"exec {tool} -F {shlex.quote(str(ssh.cfg_file))} -o BatchMode=yes \"$@\"\n"
            )
            os.chmod(wrapper, 0o700)
        self.env["MUTAGEN_SSH_PATH"] = str(self.ssh_dir)

    def create_session(
        self,
        ssh: Ssh,
        name: str,
        src: str,
        ip: str,
        dst: str,
        mode: str,
        ignore: list[str],
    ) -> None:
        if not Path(src).is_dir():
            fail(f"sync source directory '{src}' does not exist", EXIT_CONFIG)
        self._ssh_wrapper(ssh)
        binary = self.require()
        self.terminate([name], quiet=True)
        cmd = [
            binary, "sync", "create", "--name", name,
            f"--sync-mode={mode}",
            # the default "portable" permissions mode strips the group/other
            # bits (644 -> 600), which would make the synced states unreadable
            # for the unprivileged 'salt' user inside the vms; in "manual"
            # mode mutagen applies these explicit modes on both endpoints
            "--permissions-mode=manual",
            "--default-file-mode-beta=0644",
            "--default-directory-mode-beta=0755",
        ]
        cmd += [f"--ignore={pattern}" for pattern in ignore]
        cmd += [src, f"root@{ip}:{dst}"]
        try:
            run(cmd, env=self.env)
        except AppError as exc:
            # a mutagen daemon started earlier may run with a stale environment
            # (missing SSH_AUTH_SOCK, old MUTAGEN_SSH_PATH) -> restart and retry
            warn(f"mutagen sync create failed ({exc}) - restarting the mutagen daemon and retrying once")
            run([binary, "daemon", "stop"], check=False, env=self.env)
            try:
                run(cmd, env=self.env)
            except AppError as retry_exc:
                if Ssh.is_auth_error(str(retry_exc)):
                    raise AppError(f"{retry_exc}\n{Ssh.AUTH_HINT}", retry_exc.code) from retry_exc
                raise

    def wait(self, name: str, timeout: int) -> None:
        if DRY_RUN:
            return
        binary = self.require()
        start = time.monotonic()
        while True:
            proc = run([binary, "sync", "list", "-l", name], check=False, env=self.env)
            if proc.returncode == 0:
                problems = re.search(
                    r"Transition problems:\n((?:\t.*\n?)+)", proc.stdout
                )
                if problems:
                    fail(
                        f"sync session '{name}' has problems:\n{problems[1].strip()}",
                        EXIT_RUNTIME,
                    )
                if "Watching for changes" in proc.stdout:
                    return
            if time.monotonic() - start >= timeout:
                fail(
                    f"timed out after {timeout}s waiting for the first sync of session '{name}'",
                    EXIT_RUNTIME,
                )
            time.sleep(3)

    def terminate(self, names: list[str], quiet: bool = False) -> None:
        names = [n for n in names if n]
        if not names:
            return
        binary = self.binary()
        if not binary:
            return
        proc = run([binary, "sync", "terminate", *names], check=False, env=self.env)
        if proc.returncode != 0 and not quiet:
            warn(f"terminating mutagen sessions failed: {proc.stderr.strip()}")

    def running_sessions(self) -> list[str]:
        binary = self.binary()
        if not binary:
            return []
        proc = run([binary, "sync", "list"], check=False, env=self.env)
        return re.findall(r"^Name: (\S+)", proc.stdout, re.MULTILINE)


# ---------------------------------------------------------------------------
# state file


class State:
    """Remember launched vms (provider, ip, role, mutagen sessions) between runs."""

    def __init__(self, home: Path) -> None:
        self.path = home / "state.json"
        try:
            self.data: dict[str, Any] = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            self.data = {"vms": {}}
        self.data.setdefault("vms", {})

    def vms(self) -> dict[str, dict[str, Any]]:
        return self.data["vms"]

    def get(self, name: str) -> dict[str, Any] | None:
        return self.data["vms"].get(name)

    def put(self, name: str, **fields: Any) -> None:
        self.data["vms"][name] = deep_merge(self.data["vms"].get(name, {}), fields)
        if not DRY_RUN:
            self.save()

    def remove(self, name: str) -> None:
        self.data["vms"].pop(name, None)
        self.save()

    def save(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, self.path)


# ---------------------------------------------------------------------------
# preflight / provisioning helpers


def prepare_salt_base(cfg: Config) -> None:
    base = Path(cfg.salt_base)
    if not base.is_dir():
        fail(
            f"configured salt_base '{base}' not found - please configure a valid directory",
            EXIT_CONFIG,
        )
    for repo in cfg.all_repos():
        if not (base / repo).is_dir():
            fail(
                f"configured repo '{base / repo}' not found -\n"
                "  please clone it there or adjust salt_state_repos / salt_pillar_repos",
                EXIT_CONFIG,
            )
    dev = base / DEV_PILLARS_DIR
    dev.mkdir(exist_ok=True)
    top = dev / "top.sls"
    if not top.exists():
        top.write_text(cfg.devpillars_top)
    pillars = dev / "devpillars.sls"
    if not pillars.exists():
        pillars.write_text(cfg.devpillars)
    (base / LOCALSTORE_DIR).mkdir(exist_ok=True)


def write_cloudinit_file(content: str) -> str:
    """cloud-init file outside of git; the multipass snap cannot read hidden
    files below $HOME, so use a plain file there."""
    fd, path = tempfile.mkstemp(prefix="samutev-cloudinit-", dir=str(Path.home()))
    with os.fdopen(fd, "w") as handle:
        handle.write(content)
    return path


def launch_vm(
    provider: Provider,
    vm: VmSpec,
    image: Image,
    cloudinit_path: str,
    state: State,
    role: str,
    master: str | None = None,
) -> None:
    """Launch a single vm and record it in the state file; raises AppError on
    failure. Concurrency is the caller's job (see 'samutev': one queue for
    launch+cloud-init+sync so the host/gcp is never saturated)."""
    info(f"launching {vm.name} ({role} with cpu={vm.cpu} mem={vm.memory:g}G disk={provider.disk_size(vm)}G image='{image.launch}')")
    prepared = provider.prepare(vm)
    provider.launch(vm, image, cloudinit_path, prepared=prepared)
    state.put(vm.name, provider=provider.name, role=role, master=master)


def wait_cloudinit(ssh: Ssh, cfg: Config, name: str, ip: str) -> None:
    ssh.wait_ready(ip, cfg.timeout("ssh"))
    info(f"waiting for cloud-init on {name}...")
    if DRY_RUN:
        return
    try:
        proc = ssh.exec(
            ip, "cloud-init status --wait",
            check=False, timeout=cfg.timeout("cloudinit") + 60,
        )
    except AppError as exc:
        fail(f"cloud-init on {name} did not finish within {cfg.timeout('cloudinit')}s ({exc})", EXIT_RUNTIME)
    if "status: done" not in proc.stdout:
        fail(
            f"cloud-init on {name} did not report 'done' (rc={proc.returncode}): "
            f"{(proc.stdout + proc.stderr).strip()}",
            EXIT_RUNTIME,
        )
    if proc.returncode != 0:
        # 'degraded' - cloud-init finished but logged recoverable warnings
        warn(
            f"cloud-init on {name} finished with warnings - check: "
            f"ssh root@{ip} 'cloud-init status --long'"
        )


def start_sync(
    ssh: Ssh,
    cfg: Config,
    mg: Mutagen,
    state: State,
    name: str,
    ip: str,
    wait_for_first: bool = True,
) -> None:
    sessions = []
    for dir_name, src, dst in cfg.sync_dirs():
        # mutagen never creates the parent of a sync root -> pre-create it
        ssh.exec(ip, f"mkdir -p {shlex.quote(dst)}")
        session = Mutagen.session_name(name, dir_name)
        mg.create_session(ssh, session, src, ip, dst, _mode_for(cfg, dir_name), cfg.sync_ignore)
        sessions.append(session)
    state.put(name, sessions=sessions)
    if wait_for_first:
        for session in sessions:
            mg.wait(session, cfg.timeout("first_sync"))


def _mode_for(cfg: Config, directory: str) -> str:
    return cfg.sync_modes.get(directory, cfg.sync_default_mode)


def start_master(ssh: Ssh, ip: str) -> None:
    ssh.exec(ip, "systemctl enable --now salt-master && systemctl restart salt-master")


def preseed_minion_keys(ssh: Ssh, master_ip: str, ids: list[str]) -> tuple[dict[str, tuple[str, str]], str]:
    """Generate a key pair per minion on the master, accept the public keys
    directly into pki/master/minions and hand back the private/public keys so
    they can be pushed to the minions. Nothing has to be polled or accepted
    manually afterwards."""
    if DRY_RUN:
        return {i: ("<priv>", "<pub>") for i in ids}, "<master-pub>\n"
    quoted = " ".join(shlex.quote(i) for i in ids)
    # salt-key performs its key operations as the unprivileged 'salt' user,
    # so the generation directory must be writable by it
    script = f"""set -e
kdir=/var/tmp/samutev-keys
mkdir -p "$kdir" /etc/salt/pki/master/minions
chmod 0777 "$kdir"
for id in {quoted}; do
  salt-key -d -y "$id" >/dev/null 2>&1 || true
  rm -f "$kdir/$id.pem" "$kdir/$id.pub"
  salt-key --gen-keys="$id" --gen-keys-dir="$kdir" >/dev/null
  mv "$kdir/$id.pub" "/etc/salt/pki/master/minions/$id"
  echo "==PRIV $id=="
  cat "$kdir/$id.pem"
  echo "==PUB $id=="
  cat "/etc/salt/pki/master/minions/$id"
done
echo "==MASTERPUB=="
cat /etc/salt/pki/master/master.pub
rm -rf "$kdir"
"""
    out = ssh.exec(master_ip, script).stdout
    keys: dict[str, list[str]] = {i: ["", ""] for i in ids}
    master_pub = ""
    section = ""
    current = None
    for line in out.splitlines():
        if line.startswith("==PRIV "):
            current = line.strip("=").split(None, 1)[1].strip()
            section = "priv"
            continue
        if line.startswith("==PUB "):
            section = "pub"
            continue
        if line.startswith("==MASTERPUB=="):
            section, current = "masterpub", None
            continue
        if section == "priv" and current is not None:
            keys[current][0] += line + "\n"
        elif section == "pub" and current is not None:
            keys[current][1] += line + "\n"
        elif section == "masterpub":
            master_pub += line + "\n"
    if not master_pub.strip() or any(priv.strip() == "" or pub.strip() == "" for priv, pub in keys.values()):
        fail("could not pre-seed minion keys on the master", EXIT_RUNTIME)
    return {i: (priv, pub) for i, (priv, pub) in keys.items()}, master_pub.strip() + "\n"


def setup_minion(
    ssh: Ssh,
    name: str,
    ip: str,
    master_ip: str,
    key: tuple[str, str],
    master_pub: str,
) -> None:
    priv, pub = key
    ssh.put(ip, "/etc/salt/pki/minion/minion.pem", priv, 0o600)
    ssh.put(ip, "/etc/salt/pki/minion/minion.pub", pub, 0o644)
    ssh.put(ip, "/etc/salt/pki/minion/minion_master.pub", master_pub, 0o644)
    minion_conf = (
        f"master: {master_ip}\n"
        f"id: {name}\n"
        "master_tries: -1\n"
        "state_output: changes_id\n"
    )
    ssh.put(ip, "/etc/salt/minion.d/samutev.conf", minion_conf, 0o644)
    ssh.exec(ip, "systemctl enable --now salt-minion && systemctl restart salt-minion")


def accept_keys_fallback(ssh: Ssh, master_ip: str, ids: list[str]) -> None:
    loop = "; ".join(f"salt-key -a {shlex.quote(i)} -y || true" for i in ids)
    ssh.exec(master_ip, loop)


def verify_ping(ssh: Ssh, cfg: Config, master_ip: str, ids: list[str]) -> bool:
    if DRY_RUN:
        return True
    wanted = len(ids)
    expr = ",".join(ids)
    timeout = cfg.timeout("minions")
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        # -L: exact list of minion ids (a plain comma target is a single glob
        # and matches nothing)
        proc = ssh.exec(
            master_ip, f"salt -t 20 --no-color -L '{expr}' test.ping",
            check=False, timeout=60,
        )
        answered = len(re.findall(r"^\S+:\s+True", proc.stdout, re.MULTILINE))
        if answered >= wanted:
            print(proc.stdout.strip())
            return True
        info(f"Waiting for minions ({answered}/{wanted} answered)...")
        time.sleep(10)
    return False


# ---------------------------------------------------------------------------
# migration of the old bash config


def migrate_conf(text: str) -> str:
    """Convert the old samutev.conf (bash assignments) to samutev.toml."""
    values: dict[str, str] = {}
    for match in re.finditer(r'^(\w+)="([^"]*)"', text, re.MULTILINE):
        values[match[1]] = match[2]
    ca_match = re.search(r"trusted_ca_certs=\(([^)]*)\)", text)
    ca_certs = re.findall(r'"([^"]+)"', ca_match.group(1)) if ca_match else []

    def esc(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"')

    lines = [
        "# migrated from samutev.conf on first use - review before using",
        "[samutev]",
        f'salt_base = "{esc(values.get("salt_base", ""))}"',
        f'salt_version = "{esc(values.get("salt_version", "3006.28"))}"',
        'salt_state_repos = ["{}"]'.format(esc(values.get("salt_state_repo", "salt-states"))),
        'salt_pillar_repos = ["{}"]'.format(esc(values.get("salt_pillar_repo", "salt-pillars"))),
        f'my_ssh_pub_key = "{esc(values.get("my_ssh_pub_key", ""))}"',
        "trusted_ca_certs = [" + ", ".join(f'"{esc(c)}"' for c in ca_certs) + "]",
        "",
        "[vm]",
        "locale = \"en_US.UTF-8\"",
        f"keyboard = \"{'de'}\"",
        'username = "user"',
        "",
        "[gcp]",
        f'zone = "{esc(values.get("DEFAULT_GCP_ZONE", "europe-west4-a"))}"',
        f'fallback_machine_type = "{esc(values.get("FALLBACK_GCP_MACH_TYPE", "e2-micro"))}"',
        "",
        "[sync]",
        'default_mode = "two-way-resolved"',
        'ignore = [".git"]',
        "",
        "# NOTE: the old CLOUDINIT_*/DEVPILLARS_* blobs are not migrated.",
        "# Put additional cloud-config under [cloud_init] and dev pillar",
        "# content under [devpillars] instead.",
        "",
    ]
    return "\n".join(lines) + "\n"
