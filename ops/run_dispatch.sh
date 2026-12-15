#!/bin/bash
set -euo pipefail

require_env() {
  local name=$1
  if [ -z "${!name:-}" ]; then
    echo "Required environment variable '$name' is not set" >&2
    exit 1
  fi
}

# Unlock git-crypt and write vault password file
require_env GIT_CRYPT_KEY
require_env VAULT_PASSWORD

printf '%s' "$GIT_CRYPT_KEY" | base64 -d | git-crypt unlock -

python3 - <<'PY'
from pathlib import Path
import subprocess
import sys

files = subprocess.run(
    ["git", "ls-files", "-z"],
    check=True,
    capture_output=True,
).stdout.decode().split("\0")

bad = []
for rel in files:
    if not rel:
        continue
    attr = subprocess.run(
        ["git", "check-attr", "filter", "--", rel],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    if "filter: git-crypt" not in attr:
        continue
    path = Path(rel)
    if path.is_file() and path.read_bytes().startswith(b"\x00GITCRYPT\x00"):
        bad.append(rel)

if bad:
    print("git-crypt unlock did not decrypt these files:", file=sys.stderr)
    for rel in bad:
        print(f"  {rel}", file=sys.stderr)
    sys.exit(1)
PY

printf '%s\n' "$VAULT_PASSWORD" > /tmp/.vault_password
chmod 600 /tmp/.vault_password

SHA=$(git rev-parse HEAD)
# Each stage keeps its own last-successful SHA, so a failure in one stage does
# not replay the others. Within Ansible, dispatch_ledger.json records commands
# that already succeeded since the Ansible marker.
LAST_SHA_FILE="/opt/github-runner/last_dispatched_sha"
TF_SHA_FILE="/opt/github-runner/last_terraform_sha"
BOOT_SHA_FILE="/opt/github-runner/last_bootstrap_sha"
LAST_SHA=$(cat "$LAST_SHA_FILE" 2>/dev/null || echo "")
TF_SHA=$(cat "$TF_SHA_FILE" 2>/dev/null || echo "$LAST_SHA")
BOOT_SHA=$(cat "$BOOT_SHA_FILE" 2>/dev/null || echo "$TF_SHA")
export LAST_SUCCESSFUL_SHA="$LAST_SHA"

if [ "$SHA" = "$LAST_SHA" ] && [ "$SHA" = "$TF_SHA" ] && [ "$SHA" = "$BOOT_SHA" ]; then
  echo "Skipping dispatch: commit $SHA already processed"
  exit 0
fi

# Never deploy a commit older than the last deployed one: diffing backwards
# would redeploy old versions (e.g. a re-run of an old workflow run, or CI for
# an older commit finishing after a newer one).
for marker in "$LAST_SHA" "$TF_SHA" "$BOOT_SHA"; do
  if [ -n "$marker" ] && git cat-file -e "${marker}^{commit}" 2>/dev/null \
    && ! git merge-base --is-ancestor "$marker" "$SHA"; then
    echo "Skipping dispatch: $SHA does not descend from last dispatched $marker"
    exit 0
  fi
done

GITHUB_REPO="monstermuffin/Infrastructure"
CONTEXT="ansible/dispatch"

post_status() {
  local state=$1
  local description=$2
  curl -fsS -X POST \
    -H "Authorization: token ${GITHUB_TOKEN:-}" \
    -H "Content-Type: application/json" \
    -d "{\"state\":\"${state}\",\"context\":\"${CONTEXT}\",\"description\":\"${description}\"}" \
    "https://api.github.com/repos/${GITHUB_REPO}/statuses/${SHA}" \
    > /dev/null || echo "WARNING: failed to post '${state}' commit status" >&2
}

post_status "pending" "Dispatch running..."

run_ansible() {
  python3 ops/dispatch.py && bash /tmp/dispatch_cmds.sh
}

run_terraform() {
  local tfvars_file plan_rc=0
  local plan_args=(-input=false -parallelism=1 -lock-timeout=10m -detailed-exitcode -out=tfplan)
  tfvars_file=$(python3 ops/proxmox_vm_dispatch.py resolve-tfvars --base "${TF_SHA:-}" --head "$SHA")
  python3 ops/gen_lxc_dns.py
  terraform -chdir=tf init -input=false
  if [ -n "$tfvars_file" ]; then
    plan_args+=(-var-file="$tfvars_file")
  fi

  # -detailed-exitcode: 0 = no changes, 1 = error, 2 = changes present
  terraform -chdir=tf plan "${plan_args[@]}" || plan_rc=$?
  case "$plan_rc" in
    0) echo "Terraform plan: no changes"; return 0 ;;
    2) ;;
    *) return 1 ;;
  esac

  if ! python3 ops/tf_plan_guard.py tf tfplan; then
    if [ "${TF_ALLOW_DESTROY:-false}" != "true" ]; then
      echo "::error title=Terraform plan needs approval::Plan deletes or replaces resources. Review it, then run the Deploy workflow manually with allow_destroy enabled."
      rm -f tf/tfplan
      return 1
    fi
    echo "allow_destroy set: applying destructive plan"
  fi

  local apply_rc=0
  terraform -chdir=tf apply -input=false -parallelism=1 -lock-timeout=10m tfplan || apply_rc=$?
  rm -f tf/tfplan
  return "$apply_rc"
}

