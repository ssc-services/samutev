#!/bin/bash
#
# Script to launch or delaunch multipass (or gcp) vms with masterless minion(s)
# for easy testing of salt states
#
# 2020-10-21 RO
# 2020-11-18 TS
# 2021-02-10 TS added first poc for gcp capability
# 2026-12-01 RO configurable salt version, state and pillar repo names, trusted ca certs, default gcp zone and fallback machine type

# default provider is multipass
PROV=${PROVIDER:-multipass}
PROV=${PROV,,}

case "${PROV}" in
  multipass | gcp) ;;
  *)
    echo
    echo " unsupported PROVIDER=\"${PROVIDER}\" - valid values are: multipass, gcp"
    echo
    exit 22
    ;;
esac

is_multipass() { [ "${PROV}" = "multipass" ]; }

# set default values for resource settings (applies to help text and code)
C_DEFAULT=2
M_DEFAULT=1
# gcp image minimum is 10G
GCP_MINIMUM_DISK=10
if is_multipass; then D_DEFAULT=4; else D_DEFAULT=${GCP_MINIMUM_DISK}; fi

# timeouts in seconds for the wait loops
WAIT_SSH_TIMEOUT=600
WAIT_CLOUDINIT_TIMEOUT=900
WAIT_MINIONS_TIMEOUT=600

SSH_OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=10)

scriptpath=$(readlink -f "${0}")

# defaults for settings introduced after a conf file was first created
# they have to be set before sourcing the conf, because the CLOUDINIT_* strings in there use them
: "${salt_version:=3006.28}"
: "${salt_state_repo:=salt-states}"
: "${salt_pillar_repo:=salt-pillars}"

# shellcheck source=samutev.conf.template
source "${scriptpath%.*}".conf

if [ ! -d "$salt_base" ]; then
  echo
  echo " configured salt_base=\"$salt_base\" not found!"
  echo " please configure a valid directory"
  echo
  exit 23
fi

