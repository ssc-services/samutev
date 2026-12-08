# SPDX-License-Identifier: MIT
"""Unit tests for samutev_lib (no providers / no network needed)."""

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import samutev_lib as sl

# ---------------------------------------------------------------------------
# vm spec parsing


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("plain", ("plain", 2, 1.0, 4)),
        ("vm1:c4", ("vm1", 4, 1.0, 4)),
        ("vm1:c2:m1.5:d9", ("vm1", 2, 1.5, 9)),
        ("a-1b:c1:m1:d1", ("a-1b", 1, 1.0, 1)),
        ("x", ("x", 2, 1.0, 4)),
    ],
)
def test_parse_vm_spec(spec, expected):
    got = sl.parse_vm_spec(spec, 2, 1.0, 4)
    assert (got.name, got.cpu, got.memory, got.disk) == expected


@pytest.mark.parametrize(
    "bad",
    ["", "Foo", "1abc", "a_b", "x:b1", "x:c", "x:c1:c2", "x::d3", "x:c0", "x:m0"],
)
def test_parse_vm_spec_rejects(bad):
    with pytest.raises(sl.AppError):
        sl.parse_vm_spec(bad, 2, 1.0, 4)


def test_parse_vm_list():
    specs = sl.parse_vm_list("vm1 vm2:c4", 2, 1.0, 4)
    assert [s.name for s in specs] == ["vm1", "vm2"]
    assert specs[1].cpu == 4


# ---------------------------------------------------------------------------
# config


BASE_TOML = """\
[samutev]
salt_base = "{base}"
my_ssh_pub_key = "ssh-ed25519 AAAA test"
salt_pillar_repos = ["ssc-pillars"]

[vm]
cpu = 3

[sync]
default_mode = "one-way-replica"

[profiles.work]
salt_base = "{base}-work"
[profiles.work.sync]
default_mode = "two-way-safe"
"""


def write_config(tmp_path: Path, name: str = "samutev.toml") -> Path:
    path = tmp_path / name
    path.write_text(BASE_TOML.format(base=str(tmp_path / "base")))
    return path


def test_load_config(tmp_path):
    cfg = sl.load_config(write_config(tmp_path))
    assert cfg.salt_pillar_repos == ["ssc-pillars"]
    assert cfg.salt_state_repos == ["salt-states"]  # default
    assert cfg.cpu == 3
    assert cfg.sync_default_mode == "one-way-replica"
    assert cfg.provider == "multipass"  # default


def test_load_config_profile(tmp_path):
    cfg = sl.load_config(write_config(tmp_path), "work")
    assert cfg.salt_base.endswith("-work")
    assert cfg.sync_default_mode == "two-way-safe"


def test_dump_config(tmp_path):
    cfg = sl.load_config(write_config(tmp_path), "work")
    cfg.sync_modes = {"v1": "one-way-replica"}
    text = sl.dump_config(cfg, profile="work")
    assert "# config:" in text and "(profile: work)" in text
    # the dump is valid TOML and reflects the profile-merged values
    data = sl.tomllib.loads(text)
    assert data["samutev"]["salt_base"].endswith("-work")
    assert data["samutev"]["salt_pillar_repos"] == ["ssc-pillars"]
    assert data["vm"]["cpu"] == 3
    assert data["sync"]["default_mode"] == "two-way-safe"
    assert data["sync"]["modes"] == {"v1": "one-way-replica"}


