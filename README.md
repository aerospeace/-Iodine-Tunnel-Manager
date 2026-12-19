# Iodine tunnel toggle

Fill in `TUNNEL_PASSWORD` in `.env`, then run this command from a PowerShell
window in this folder:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\toggle-iodine.ps1
```

Approve the UAC prompt; the elevated window reports the result. Run the same
command again to disconnect. The first run launches iodine in
DNS-only mode (`-r`), adds temporary IPv4 routes, and configures DNS on its
new Wintun adapter. It leaves the original default route and other adapters'
DNS settings in place. If setup is interrupted, run the command again to
remove the recorded changes. Do not delete the state file while connected.

An independently started iodine process matching this server and domain is
stopped by the toggle, but routes or DNS settings created outside the toggle
are not removed. Close any other iodine sessions before connecting.

`.env` is plaintext; only the current user, administrators, and SYSTEM can read
the initial file. The folder has the same restricted access because its
scripts run with administrator privileges. Keep those permissions if moving or
replacing files. `.gitignore` applies
only once this folder is part of a Git repository; it does not encrypt secrets
or remove previously tracked files. Do not commit `.env` or the runtime files.

The tunnel is IPv4-only. IPv6 and more-specific routes such as the local LAN
can bypass it. Windows or applications may also use other DNS servers. There
is no kill switch: traffic may fall back to the original route if the tunnel
stops. Iodine does not encrypt traffic; retain HTTPS or another encryption
layer. No automatic startup is configured.