# build the cloudinit ca_certs section from the certificate files configured in trusted_ca_certs
# only the certificates' paths are configured here, the certificates themselves stay outside of git
CLOUDINIT_ca_certs=""
# shellcheck disable=SC2154
if [ "${#trusted_ca_certs[@]}" -gt 0 ]; then
  for CA_CERT in "${trusted_ca_certs[@]}"; do
    if [ ! -e "$CA_CERT" ]; then
      # an empty array expands to one empty element on bash < 4.4 -> ignore it
      [ -z "$CA_CERT" ] && continue
      echo
      echo " configured trusted_ca_certs entry \"$CA_CERT\" not found!"
      echo " please configure a readable absolute path to a PEM certificate file"
      echo
      exit 24
    fi
    case "$CA_CERT" in
      /*) ;;
      *)
        echo
        echo " configured trusted_ca_certs entry \"$CA_CERT\" is not an absolute path!"
        echo
        exit 24
        ;;
    esac
    if [ ! -r "$CA_CERT" ]; then
      echo
      echo " configured trusted_ca_certs entry \"$CA_CERT\" is not readable!"
      echo
      exit 24
    fi
    if ! grep -q -- "-----BEGIN CERTIFICATE-----" "$CA_CERT"; then
      echo
      echo " configured trusted_ca_certs entry \"$CA_CERT\" contains no PEM certificate!"
      echo
      exit 24
    fi
    # a file may hold more than one certificate -> emit one cloudinit entry per certificate,
    # because update-ca-certificates inside the VM only picks up the first one of a file
    CLOUDINIT_ca_certs="$CLOUDINIT_ca_certs$(
      awk '/-----BEGIN CERTIFICATE-----/{print "  - |"; p=1} p{print "    " $0} /-----END CERTIFICATE-----/{p=0}' "$CA_CERT"
    )"$'\n'
  done
  CLOUDINIT_ca_certs="
ca_certs:
  trusted:
$(printf %s "$CLOUDINIT_ca_certs")"
fi

# shellcheck disable=SC2154
if [ -z "$my_ssh_pub_key" ]; then
  if is_multipass; then
    echo "WARNING: my_ssh_pub_key is not configured in samutev.conf - ssh into the vms will not work (multipass shell/exec still does)."
  else
    echo
    echo " configured my_ssh_pub_key is empty!"
    echo " provider $PROV needs it to reach the vms via ssh"
    echo
    exit 25
  fi
fi

if is_multipass; then
  MAIN_DEP=multipass
  INSTALL_HINT="snap install multipass"
else
  MAIN_DEP=gcloud
  INSTALL_HINT="snap install google-cloud-sdk --classic\n Run 'gcloud init' afterwards"
fi

if ! command -v "${MAIN_DEP}" >/dev/null 2>&1; then
  echo
  echo " please install ${MAIN_DEP} to use samutev with provider $PROV"
  echo -e " =>  ${INSTALL_HINT}"
  echo
  exit 42
fi

# TBD check that gcloud init was done

if ! is_multipass; then
  if ! command -v autossh >/dev/null 2>&1 || ! dpkg-query -W -f='${Status}' nfs-kernel-server 2>/dev/null | grep -q "install ok installed"; then
    echo
    echo " please install nfs-kernel-server and autossh to use samutev with provider $PROV"
    echo " =>  apt install -y nfs-kernel-server portmap autossh"
    echo
    exit 255
  fi
fi

# multipass: one line per Ubuntu LTS image: "<version> <codename> <1 if aliased to lts, else 0>"
function multipass_lts_images() {
  multipass find --format csv 2>/dev/null | awk -F, '
    NR > 1 && $4 == "Ubuntu" && $5 ~ /LTS/ {
      codename = ""; lts = 0
      n = split($3, aliases, ";")
      for (i = 1; i <= n; i++) {
        if (aliases[i] == "lts") lts = 1
        else if (aliases[i] != "ubuntu" && codename == "") codename = aliases[i]
      }
      print $1, codename, lts
    }'
}

# gcp: one line per Ubuntu minimal LTS image family (amd64), oldest first
function gcp_lts_families() {
  gcloud compute images list --filter="family~^ubuntu-minimal-[0-9]+-lts" --format="value(family)" 2>/dev/null | grep -v arm64 | sort -uV
}

# resolve a release (version, codename, gcp family or "lts") to
# IMAGE_LAUNCH (what is passed to the provider), IMAGE_CODE (e.g. 24.04) and IMAGE_CODENAME (e.g. noble)
function resolve_image() {
  local req=${1:-lts} line fam
  IMAGE_LAUNCH="" IMAGE_CODE="" IMAGE_CODENAME=""
  if is_multipass; then
    line=$(multipass_lts_images | awk -v r="$req" '$1 == r || $2 == r || (r == "lts" && $3 == 1) { print; exit }')
    [ -z "$line" ] && return 1
    read -r IMAGE_CODE IMAGE_CODENAME _ <<< "$line"
    IMAGE_LAUNCH=$IMAGE_CODE
  else
    if [ "$req" = "lts" ]; then
      fam=$(gcp_lts_families | tail -n1)
    else
      fam=$(gcp_lts_families | awk -F- -v r="$req" -v v="${req//./}" '$0 == r || $3 == v { f = $0 } END { if (f) print f }')
    fi
    [ -z "$fam" ] && return 1
    IMAGE_LAUNCH=$fam
    IMAGE_CODE=$(echo "$fam" | awk -F- '{ print substr($3, 1, 2) "." substr($3, 3, 2) }')
    IMAGE_CODENAME=$(gcloud compute images describe-from-family "$fam" --project=ubuntu-os-cloud --format="value(name)" 2>/dev/null | awk -F- '{ print $4 }')
  fi
}

function help() {
  local scriptname lts_alias
  scriptname="$(basename "${0}")"
  if resolve_image lts; then
    if is_multipass; then lts_alias=$IMAGE_CODENAME; else lts_alias=$IMAGE_LAUNCH; fi
  else
    lts_alias="<unknown>"
  fi
  echo "Usage:"
  echo "  ${scriptname} -h                        display this help message"
  echo "  ${scriptname} [-r <release>] -n <VM>    new    <VM> with masterless minion"
  echo "  ${scriptname} [-r <release>] -s <VM>    new    <VM> with minion and salt master, first vm => saltmaster, minimum of 2 vms"
  echo "  ${scriptname} -d <VM>                   delete <VM>"
  echo "  ${scriptname} -l                        list vms"
  echo
  echo "                                         <release>: default is 'lts' aliased to '${lts_alias}'"
  echo "                                         Other available options are:"
  if is_multipass; then
    multipass_lts_images | awk '{ printf "                                           - %s (or %s%s)\n", $1, $2, ($3 == 1 ? " or lts" : "") }'
  else
    gcp_lts_families | sed 's@^@                                           - @g'
  fi
  echo
  echo "Examples:"
  echo "  ${scriptname} -n  testvm                                 launch new testvm            as masterless minion"
  echo "  ${scriptname} -n 'testvm1 testvm2 testvm3'               launch multiple new testvms  as masterless minions"
  echo "  ${scriptname} -n 'testvm1:c2:m1:d3 testvm2:c4:m2'        launch multiple new testvms  as masterless minions"
  echo "                                                          with special settings for cpu, memory and disk:"
  echo "                                                            - testvm1 with: c2 => 2 cpu, m1 => 1GB memory and d3 => 3GB disk"
  echo "                                                            - testvm2 with: c4 => 4 cpu, m2 => 2GB memory"
  echo "                                                              (defaults are c${C_DEFAULT} m${M_DEFAULT} d${D_DEFAULT})"
  echo
  echo "  ${scriptname} -s 'salt-master1 testvm1 testvm2 testvm3'  launch a saltmaster with multiple new testvms"
  echo "                                                            - First vm = saltmaster"
  echo "                                                            - Minimum = 2 vms"
  echo "  ${scriptname} -s 'salt-master1:c2:m2:d6 testvm1'         same as above but with custom resource settings"
  echo
  echo "  ${scriptname} -d  testvm                                 delaunch/delete testvm"
  echo "  ${scriptname} -d 'testvm1 testvm2 testvm3'               delaunch/delete multiple testvms"
  echo
}

# Parse options
IMAGE_REQ=""
unset MasterlessVMs_2_CREATE MasterVMs_2_CREATE VMs_2_DELETE
while (("$#")); do
  case "$1" in
  -h | --help)
    help
    exit 0
    ;;
  -n | --new)
    if [ -n "$2" ] && [ "${2:0:1}" != "-" ]; then
      MasterlessVMs_2_CREATE=$2
      shift 2
    else
      echo "Error: Argument for $1 is missing" >&2
      exit 1
    fi
    ;;
  -s | --new-with-saltmaster)
    if [ -n "$2" ] && [ "${2:0:1}" != "-" ]; then
      MasterVMs_2_CREATE=$2
      counter=0
      for i in $MasterVMs_2_CREATE; do counter=$((counter + 1)); done
      if [ $counter -lt 2 ]; then
        echo "Error: need minimum 2 vms - 1 saltmaster-vm and 1 minion-vm"
        exit 2
      fi
      shift 2
    else
      echo "Error: Argument for $1 is missing" >&2
      exit 1
    fi
    ;;
  -d | --delete)
    if [ -n "$2" ] && [ "${2:0:1}" != "-" ]; then
      VMs_2_DELETE=$2
      shift 2
    else
      echo "Error: Argument for $1 is missing" >&2
      exit 1
    fi
    ;;
  -l | --list)
    if is_multipass; then multipass list; else gcloud compute instances list; fi
    shift
    ;;
  -r)
    if [ -n "$2" ] && [ "${2:0:1}" != "-" ]; then
      IMAGE_REQ="$2"
      shift 2
    else
      echo "Error: Argument for $1 is missing" >&2
      exit 1
    fi
    ;;
  -*) # unsupported flags
    echo "Error: Unsupported flag $1" >&2
    echo
    help
    exit 1
    ;;
  *)
    echo "Error: Unexpected argument $1" >&2
    echo
    help
    exit 1
    ;;
  esac
done

# run a shell command as root inside a vm
function vm_exec() {
  local vm=$1 ip=$2
  shift 2
  if is_multipass; then
    multipass exec "$vm" -- sudo bash -c "$*"
  else
    # shellcheck disable=SC2029
    ssh "${SSH_OPTS[@]}" "root@${ip}" "bash -c $(printf %q "$*")"
  fi
}

function get_vm_ip() {
  if is_multipass; then
    multipass info "$1" --format csv 2>/dev/null | awk -F, 'NR == 2 { print $5 }'
  else
    gcloud compute instances describe "$1" --zone="${DEFAULT_GCP_ZONE}" --format="value(networkInterfaces[0].accessConfigs[0].natIP)" 2>/dev/null
  fi
}

# usage: wait_for <timeout> <interval> <description> <command...>
function wait_for() {
  local timeout=$1 interval=$2 what=$3 start=$SECONDS
  shift 3
  until "$@"; do
    if ((SECONDS - start >= timeout)); then
      echo "ERROR: timed out after ${timeout}s waiting for ${what}" >&2
      return 1
    fi
    echo "Waiting for ${what}..."
    sleep "$interval"
  done
}

function print_total() {
  local duration=$(($(date +%s) - $1))
  printf 'alltogether: %02d:%02d min.\n' $((duration / 60)) $((duration % 60))
}

# gcp: export the salt dirs via nfs to localhost (reached by the vms through a reverse ssh tunnel)
# the exports are shared by all samutev vms, so they are (re)written once and tagged "# samutev"
function add_nfs_exports() {
  local dir opts="localhost(insecure,rw,sync,no_subtree_check,no_root_squash)"
  sudo cp -p /etc/exports /etc/exports.samutev-bak || return 1
  sudo sed -i '/# samutev\( \|$\)/d' /etc/exports
  for dir in "${SALT_DIRS[@]}"; do
    printf '"%s" %s # samutev\n' "${salt_base}/${dir}" "$opts"
  done | sudo tee -a /etc/exports >/dev/null
  if sudo systemctl start nfs-kernel-server && sudo exportfs -ra; then
    sudo rm -f /etc/exports.samutev-bak
  else
    echo "ERROR: activating nfs exports failed - restoring previous /etc/exports" >&2
    sudo cp -p /etc/exports.samutev-bak /etc/exports
    sudo exportfs -ra
    return 1
  fi
}

# gcp: remove the samutev nfs exports once no samutev tunnel is left
function remove_nfs_exports_if_unused() {
  pgrep -f -- "autossh .*-R 2049:localhost:2049" >/dev/null && return 0
  grep -q '# samutev\( \|$\)' /etc/exports || return 0
  sudo sed -i '/# samutev\( \|$\)/d' /etc/exports
  sudo exportfs -ra
}

function mount_salt_dirs() {
  local vm=$1 ip=$2 dir src dst rc=0
  for dir in "${SALT_DIRS[@]}"; do
    src="${salt_base}/${dir}"
    dst="/srv/salt/${dir}"
    vm_exec "$vm" "$ip" "mkdir -p $(printf %q "$dst")" || rc=1
    if is_multipass; then
      multipass mount "$src" "${vm}:${dst}" || rc=1
    else
      vm_exec "$vm" "$ip" "mount -t nfs -o proto=tcp localhost:$(printf %q "$src") $(printf %q "$dst")" || rc=1
    fi
  done
  [ $rc -eq 0 ] || echo "WARNING: not all salt directories could be mounted into ${vm}" >&2
  return $rc
}

TMP_CLOUDINIT=""
# shellcheck disable=SC2317
function cleanup() { [ -n "$TMP_CLOUDINIT" ] && rm -f "$TMP_CLOUDINIT"; }
trap cleanup EXIT

# number of vms successfully launched by the last create_test_VMs call
LAUNCHED_VMS=0

function create_test_VMs() {
  # TBD before doing anything: check all names whether they exist already (shared project!)
  local TYPE=$1 VMs=$2 MASTER_IP=$3 body failed=0
  local VMinput VM VMIP i opts aCPU aMEM aDISK CPU MEM DISK GCP_MACH_TYPE RET
  LAUNCHED_VMS=0

  # build needed cloudinit-file
  # shellcheck disable=SC2154
  case $TYPE in
  "masterless") body=$CLOUDINIT_2_masterless ;;
  "minion") body=$CLOUDINIT_2_minion ;;
  "master") body=$CLOUDINIT_2_master ;;
  esac

  # the multipass snap can only read non-hidden files below $HOME
  if [ -z "$TMP_CLOUDINIT" ]; then
    TMP_CLOUDINIT=$(mktemp "${HOME}/samutev-cloudinit.XXXXXX") || return 1
  fi
  # switch cloud-init config as $RELEASE variables et al sadly seem to be not yet available in this cloudinit version
  # shellcheck disable=SC2154
  echo "$CLOUDINIT_1_header" "$CLOUDINIT_ca_certs" "$body" "$CLOUDINIT_3_user" |
    sed -e "s/xxxIPxxx/${MASTER_IP}/" -e "s@VERSION_ID@${IMAGE_CODE}@g" -e "s@VERSION_CODENAME@${IMAGE_CODENAME}@g" > "$TMP_CLOUDINIT"

  # create VMs
  for VMinput in $VMs; do
    SECONDS=0
    aCPU="" aMEM="" aDISK="" VMIP=""
    VM="${VMinput%%:*}"
    if [[ $VMinput == *:* ]]; then
      IFS=: read -r -a opts <<< "${VMinput#*:}"
      for i in "${opts[@]}"; do
        case $i in
        c*) aCPU=${i#c} ;;
        m*) aMEM=${i#m} ;;
        d*) aDISK=${i#d} ;;
        esac
      done
    fi
    CPU=${aCPU:-$C_DEFAULT}
    MEM=${aMEM:-$M_DEFAULT}
    DISK=${aDISK:-$D_DEFAULT}

    if ! [[ $CPU =~ ^[0-9]+$ && $MEM =~ ^[0-9]+([.][0-9]+)?$ && $DISK =~ ^[0-9]+$ ]]; then
      echo "ERROR: invalid resource settings in '${VMinput}' (expected e.g. ${VM}:c2:m1:d${D_DEFAULT}) - skipping" >&2
      failed=1
      continue
    fi

    if ! is_multipass; then
      GCP_MACH_TYPE=$(gcloud compute machine-types list --filter="CPUS=${CPU} AND zone=${DEFAULT_GCP_ZONE}" 2>/dev/null |
        awk -v m="$(awk -v m="$MEM" 'BEGIN { printf "%.2f", m }')" '$NF == m { print $1; exit }')
      if [ -z "$GCP_MACH_TYPE" ]; then
        echo "WARNING: Invalid compute resource values for gcp (VM '$VM'), falling back to '${FALLBACK_GCP_MACH_TYPE}'."
        GCP_MACH_TYPE=${FALLBACK_GCP_MACH_TYPE}
      fi
      if [ "$DISK" -lt ${GCP_MINIMUM_DISK} ]; then
        echo "WARNING: Disk size '$DISK' (VM '$VM') is below minimum of '${GCP_MINIMUM_DISK}' (for gcp) using '${GCP_MINIMUM_DISK}' instead"
        DISK=${GCP_MINIMUM_DISK}
      fi
    fi

    echo "launching ${VM} ($TYPE with cpu=$CPU mem=${MEM}G disk=${DISK}G${IMAGE_INFO})"
    if is_multipass; then
      multipass launch --cpus "${CPU}" --disk "${DISK}"G --memory "${MEM}"G --name "${VM}" --cloud-init "$TMP_CLOUDINIT" "${IMAGE_LAUNCH}"
    else
      gcloud compute instances create "${VM}" --zone="${DEFAULT_GCP_ZONE}" --machine-type="$GCP_MACH_TYPE" --image-project=ubuntu-os-cloud --image-family="${IMAGE_LAUNCH}" --boot-disk-type=pd-standard --boot-disk-size="${DISK}GB" --metadata-from-file user-data="$TMP_CLOUDINIT"
    fi
    RET=$?
    if [ $RET -ne 0 ]; then
      echo "ERROR: launching ${VM} failed (exit code ${RET}) - skipping its setup" >&2
      echo
      failed=1
      continue
    fi

    if [ "$TYPE" != "minion" ]; then
      if ! is_multipass; then
        VMIP=$(get_vm_ip "$VM")
        if [ -z "$VMIP" ] || ! wait_for "$WAIT_SSH_TIMEOUT" 10 "ssh on ${VM} (${VMIP})" ssh "${SSH_OPTS[@]}" -o BatchMode=yes "root@${VMIP}" true; then
          echo "ERROR: ${VM} is not reachable via ssh - skipping its setup" >&2
          failed=1
          continue
        fi
        add_nfs_exports || failed=1
        autossh -M 0 -f -N -R 2049:localhost:2049 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 "${SSH_OPTS[@]}" "root@${VMIP}"
        if ! vm_exec "$VM" "$VMIP" "timeout ${WAIT_CLOUDINIT_TIMEOUT} bash -c 'until [ -f /var/lib/cloud/instance/boot-finished ]; do echo Waiting for cloud-init to finish...; sleep 5; done'"; then
          echo "ERROR: cloud-init on ${VM} did not finish within ${WAIT_CLOUDINIT_TIMEOUT}s - skipping its setup" >&2
          failed=1
          continue
        fi
      fi
      mount_salt_dirs "$VM" "$VMIP" || failed=1
      if [ "$TYPE" = "master" ]; then
        vm_exec "$VM" "$VMIP" "systemctl restart salt-master" || failed=1
      else
        vm_exec "$VM" "$VMIP" "systemctl restart salt-minion" || failed=1
      fi
      echo
    fi

    LAUNCHED_VMS=$((LAUNCHED_VMS + 1))
    if is_multipass; then
      multipass info "${VM}"
    else
      gcloud compute instances describe "${VM}" --zone="${DEFAULT_GCP_ZONE}" | grep -e ^name -e natIP -e diskSize -e ubuntu-os-cloud | sed 's@^name:@a_name:@g' | sed 's@^  - https.*licenses/@OS: @g' | sed 's@^ *@@g' | sort | sed 's@^a_@@g'
    fi
    echo "launched  ${VM} in $((SECONDS / 60)) minutes and $((SECONDS % 60)) seconds."
    echo
  done
  echo
  return $failed
}

# wait until <count> minion keys have shown up on the master, then accept them
function accept_minion_keys() {
  local master_vm=$1 master_ip=$2 count=$3 script
  # the script runs on the master -> only the timeout and count are expanded locally
  # shellcheck disable=SC2016
  script='end=$((SECONDS + '"${WAIT_MINIONS_TIMEOUT}"'))
while [ "$(find /etc/salt/pki/master/minions_pre /etc/salt/pki/master/minions -type f 2>/dev/null | wc -l)" -lt '"${count}"' ]; do
  if [ "$SECONDS" -ge "$end" ]; then
    echo "ERROR: timed out after '"${WAIT_MINIONS_TIMEOUT}"'s waiting for '"${count}"' minion key(s)" >&2
    salt-key -L
    exit 1
  fi
  echo "Waiting for minions..."
  sleep 5
done
salt-key -A -y
echo
salt-key -L'
  vm_exec "$master_vm" "$master_ip" "$script"
}

function delete_and_purge_VMs() {
  local VMin VM VMIP time_start
  time_start=$(date +%s)
  for VMin in ${1}; do
    SECONDS=0
    VM=${VMin%%:*}
    echo "delaunching $VM"
    echo
    if is_multipass; then
      multipass delete --purge "${VM}"
    else
      VMIP=$(get_vm_ip "$VM")
      gcloud compute instances delete -q --delete-disks=all --zone="${DEFAULT_GCP_ZONE}" "${VM}"
      # only stop the tunnel belonging to this vm
      [ -n "$VMIP" ] && pkill -f -- "autossh .*root@${VMIP//./\\.}\$"
    fi
    echo "delaunched  $VM in $((SECONDS / 60)) minutes and $((SECONDS % 60)) seconds."
    echo
  done
  is_multipass || remove_nfs_exports_if_unused
  print_total "$time_start"
  echo
  if is_multipass; then multipass list; else gcloud compute instances list; fi
  echo
}

function print_tunnel_hint() {
  is_multipass && return
  # below shellcheck is disabled because pgrep ist not an alternative if you want to display the full command line (in contrast to information extraction)
  # shellcheck disable=SC2009
  echo -e "HINT: ssh tunnels are not maintained across reboots yet - re-establish them after reboot by running (foreach IP in <master IP or masterless minion IPs>):\n  $(ps -ef | grep '[a]utossh' | sed 's@^.*/autossh@autossh -f@g' | grep "root")"
}