def test_config_rejects_bad_values(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text('[samutev]\nsalt_base = "/tmp"\nprovider = "vmware"\n')
    with pytest.raises(sl.AppError):
        sl.load_config(path)
    path.write_text('[samutev]\nsalt_base = "/tmp"\n[sync]\ndefault_mode = "yolo"\n')
    with pytest.raises(sl.AppError):
        sl.load_config(path)
    path.write_text('[sync]\ndefault_mode = "two-way-safe"\n')  # missing salt_base
    with pytest.raises(sl.AppError):
        sl.load_config(path)


def test_sync_dirs_and_modes(tmp_path):
    cfg = sl.load_config(write_config(tmp_path))
    names = [d[0] for d in cfg.sync_dirs()]
    assert names == ["salt-states", "ssc-pillars", "salt-dev-pillars", "localstore"]
    cfg.salt_base = "/base"
    srcs = {d[0]: d[1] for d in cfg.sync_dirs()}
    assert srcs["salt-states"] == "/base/salt-states"
    assert cfg.sync_modes.get("salt-states", cfg.sync_default_mode) == "one-way-replica"


def test_sync_dirs_multiple_repos(tmp_path):
    path = tmp_path / "multi.toml"
    path.write_text(
        f'[samutev]\nsalt_base = "{tmp_path}"\n'
        'salt_state_repos = ["states-a", "states-b"]\n'
        'salt_pillar_repos = ["pillars-a"]\n'
    )
    cfg = sl.load_config(path)
    dirs = cfg.sync_dirs()
    assert [d[0] for d in dirs] == [
        "states-a", "states-b", "pillars-a", "salt-dev-pillars", "localstore",
    ]
    assert dirs[1][1] == str(tmp_path / "states-b")
    assert dirs[1][2] == "/srv/salt/states-b"


@pytest.mark.parametrize(
    "key", ["salt_state_repo", "salt_pillar_repo"],
)
def test_config_rejects_old_singular_keys(tmp_path, key):
    path = tmp_path / "old.toml"
    path.write_text(f'[samutev]\nsalt_base = "/tmp"\n{key} = "some-repo"\n')
    with pytest.raises(sl.AppError):
        sl.load_config(path)


@pytest.mark.parametrize(
    "value",
    [
        '["sub/dir"]',       # no path components
        '[".."]',
        '[""]',
        '"not-a-list"',      # must be a list
        '["a", "a"]',        # duplicates
        '["a", "localstore"]',  # clash with generated dirs
        '["a", "salt-dev-pillars"]',
    ],
)
def test_config_rejects_bad_repo_lists(tmp_path, value):
    path = tmp_path / "bad.toml"
    path.write_text(
        f'[samutev]\nsalt_base = "/tmp"\nsalt_state_repos = {value}\n'
    )
    with pytest.raises(sl.AppError):
        sl.load_config(path)


def test_deep_merge():
    merged = sl.deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"b": 9}, "d": 4})
    assert merged == {"a": {"b": 9, "c": 2}, "d": 4}


def test_ca_certs_validation(tmp_path):
    good = tmp_path / "ca.crt"
    good.write_text(
        "-----BEGIN CERTIFICATE-----\nA\n-----END CERTIFICATE-----\n"
        "-----BEGIN CERTIFICATE-----\nB\n-----END CERTIFICATE-----\n"
    )
    cfg = sl.Config(salt_base="/tmp", trusted_ca_certs=[str(good)])
    assert len(sl.validate_ca_certs(cfg)) == 2
    missing = tmp_path / "nope.crt"
    cfg2 = sl.Config(salt_base="/tmp", trusted_ca_certs=[str(missing)])
    with pytest.raises(sl.AppError):
        sl.validate_ca_certs(cfg2)
    relative = sl.Config(salt_base="/tmp", trusted_ca_certs=["ca.crt"])
    with pytest.raises(sl.AppError):
        sl.validate_ca_certs(relative)
    notpem = tmp_path / "junk.crt"
    notpem.write_text("hello")
    cfg3 = sl.Config(salt_base="/tmp", trusted_ca_certs=[str(notpem)])
    with pytest.raises(sl.AppError):
        sl.validate_ca_certs(cfg3)


# ---------------------------------------------------------------------------
# cloud-init


def test_cloudinit_is_json_and_role_specific(tmp_path):
    cfg = sl.Config(salt_base=str(tmp_path), my_ssh_pub_key="ssh-rsa KEY me")
    for role in ("master", "minion", "masterless"):
        doc = json.loads(sl.build_cloudinit(cfg, role, []))
        assert doc["locale"] == "en_US.UTF-8"
        assert any("salt" in str(pkg) for pkg in doc["packages"])
        assert doc["users"][2]["ssh_authorized_keys"] == ["ssh-rsa KEY me"]
        for wf in doc.get("write_files", []):
            json.loads(wf["content"])
    master = json.loads(sl.build_cloudinit(cfg, "master", []))
    assert master["packages"][0].startswith("salt-master=")
    assert master["write_files"][0]["path"] == "/etc/salt/master.d/samutev.conf"
    minion = json.loads(sl.build_cloudinit(cfg, "minion", []))
    assert "write_files" not in minion  # empty lists fail the cloud-init schema
    masterless = json.loads(sl.build_cloudinit(cfg, "masterless", []))
    assert json.loads(masterless["write_files"][0]["content"])["file_client"] == "local"


def test_cloudinit_ca_certs_and_extras(tmp_path):
    cfg = sl.Config(salt_base=str(tmp_path))
    doc = json.loads(sl.build_cloudinit(cfg, "minion", ["CERT1", "CERT2"]))
    assert doc["ca_certs"] == {"trusted": ["CERT1", "CERT2"]}
    cfg.cloud_init = {"package_upgrade": True, "ssh_authorized_keys": ["extra"]}
    doc = json.loads(sl.build_cloudinit(cfg, "minion", []))
    assert doc["package_upgrade"] is True
    assert doc["ssh_authorized_keys"] == ["extra"]
    assert "packages" in doc  # generated parts stay


