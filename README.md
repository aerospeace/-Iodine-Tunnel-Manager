# Iodine Tunnel for Windows

The Windows application provides settings, connect/disconnect controls, tunnel
addresses and live adapter traffic totals and rates. It uses the existing
PowerShell tunnel manager and an independently installed Windows iodine client
with its Wintun driver. The installer does **not** install iodine or Wintun.

## Installation and use

1. Download the `IodineTunnel-Windows-Setup` artifact from a successful GitHub
   Actions run and execute `IodineTunnel-Setup.exe`. The installer is unsigned,
   so Windows may display a publisher warning.
2. Launch **Iodine Tunnel** from the Start menu and approve the administrator
   prompt. The application and its network operations run elevated; there is
   no additional UAC prompt for connecting or disconnecting.
3. Enter the domain, public server IPv4 address, port (53), tunnel gateway IPv4,
   DNS server IPv4, path to `iodine.exe`, and password. **Import...** can read
   an existing `.env` file. Save settings, or choose whether to save when
   connecting or closing. Unsaved settings can also be used for a connection.
4. Connect. The local address is the tunnel adapter IPv4 address; the peer is
   the configured tunnel gateway. Received/sent totals are Windows adapter
   counters, and rates are calculated from successive samples. They are not
   necessarily counts for the current connection alone.
5. Disconnect before uninstalling. Closing the window normally disconnects and
   removes the recorded network changes. If cleanup fails, the window stays
   open so it can be retried.

Settings are stored in `%LOCALAPPDATA%\IodineTunnel\config.env` for the
account running the elevated application. They are plaintext, including the
password, and can be edited in the GUI or with a text editor while the GUI is
closed. The application uses the profile folder's inherited permissions; make
sure this folder and the selected iodine executable are writable only by
trusted users. The selected executable runs with administrator privileges.
Elevation using a different administrator account uses that account's profile
and configuration.

Runtime state and logs are stored in the same folder. A temporary plaintext
`.connect.env` is used during connection and normally deleted immediately
afterward; if the application is forcibly terminated, delete that file after
recovering the session. If the application or computer stops unexpectedly,
reopen it and use **Disconnect / clean up** before connecting again. Do not
delete `.iodine-state.json` while a session needs cleanup. The GUI refuses to
overwrite an existing session or another iodine process.

## Build

On Windows, with Python 3.12 and Inno Setup 6 installed:

```powershell
python -m pip install pyinstaller==6.11.1
python -m unittest discover -s tests -v
python -m PyInstaller --noconfirm --clean --windowed --uac-admin --name "Iodine Tunnel" --add-data "toggle-iodine.ps1;." iodine_gui.py
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" installer.iss
```

The installer is written to `installer-output\IodineTunnel-Setup.exe`.
GitHub Actions runs the tests and builds and uploads the same installer.
For development, `python iodine_gui.py` requests elevation on launch.

## Legacy command-line toggle

The original `toggle-iodine.ps1` remains available. Copy `.env.example` to
`.env`, fill in all settings including the password, and run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\toggle-iodine.ps1
```

Approve UAC; run it again to disconnect. It stores its state beside the
script, independently of the GUI. Do not run both clients simultaneously.
The legacy toggle can stop an independently started matching iodine process,
but cannot remove routes or DNS settings created outside the toggle.

## Network and security limitations

The tunnel is IPv4-only. IPv6 and more-specific routes such as the local LAN
can bypass it. Windows or applications may also use other DNS servers. There
is no kill switch: traffic may fall back to the original route if the tunnel
stops. Iodine does not encrypt traffic; retain HTTPS or another encryption
layer. No automatic startup is configured. Configuration files and logs must
not be committed; `.gitignore` does not encrypt them.
