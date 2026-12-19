import ctypes
from ctypes import wintypes
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


KEYS = (
    "TUNNEL_DOMAIN", "TUNNEL_SERVER", "TUNNEL_PORT", "TUNNEL_GATEWAY",
    "DNS_SERVER", "IODINE_EXE", "TUNNEL_PASSWORD",
)
LABELS = (
    "Tunnel domain", "Server IPv4", "Server port", "Tunnel gateway IPv4",
    "DNS server IPv4", "iodine.exe", "Tunnel password",
)
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
BUNDLED_IODINE = BASE_DIR / "iodine" / "iodine.exe"
LEGACY_IODINE = r"%USERPROFILE%\scoop\apps\iodine\current\bin\iodine.exe"


def default_iodine_exe():
    if getattr(sys, "frozen", False) and BUNDLED_IODINE.is_file():
        return str(BUNDLED_IODINE)
    return LEGACY_IODINE


DEFAULTS = {
    "TUNNEL_DOMAIN": "",
    "TUNNEL_SERVER": "",
    "TUNNEL_PORT": "53",
    "TUNNEL_GATEWAY": "",
    "DNS_SERVER": "1.1.1.1",
    "IODINE_EXE": default_iodine_exe(),
    "TUNNEL_PASSWORD": "",
}
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def parse_config(text):
    values = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"([A-Z_]+)=(.*)", line)
        if not match:
            raise ValueError(f"Invalid configuration syntax on line {number}.")
        key, value = match.groups()
        if key in values:
            raise ValueError(f"Duplicate configuration key: {key}.")
        if key not in KEYS:
            raise ValueError(f"Unknown configuration key: {key}.")
        values[key] = value
    missing = set(KEYS) - values.keys()
    if missing:
        raise ValueError(f"Missing configuration keys: {', '.join(sorted(missing))}.")
    return values


def serialize_config(values):
    for key in KEYS:
        if "\n" in values[key] or "\r" in values[key]:
            raise ValueError(f"{key} cannot contain a newline.")
    return "".join(f"{key}={values[key]}\n" for key in KEYS)


def prefer_bundled_iodine(values):
    if not BUNDLED_IODINE.is_file():
        return values
    configured = os.path.normcase(os.path.expandvars(values["IODINE_EXE"]))
    legacy = os.path.normcase(os.path.expandvars(LEGACY_IODINE))
    if configured != legacy:
        return values
    return {**values, "IODINE_EXE": str(BUNDLED_IODINE)}


def validate_config(values):
    serialize_config(values)
    if not re.fullmatch(r"(?=.{3,128}$)[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+", values["TUNNEL_DOMAIN"]):
        raise ValueError("Enter a valid tunnel domain.")
    for key in ("TUNNEL_SERVER", "TUNNEL_GATEWAY", "DNS_SERVER"):
        try:
            ipaddress.IPv4Address(values[key])
        except ValueError as exc:
            raise ValueError(f"{key} must be an IPv4 address.") from exc
    if values["TUNNEL_PORT"] != "53":
        raise ValueError("This iodine client uses DNS port 53.")
    if values["DNS_SERVER"] == values["TUNNEL_SERVER"]:
        raise ValueError("The DNS server must differ from the tunnel server.")
    if not values["IODINE_EXE"]:
        raise ValueError("Select iodine.exe.")
    if not values["TUNNEL_PASSWORD"] or len(values["TUNNEL_PASSWORD"].encode("utf-8")) > 32:
        raise ValueError("The tunnel password must be between 1 and 32 UTF-8 bytes.")


