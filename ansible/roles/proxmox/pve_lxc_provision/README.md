# pve_lxc_provision

Provisions and updates Proxmox LXC containers from cluster-level `pve_lxcs` inventory definitions.

## DNS

- Per-container DNS overrides remain available with `nameserver` and `searchdomain` in the individual LXC definition.
- If those fields are omitted, the role inherits site-wide DNS defaults from:
  - `site_nameservers`
  - `site_search_domains`

## Inventory

Example:

```yaml
pve_lxcs:
  sonarr01:
    vmid: 111
    hostname: sonarr01.aah.muffn.io
    node: pve03
    network_ip: "10.82.10.111/24"
    network_gw: "10.82.10.1"
    network_vlan: 710
    # Optional explicit overrides:
    # nameserver: "10.82.7.102 1.1.1.1"
    # searchdomain: "aah.muffn.io lcy.muffn.io"
```

## HA rules

Cluster HA rules (Proxmox VE 9+) come from `pve_ha_rules` in the cluster's group_vars, e.g. `group_vars/aah-cluster01/ha_rules.yml`. Resources are `pve_lxcs` keys and resolve to `ct:<vmid>`; every member must already be an HA resource, otherwise the rule is skipped with a warning.

```yaml
pve_ha_rules:
  downloads-scratch:
    type: resource-affinity   # or node-affinity (with nodes: [pve03:2, pve04], strict: false)
    affinity: positive        # keep together; negative keeps apart
    resources: [sabnzbd01, sonarr01, radarr01]
    comment: "Share host-local /mnt/scratch/downloads"
```

Rules are reconciled on every provision run (tag `ha_rules`). Rule comments carry `pve_lxc_ha_rules_comment_prefix`; a rule with that prefix that is no longer defined is deleted, and rules created by hand are left alone. Use a positive rule for guests that bind-mount the same host-local path such as `/mnt/scratch`, which is not shared between nodes.
