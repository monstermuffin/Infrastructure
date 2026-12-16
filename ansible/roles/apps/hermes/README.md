# apps/hermes

Headless Hermes Agent: messaging gateway and webapp as user `hermes` (`/opt/hermes`), Claude and Antigravity subscription CLIs, secrets from Infisical, MCP through mcphub.

## Services

- `hermes-gateway`: runs `hermes gateway` and, with `hermes_webapp_enabled` and a sign-in provider set, the webapp on `:9120`. Only started once `/opt/hermes/.claude/.credentials.json` exists.
- `caddy`: with `hermes_tls_enabled`, HTTPS on 443 for `hermes_tls_hostnames` (self-signed, `tls internal`), proxied to the webapp.
- `hermes-dashboard`: legacy standalone dashboard on `:9119`, removed unless `hermes_dashboard_enabled`.

## Bootstrap

```bash
sudo hermes-relogin all        # claude, hermes model, agy, optional WhatsApp QR
sudo hermes-relogin claude     # or agy, whatsapp, model
```

## Notes

- Hermes only enforces sign-in when the webapp binds a non-loopback address, so keep `hermes_webapp_host` off `127.0.0.1` behind Caddy.
- Updates from the webapp run as `hermes` and cannot restart the unit. Run `systemctl restart hermes-gateway` afterwards, or the running gateway mixes old and new modules (dashboard auth plugins fail to load).
- `config.yaml` is templated; keep model changes in group vars.
- `templates/SOUL.md.j2` is git-crypt encrypted.