def test_cloudinit_multiple_repo_roots(tmp_path):
    """localstore/salt-dev-pillars override all repos, repos override each
    other in config order (salt resolves same-named states from the first
    matching root)."""
    cfg = sl.Config(
        salt_base=str(tmp_path),
        salt_state_repos=["states-a", "states-b"],
        salt_pillar_repos=["pillars-a", "pillars-b"],
    )
    for role in ("master", "masterless"):
        doc = json.loads(sl.build_cloudinit(cfg, role, []))
        conf = json.loads(doc["write_files"][0]["content"])
        assert conf["file_roots"]["base"] == [
            "/srv/salt/localstore",
            "/srv/salt/states-a",
            "/srv/salt/states-b",
        ]
        assert conf["pillar_roots"]["base"] == [
            "/srv/salt/salt-dev-pillars",
            "/srv/salt/pillars-a",
            "/srv/salt/pillars-b",
        ]


# ---------------------------------------------------------------------------
# providers (no cli calls)


def test_gcp_sizing():
    g = sl.Gcp(sl.Config(gcp_zone="europe-west4-a"))
    assert g.region == "europe-west4"
    assert g._machine_type(sl.VmSpec("x", 2, 1.0, 10)) == "custom-2-1024"
    assert g._machine_type(sl.VmSpec("x", 4, 8.0, 10)) == "custom-4-8192"
    assert g._machine_type(sl.VmSpec("x", 3, 1.0, 10)) == "e2-micro"  # odd cpu
    assert g._machine_type(sl.VmSpec("x", 2, 20.0, 10)) == "e2-micro"  # too much ram
    assert g.disk_size(sl.VmSpec("x", 2, 1.0, 4)) == 10  # gcp minimum
    assert sl.Multipass(sl.Config()).disk_size(sl.VmSpec("x", 2, 1.0, 4)) == 4


def test_session_names():
    assert sl.Mutagen.session_name("vm1", "salt-states") == "samutev-vm1-salt-states"
    assert sl.Mutagen.session_name("Test_VM", "a.b") == "samutev-test-vm-a-b"


def test_purge_host_key(tmp_path, monkeypatch):
    """multipass reuses the ips of deleted vms - stale known_hosts entries
    must be dropped before bootstrapping into such an ip, since ssh.config
    uses accept-new, which *rejects* changed keys"""
    calls: list[list[str]] = []
    monkeypatch.setattr(sl, "run", lambda cmd, **kw: calls.append(cmd))
    ssh = sl.Ssh(tmp_path, sl.Config(my_ssh_pub_key="ssh-ed25519 AAAA test"))
    ssh.purge_host_key("10.1.2.3")
    assert calls == [["ssh-keygen", "-f", str(ssh.known_hosts), "-R", "10.1.2.3"]]


def test_multipass_info_json_both_schemas(monkeypatch):
    """multipass < 1.16 uses 'instance_info', >= 1.16 uses 'info'."""
    payload = {"errors": [], "info": {"m": {"state": "Running", "ipv4": ["10.0.0.9"]}}}

    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")

    monkeypatch.setattr(sl, "run", fake_run)
    provider = sl.Multipass(sl.Config())
    assert provider.ip("m") == "10.0.0.9"
    assert provider.exists("m") and not provider.exists("other")
    payload = {"instance_info": {"m": {"state": "Running", "ipv4": ["10.0.0.8"]}}}
    assert provider.ip("m") == "10.0.0.8"


# ---------------------------------------------------------------------------
# state


def test_state_roundtrip():
    home = Path(tempfile.mkdtemp())
    state = sl.State(home)
    state.put("vm1", ip="1.2.3.4", role="master")
    state.put("vm1", sessions=["s1"])
    reloaded = sl.State(home)
    assert reloaded.get("vm1") == {"ip": "1.2.3.4", "role": "master", "sessions": ["s1"]}
    reloaded.remove("vm1")
    assert sl.State(home).get("vm1") is None


# ---------------------------------------------------------------------------
# key pre-seeding / salt key script output parsing


class FakeSsh:
    def __init__(self, stdout):
        self.stdout = stdout

    def exec(self, ip, cmd, **kw):
        return subprocess.CompletedProcess(["ssh"], 0, self.stdout, "")


def test_preseed_key_parsing():
    out = (
        "==PRIV m1==\nPRIV1\n==PUB m1==\nPUB1\n"
        "==PRIV m2==\nPRIV2\n==PUB m2==\nPUB2\n"
        "==MASTERPUB==\nMPUB\n"
    )
    keys, master_pub = sl.preseed_minion_keys(FakeSsh(out), "10.0.0.1", ["m1", "m2"])
    assert keys["m1"] == ("PRIV1\n", "PUB1\n")
    assert keys["m2"] == ("PRIV2\n", "PUB2\n")
    assert master_pub.strip() == "MPUB"