# --- main
# make sure there is no trailing / - important for some NFS export operations
salt_base=${salt_base%/}
SALT_DIRS=("${salt_state_repo}" "${salt_pillar_repo}" localstore salt-dev-pillars)
if [ ! -d "${salt_base}"/salt-dev-pillars ]; then mkdir "${salt_base}"/salt-dev-pillars; fi
# shellcheck disable=SC2154
if [ ! -f "${salt_base}"/salt-dev-pillars/top.sls ]; then echo "$DEVPILLARS_top" > "${salt_base}"/salt-dev-pillars/top.sls; fi
if [ ! -f "${salt_base}"/salt-dev-pillars/devpillars.sls ]; then echo "$DEVPILLARS" > "${salt_base}"/salt-dev-pillars/devpillars.sls; fi
if [ ! -d "${salt_base}"/localstore ]; then mkdir "${salt_base}"/localstore; fi

RC=0

if [ -n "${MasterlessVMs_2_CREATE+x}" ] || [ -n "${MasterVMs_2_CREATE+x}" ]; then
  for repo in "${salt_state_repo}" "${salt_pillar_repo}"; do
    if [ ! -d "${salt_base}/${repo}" ]; then
      echo
      echo " configured repo \"${salt_base}/${repo}\" not found!"
      echo " please clone it there or adjust salt_state_repo / salt_pillar_repo in samutev.conf"
      echo
      exit 23
    fi
  done
  if ! resolve_image "${IMAGE_REQ}"; then
    echo "Error: release '${IMAGE_REQ:-lts}' is invalid or could not be resolved (see -h for available releases)" >&2
    exit 2
  fi
  IMAGE_INFO=" and image '${IMAGE_LAUNCH}'"
