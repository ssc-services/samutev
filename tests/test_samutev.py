# SPDX-License-Identifier: MIT
"""Unit tests for samutev_lib (no providers / no network needed)."""

import json
import subprocess
import sys
import tempfile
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
salt_pillar_repo = "ssc-pillars"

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
    assert cfg.salt_pillar_repo == "ssc-pillars"
    assert cfg.cpu == 3
    assert cfg.sync_default_mode == "one-way-replica"
    assert cfg.provider == "multipass"  # default


def test_load_config_profile(tmp_path):
    cfg = sl.load_config(write_config(tmp_path), "work")
    assert cfg.salt_base.endswith("-work")
    assert cfg.sync_default_mode == "two-way-safe"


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
    assert data["samutev"]["salt_pillar_repo"] == "ssc-pillars"
    assert data["samutev"]["trusted_ca_certs"] == ["/a.crt", "/b.crt"]
    assert data["gcp"]["zone"] == "us-east1-b"