def test_preseed_key_parsing_incomplete():
    out = "==PRIV m1==\nPRIV1\n==MASTERPUB==\nMPUB\n"
    with pytest.raises(sl.AppError):
        sl.preseed_minion_keys(FakeSsh(out), "10.0.0.1", ["m1"])


# ---------------------------------------------------------------------------
# migration


def test_migrate_conf():
    old = (
        'salt_base="/home/me/salt"\n'
        'salt_version="3006.28"\n'
        'salt_pillar_repo="ssc-pillars"\n'
        'salt_state_repo="salt-states"\n'
        'my_ssh_pub_key="ssh-ed25519 AAA me"\n'
        'trusted_ca_certs=("/a.crt" "/b.crt")\n'
        'DEFAULT_GCP_ZONE="us-east1-b"\n'
        'CLOUDINIT_1_header="\n#cloud-config\n"\n'
    )
    toml_text = sl.migrate_conf(old)
    import tomllib

    data = tomllib.loads(toml_text)
    assert data["samutev"]["salt_base"] == "/home/me/salt"
    assert data["samutev"]["salt_pillar_repos"] == ["ssc-pillars"]
    assert data["samutev"]["salt_state_repos"] == ["salt-states"]
    assert data["samutev"]["trusted_ca_certs"] == ["/a.crt", "/b.crt"]
    assert data["gcp"]["zone"] == "us-east1-b"


# ---------------------------------------------------------------------------
# max_parallel (concurrency limit)


def test_max_parallel_defaults_and_override(tmp_path):
    default = sl.load_config(write_config(tmp_path))
    assert default.provider == "multipass"
    assert default.parallel_limit() == 2  # multipass default
    default.provider = "gcp"
    assert default.parallel_limit() == 8  # gcp default
    path = tmp_path / "explicit.toml"
    path.write_text('[samutev]\nsalt_base = "/tmp"\nprovider = "gcp"\n[vm]\nmax_parallel = 5\n')
    cfg = sl.load_config(path)
    assert cfg.parallel_limit() == 5  # explicit value wins over the provider default


@pytest.mark.parametrize("value", ["0", "-1", "true"])
def test_max_parallel_rejects_invalid(tmp_path, value):
    path = tmp_path / "bad.toml"
    path.write_text(f'[samutev]\nsalt_base = "/tmp"\n[vm]\nmax_parallel = {value}\n')
    with pytest.raises(sl.AppError):
        sl.load_config(path)


# ---------------------------------------------------------------------------
# orchestration (loads the 'samutev' executable as a module)


def _load_executable():
    path = Path(__file__).resolve().parent.parent / "samutev"
    loader = importlib.machinery.SourceFileLoader("samutev_cli", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("samutev_cli", loader))
    loader.exec_module(module)
    return module


cli = _load_executable()


def test_cli_parser_parallel():
    assert cli.build_parser().parse_args(["-n", "vm1"]).parallel is None
    assert cli.build_parser().parse_args(["--parallel", "3", "-n", "vm1"]).parallel == 3


def test_timings_record_and_report(capsys):
    t = cli.Timings()
    t.record("m1", "launch", 1.2)
    t.record("m1", "launch", 0.8)  # accumulates
    t.record("m1", "master", 3)
    t.record("v1", "launch", 2)
    t.report()
    lines = [line.strip().split() for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert lines[0] == ["timings", "per", "vm", "(seconds):"]
    assert lines[1] == ["vm", "launch", "master", "total"]
    assert lines[2] == ["m1", "2", "3", "5"]
    assert lines[3] == ["v1", "2", "-", "2"]
    cli.Timings().report()  # empty -> prints nothing
    assert capsys.readouterr().out == ""


def test_run_parallel_limits_concurrency_and_rolls():
    """The pool behind the bootstrap queue: never more than 'limit' tasks at
    once - but rolling, the third task starts when the *fast* second one
    frees its slot, not when the slow first one ends (no batch barrier)."""
    lock = threading.Lock()
    state = {"active": 0, "peak": 0}
    events: list[tuple[str, str]] = []

    def task(name: str, dur: float) -> None:
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            events.append(("start", name))
        time.sleep(dur)
        with lock:
            state["active"] -= 1
            events.append(("end", name))

    cli.run_parallel([(task, "a", 0.30), (task, "b", 0.02), (task, "c", 0.02)], limit=2)
    assert state["peak"] == 2
    assert events.index(("start", "c")) < events.index(("end", "a"))