def write_config(path, values):
    text = serialize_config(values)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary.write_text(text, encoding="utf-8-sig")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def backend(action, directory, config_path, cancel_path):
    command = [
        str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(BASE_DIR / "toggle-iodine.ps1"),
        "-Action", action, "-RuntimeDirectory", str(directory), "-ConfigPath", str(config_path),
        "-CancelPath", str(cancel_path),
    ]
    timeout = 180 if action == "Connect" else 45
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if action == "Connect":
        log_path = directory / ".gui-connect.log"
        try:
            with log_path.open("w", encoding="utf-8") as log:
                try:
                    completed = subprocess.run(
                        command, stdout=log, stderr=subprocess.STDOUT,
                        timeout=timeout, creationflags=creationflags,
                    )
                except subprocess.TimeoutExpired as exc:
                    log.flush()
                    details = log_path.read_text(encoding="utf-8", errors="replace").strip()
                    try:
                        backend("Disconnect", directory, config_path, cancel_path)
                    except RuntimeError as cleanup_error:
                        details = f"{details}\nCleanup also failed: {cleanup_error}".strip()
                    raise RuntimeError(
                        f"Connection timed out after {timeout} seconds. "
                        f"Cleanup was attempted. See {log_path}.\n{details}"
                    ) from exc
            output = log_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError as exc:
            raise RuntimeError(f"Could not write or read the connection log {log_path}: {exc}") from exc
        if completed.returncode:
            raise RuntimeError(output or f"PowerShell exited with code {completed.returncode}.")
        return output

    completed = subprocess.run(
        command, capture_output=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=creationflags,
    )
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or completed.stdout.strip() or f"PowerShell exited with code {completed.returncode}.")
    return completed.stdout.strip()


def format_bytes(value):
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024 or unit == "TiB":
            return f"{amount:.1f} {unit}"
        amount /= 1024


def traffic_rates(previous, current, elapsed):
    if previous is None or elapsed <= 0:
        return None
    return tuple(max(0, current[i] - previous[i]) / elapsed for i in range(2))


