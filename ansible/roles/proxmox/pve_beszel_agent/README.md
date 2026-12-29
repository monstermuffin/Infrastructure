# pve_beszel_agent

Enables [Proxmox guest monitoring](https://beszel.dev/guide/proxmox) on an existing Beszel agent. Hosts without the agent are skipped.

The role updates agents older than `pve_beszel_agent_min_version`, creates the `beszel@pve` user with the read-only `PVEAuditor` role, and issues one API token per node. The token secret never leaves the node: it is stored in `/etc/beszel-agent/proxmox.env` (root only) and loaded through a systemd drop-in.

To rotate a token, delete that file on the node and run the playbook again.

Install the agent with the command from the hub's "Add System" dialog first. The hub must be on 0.22.0 or later.

```bash
ansible-playbook playbooks/pve/beszel_agent.yml --limit pve03.aah.muffn.io
```