fi

if [ -n "${MasterlessVMs_2_CREATE+x}" ]; then
  time_start=$(date +%s)
  create_test_VMs masterless "${MasterlessVMs_2_CREATE}" || RC=3
  print_total "$time_start"
  echo
  print_tunnel_hint
fi

if [ -n "${MasterVMs_2_CREATE+x}" ]; then
  time_start=$(date +%s)
  read -r MASTER MINION <<< "$MasterVMs_2_CREATE"
  MASTER_VM=${MASTER%%:*}
  if ! create_test_VMs master "${MASTER}" || [ "$LAUNCHED_VMS" -eq 0 ]; then
    echo "ERROR: salt master ${MASTER_VM} could not be set up - not launching the minions" >&2
    exit 3
  fi
  NEW_MASTER_IP=$(get_vm_ip "${MASTER_VM}")
  if [ -z "$NEW_MASTER_IP" ]; then
    echo "ERROR: could not determine the ip of salt master ${MASTER_VM} - not launching the minions" >&2
    exit 3
  fi
  create_test_VMs minion "${MINION}" "$NEW_MASTER_IP" || RC=3

  if [ "$LAUNCHED_VMS" -gt 0 ]; then
    accept_minion_keys "${MASTER_VM}" "$NEW_MASTER_IP" "$LAUNCHED_VMS" || RC=3
  fi

  echo
  print_total "$time_start"

  echo
  echo "READY to go:"
  echo "    ssh root@$NEW_MASTER_IP"
  is_multipass && echo "    (or: multipass shell ${MASTER_VM})"
  echo "    salt '*' test.ping"
  echo
  print_tunnel_hint
fi

if [ -n "${VMs_2_DELETE+x}" ]; then
  delete_and_purge_VMs "$VMs_2_DELETE"
fi

exit $RC