class Application:
    def __init__(self, root, directory):
        self.root = root
        self.directory = directory
        self.config_path = directory / "config.env"
        self.cancel_path = directory / ".iodine-cancel"
        self.events = queue.Queue()
        self.busy = False
        self.active_action = None
        self.closing = False
        self.cancel_requested = False
        self.status_failed = False
        self.load_failed = False
        self.last_sample = None
        self.saved = None
        self.variables = {key: tk.StringVar(value=DEFAULTS[key]) for key in KEYS}
        self.status = tk.StringVar(value="Checking tunnel status...")
        self.addresses = tk.StringVar(value="Local: —    Peer: —")
        self.traffic = tk.StringVar(value="Received: —    Sent: —")
        self.rate = tk.StringVar(value="Download: —    Upload: —")
        self.build()
        self.load_config()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self.drain_events)
        self.poll()

    def build(self):
        self.root.title("Iodine Tunnel")
        frame = ttk.Frame(self.root, padding=16)
        frame.grid(sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)
        for row, (key, label) in enumerate(zip(KEYS, LABELS)):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=3)
            entry = ttk.Entry(frame, textvariable=self.variables[key], width=52, show="*" if key == "TUNNEL_PASSWORD" else "")
            entry.grid(row=row, column=1, sticky="ew", pady=3)
            if key == "IODINE_EXE":
                ttk.Button(frame, text="Browse...", command=self.browse).grid(row=row, column=2, padx=(6, 0))
        buttons = ttk.Frame(frame)
        buttons.grid(row=len(KEYS), column=0, columnspan=3, sticky="w", pady=10)
        ttk.Button(buttons, text="Save settings", command=self.save_config).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Import...", command=self.import_config).pack(side="left", padx=(0, 6))
        self.connect_button = ttk.Button(buttons, text="Connect", command=self.connect)
        self.connect_button.pack(side="left", padx=(0, 6))
        self.disconnect_button = ttk.Button(buttons, text="Disconnect / clean up", command=self.disconnect)
        self.disconnect_button.pack(side="left")
        ttk.Button(buttons, text="Refresh status", command=self.refresh).pack(side="left", padx=(6, 0))
        for offset, variable in enumerate((self.status, self.addresses, self.traffic, self.rate), 1):
            ttk.Label(frame, textvariable=variable).grid(row=len(KEYS) + offset, column=0, columnspan=3, sticky="w", pady=3)
        ttk.Label(frame, text="IPv4 only; iodine is not encrypted and traffic can bypass the tunnel.").grid(
            row=len(KEYS) + 5, column=0, columnspan=3, sticky="w", pady=(10, 0))

    def browse(self):
        path = filedialog.askopenfilename(title="Select iodine.exe", filetypes=[("Executables", "*.exe"), ("All files", "*.*")])
        if path:
            self.variables["IODINE_EXE"].set(path)

    def values(self):
        return {key: variable.get() for key, variable in self.variables.items()}

    def import_config(self):
        path = filedialog.askopenfilename(title="Import configuration", filetypes=[("Configuration files", "*.env"), ("All files", "*.*")])
        if not path:
            return
        try:
            values = parse_config(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror("Import failed", str(exc))
            return
        values = prefer_bundled_iodine(values)
        for key, value in values.items():
            self.variables[key].set(value)

    def load_config(self):
        if not self.config_path.exists():
            self.saved = self.values()
            return
        try:
            values = parse_config(self.config_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError) as exc:
            self.load_failed = True
            messagebox.showerror("Configuration error", f"Could not load {self.config_path}:\n{exc}\n\nCorrect the file or save new settings.")
            return
        original_values = values
        values = prefer_bundled_iodine(values)
        for key, value in values.items():
            self.variables[key].set(value)
        self.saved = original_values

    def save_config(self):
        if self.load_failed and not messagebox.askyesno("Replace configuration?", f"The existing configuration could not be loaded. Replace {self.config_path}?"):
            return False
        try:
            values = self.values()
            write_config(self.config_path, values)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Save failed", str(exc))
            return False
        self.saved = values
        self.load_failed = False
        return True

    def offer_save(self):
        if self.values() == self.saved:
            return True
        choice = messagebox.askyesnocancel("Unsaved settings", f"Save settings to {self.config_path}?")
        return choice is not None and (not choice or self.save_config())

    def run(self, action, values=None):
        if self.busy:
            return
        if action == "Connect":
            try:
                self.cancel_path.unlink(missing_ok=True)
            except OSError as exc:
                messagebox.showerror("Could not start connection", str(exc))
                return
        self.busy = True
        self.active_action = action
        self.connect_button.state(["disabled"])
        if action == "Connect":
            self.disconnect_button.configure(text="Cancel connection")
            self.disconnect_button.state(["!disabled"])
        else:
            self.disconnect_button.configure(text="Disconnect / clean up")
            self.disconnect_button.state(["disabled"])
        if action != "Status":
            self.status.set("Connecting..." if action == "Connect" else "Disconnecting...")

        def worker():
            snapshot = self.directory / ".connect.env"
            result = None
            error = None
            try:
                if values is not None:
                    write_config(snapshot, values)
                result = backend(
                    action, self.directory, snapshot if values is not None else self.config_path,
                    self.cancel_path,
                )
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                error = str(exc)
            finally:
                if values is not None:
                    try:
                        snapshot.unlink(missing_ok=True)
                    except OSError as exc:
                        cleanup_error = f"Could not remove temporary configuration {snapshot}: {exc}"
                        error = f"{error}\n{cleanup_error}" if error else cleanup_error
                if action == "Connect":
                    try:
                        self.cancel_path.unlink(missing_ok=True)
                    except OSError as exc:
                        cleanup_error = f"Could not remove cancellation request {self.cancel_path}: {exc}"
                        error = f"{error}\n{cleanup_error}" if error else cleanup_error
                self.events.put((action, result, error))
        threading.Thread(target=worker, daemon=True).start()

    def connect(self):
        values = self.values()
        try:
            validate_config(values)
        except ValueError as exc:
            messagebox.showerror("Invalid settings", str(exc))
            return
        if self.offer_save():
            self.run("Connect", values)

    def disconnect(self):
        if self.busy and self.active_action == "Connect":
            try:
                self.cancel_path.touch(exist_ok=True)
            except OSError as exc:
                messagebox.showerror("Could not cancel connection", str(exc))
                return
            self.cancel_requested = True
            self.disconnect_button.state(["disabled"])
            self.status.set("Stopping connection and cleaning up...")
            return
        self.run("Disconnect")

    def refresh(self):
        self.status_failed = False
        self.run("Status")

    def poll(self):
        if not self.busy and not self.closing and not self.status_failed:
            self.run("Status")
        self.root.after(3000, self.poll)

    def update_status(self, result):
        data = json.loads(result)
        state = data["State"]
        self.status.set(f"Status: {state}")
        if state != "Connected":
            self.addresses.set("Local: —    Peer: —")
            self.traffic.set("Received: —    Sent: —")
            self.rate.set("Download: —    Upload: —")
            self.last_sample = None
            return
        self.addresses.set(f"Local: {data.get('Local') or '—'}    Peer: {data.get('Peer') or '—'}")
        current = (int(data["Received"]), int(data["Sent"]))
        now = time.monotonic()
        rates = traffic_rates(self.last_sample[1], current, now - self.last_sample[0]) if self.last_sample else None
        self.last_sample = (now, current)
        self.traffic.set(f"Received: {format_bytes(current[0])}    Sent: {format_bytes(current[1])}")
        self.rate.set(f"Download: {format_bytes(rates[0])}/s    Upload: {format_bytes(rates[1])}/s" if rates else "Download: measuring...    Upload: measuring...")

    def drain_events(self):
        try:
            while True:
                action, result, error = self.events.get_nowait()
                if action != "Cleanup":
                    self.busy = False
                    self.active_action = None
                    self.connect_button.state(["!disabled"])
                    self.disconnect_button.state(["!disabled"])
                if error:
                    self.status.set(f"{action} failed")
                    cancelled = (
                        action == "Connect" and self.cancel_requested and
                        "Connection cancelled; cleaning up the tunnel setup." in error and
                        "Cleanup failed:" not in error
                    )
                    if cancelled:
                        self.status.set("Connection cancelled; cleanup complete")
                    else:
                        messagebox.showerror("Tunnel error", error)
                    if action == "Status":
                        self.status_failed = True
                    self.cancel_requested = False
                    if self.closing:
                        if action == "Disconnect":
                            self.closing = False
                        else:
                            self.run("Disconnect")
                    elif cancelled:
                        self.run("Status")
                elif action == "Status":
                    try:
                        self.update_status(result)
                        self.cleanup_stale_snapshot()
                        self.status_failed = False
                    except (ValueError, KeyError, TypeError) as exc:
                        self.status.set("Status unavailable")
                        self.status_failed = True
                        messagebox.showerror("Tunnel status error", str(exc))
                elif action == "Disconnect" and self.closing:
                    self.root.destroy()
                    return
                else:
                    self.cancel_requested = False
                    if self.closing:
                        self.run("Disconnect")
                        continue
                    self.run("Status")
        except queue.Empty:
            pass
        self.root.after(100, self.drain_events)

    def cleanup_stale_snapshot(self):
        snapshot = self.directory / ".connect.env"
        try:
            snapshot.unlink(missing_ok=True)
            self.cancel_path.unlink(missing_ok=True)
        except OSError as exc:
            messagebox.showerror("Temporary file cleanup failed", str(exc))

    def close(self):
        if self.busy:
            if self.active_action == "Connect":
                self.closing = True
                self.disconnect()
            elif self.active_action == "Status":
                self.closing = True
            else:
                self.closing = True
            return
        if self.offer_save():
            self.closing = True
            self.run("Disconnect")


def main():
    if os.name != "nt":
        raise RuntimeError("Iodine Tunnel only supports Windows.")
    if not ctypes.windll.shell32.IsUserAnAdmin():
        arguments = subprocess.list2cmdline(([str(Path(__file__).resolve())] if not getattr(sys, "frozen", False) else []) + sys.argv[1:])
        result = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, arguments, None, 1)
        if result <= 32:
            raise RuntimeError(f"Administrator approval failed or was cancelled (Windows error {result}).")
        return
    local_appdata = os.environ.get("LOCALAPPDATA")
    if not local_appdata:
        raise RuntimeError("LOCALAPPDATA is not set.")
    directory = Path(local_appdata) / "IodineTunnel"
    directory.mkdir(parents=True, exist_ok=True)
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    mutex = kernel32.CreateMutexW(None, False, "Local\\IodineTunnelGUI")
    if not mutex:
        raise ctypes.WinError()
    if kernel32.GetLastError() == 183:
        kernel32.CloseHandle(mutex)
        raise RuntimeError("Iodine Tunnel is already running in this session.")
    try:
        root = tk.Tk()
        Application(root, directory)
        root.mainloop()
    finally:
        kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError) as exc:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Iodine Tunnel", str(exc))
        root.destroy()
