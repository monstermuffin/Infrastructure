#!/bin/bash
# Enabling lingering mounts a tmpfs over /run/user/0 and hides the handles of containers that
# are already running. Recreate them, or netavark cannot remove their port rules on restart.
set -euo pipefail

systemctl start user@0.service
mountpoint -q /run/user/0

for id in $(podman ps -q); do
  read -r pid key < <(podman inspect "$id" --format '{{.State.Pid}} {{.NetworkSettings.SandboxKey}}')
  [[ "$key" == /run/user/0/netns/* && ! -e "$key" ]] || continue
  mkdir -p "$(dirname "$key")"
  touch "$key"
  mount --bind "/proc/$pid/ns/net" "$key"
  echo "restored $key"
done