changed_vm_hosts() {
  if [ -n "$BOOT_SHA" ] && git cat-file -e "${BOOT_SHA}^{commit}" 2>/dev/null; then
    python3 ops/proxmox_vm_dispatch.py changed-names --base "$BOOT_SHA" --head "$SHA"
  else
    python3 ops/proxmox_vm_dispatch.py changed-names --head "$SHA"
  fi
}

tf_files_changed() {
  # tf/ changes, or LXC inventory paths that gen_lxc_dns.py reads for DNS records
  local patterns=(tf/ ansible/inventory/group_vars/*/lxc/ ansible/inventory/host_vars/pve*/lxc/)
  if [ -n "$TF_SHA" ] && git cat-file -e "${TF_SHA}^{commit}" 2>/dev/null; then
    git diff --name-only "$TF_SHA" "$SHA" -- "${patterns[@]}"
  else
    git diff-tree --no-commit-id -r --name-only "$SHA" -- "${patterns[@]}"
  fi
}

preflight_vm_check() {
  local base="${TF_SHA:-}"
  local args=()
  if [ -n "$base" ] && git cat-file -e "${base}^{commit}" 2>/dev/null; then
    args+=(--base "$base")
  fi
  python3 ops/preflight_guest_check.py "${args[@]}" --head "$SHA"
}

run_vm_bootstrap() {
  local vm_limit
  vm_limit=$(changed_vm_hosts)

  if [ -z "$vm_limit" ]; then
    echo "No Terraform-managed VM definitions changed; skipping VM bootstrap"
    return 0
  fi

  echo "Bootstrapping Terraform-managed VMs: $vm_limit"
  (
    cd ansible
    mkdir -p /tmp/ansible-cp
    ANSIBLE_LOCAL_TEMP=/tmp \
    ANSIBLE_SSH_CONTROL_PATH_DIR=/tmp/ansible-cp \
    ansible-playbook playbooks/linux/manage.yml -e target="$vm_limit" -e dispatch_fail_offline=true --limit "$vm_limit"
  )
}

ansible_status=0
terraform_status=0
bootstrap_status=0
ansible_result="already done"
terraform_result="already done"
bootstrap_result="already done"

if [ "$SHA" != "$LAST_SHA" ]; then
  rm -f /tmp/dispatch_results.tsv
  if run_ansible; then
    ansible_result="ok"
    echo "$SHA" > "$LAST_SHA_FILE"
  else
    ansible_status=1
    ansible_result="failed"
  fi
  python3 ops/dispatch.py --finish "$SHA" || echo "WARNING: failed to record dispatch results" >&2
fi

if [ "$SHA" != "$TF_SHA" ]; then
  if [ -z "$(tf_files_changed)" ]; then
    echo "No tf/ files changed; skipping Terraform"
    terraform_result="no changes"
  elif preflight_vm_check && run_terraform; then
    terraform_result="ok"
  else
    terraform_status=1
    terraform_result="failed"
  fi
  if [ "$terraform_status" -eq 0 ]; then
    echo "$SHA" > "$TF_SHA_FILE"
  fi
fi

# Bootstrap is independent of Ansible — only skip if Terraform itself failed,
# since there would be nothing to bootstrap.
if [ "$SHA" != "$BOOT_SHA" ]; then
  if [ "$terraform_status" -ne 0 ]; then
    echo "Skipping VM bootstrap: Terraform did not complete successfully"
    bootstrap_status=1
    bootstrap_result="skipped (Terraform failed)"
  elif run_vm_bootstrap; then
    bootstrap_result="ok"
    echo "$SHA" > "$BOOT_SHA_FILE"
  else
    bootstrap_status=1
    bootstrap_result="failed"
  fi
fi

if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  {
    echo "### Stages"
    echo ""
    echo "| Stage | Result |"
    echo "|---|---|"
    echo "| Ansible | $ansible_result |"
    echo "| Terraform | $terraform_result |"
    echo "| VM bootstrap | $bootstrap_result |"
    echo ""
  } >> "$GITHUB_STEP_SUMMARY"
fi

overall_status=$(( ansible_status | terraform_status | bootstrap_status ))

if [ "$overall_status" -eq 0 ]; then
  post_status "success" "Dispatch succeeded"
else
  post_status "failure" "Dispatch failed"
  exit 1
fi
