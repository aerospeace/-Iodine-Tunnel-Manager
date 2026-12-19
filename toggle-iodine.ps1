param(
    [switch]$ElevatedChild,
    [string]$ConfigPath = (Join-Path $PSScriptRoot '.env'),
    [string]$RuntimeDirectory = $PSScriptRoot,
    [string]$CancelPath = '',
    [ValidateSet('Toggle', 'Connect', 'Disconnect', 'Status')]
    [string]$Action = 'Toggle'
)

if (-not $CancelPath) { $CancelPath = Join-Path $RuntimeDirectory '.iodine-cancel' }

$ErrorActionPreference = 'Stop'
$directory = $RuntimeDirectory
$statePath = Join-Path $directory '.iodine-state.json'
$temporaryStatePath = Join-Path $directory '.iodine-state.tmp'
$backupStatePath = Join-Path $directory '.iodine-state.bak'
$lockPath = Join-Path $directory '.iodine.lock'
$stdoutPath = Join-Path $directory '.iodine-stdout.log'
$stderrPath = Join-Path $directory '.iodine-stderr.log'

function Save-State($State) {
    $json = $State | ConvertTo-Json -Depth 6
    [IO.File]::WriteAllText($temporaryStatePath, $json, [Text.Encoding]::UTF8)
    if ([IO.File]::Exists($statePath)) {
        [IO.File]::Delete($backupStatePath)
        [IO.File]::Replace($temporaryStatePath, $statePath, $backupStatePath)
        [IO.File]::Delete($backupStatePath)
    } else {
        [IO.File]::Move($temporaryStatePath, $statePath)
    }
}

function Read-Config {
    $path = $ConfigPath
    if (-not (Test-Path -LiteralPath $path)) { throw 'Missing .env file.' }
    $values = @{}
    $number = 0
    foreach ($line in Get-Content -LiteralPath $path) {
        $number++
        if ($line -match '^\s*(#|$)') { continue }
        if ($line -notmatch '^([A-Z_]+)=(.*)$') { throw "Invalid .env syntax on line $number." }
        $key = $Matches[1]
        if ($values.ContainsKey($key)) { throw "Duplicate .env key: $key." }
        $values[$key] = $Matches[2]
    }
    foreach ($key in @('TUNNEL_DOMAIN', 'TUNNEL_SERVER', 'TUNNEL_PORT', 'TUNNEL_GATEWAY', 'DNS_SERVER', 'IODINE_EXE', 'TUNNEL_PASSWORD')) {
        if (-not $values.ContainsKey($key)) { throw "Missing .env key: $key." }
    }
    if ($values.TUNNEL_DOMAIN -notmatch '^(?=.{3,128}$)[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+$') {
        throw 'Invalid TUNNEL_DOMAIN.'
    }
    foreach ($key in @('TUNNEL_SERVER', 'TUNNEL_GATEWAY', 'DNS_SERVER')) {
        $address = $null
        if (-not [Net.IPAddress]::TryParse($values[$key], [ref]$address) -or
            $address.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) {
            throw "$key must be an IPv4 address."
        }
    }
    if ($values.TUNNEL_PORT -ne '53') { throw 'This iodine client uses DNS port 53; TUNNEL_PORT must be 53.' }
    if ($values.DNS_SERVER -eq $values.TUNNEL_SERVER) { throw 'DNS_SERVER must differ from TUNNEL_SERVER.' }
    $values.IODINE_EXE = [Environment]::ExpandEnvironmentVariables($values.IODINE_EXE)
    return $values
}

function Get-MatchingAdapter($Index, $Guid) {
    $adapter = Get-NetAdapter -InterfaceIndex $Index -IncludeHidden -ErrorAction SilentlyContinue
    if ($adapter -and $adapter.InterfaceGuid.ToString() -eq $Guid) { return $adapter }
    return $null
}

function Assert-NotCancelled {
    if ($Action -eq 'Connect' -and (Test-Path -LiteralPath $CancelPath)) {
        throw 'Connection cancelled; cleaning up the tunnel setup.'
    }
}

function Add-TrackedRoute($State, $Prefix, $Index, $NextHop, $Guid) {
    $existing = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix $Prefix -PolicyStore ActiveStore -ErrorAction SilentlyContinue)
    if ($existing.Count -gt 0) { throw "A route for $Prefix already exists; it will not be overwritten." }
    $route = @{ Prefix = $Prefix; Index = $Index; NextHop = $NextHop; Guid = $Guid }
    $State.Routes = @($State.Routes) + @($route)
    Save-State $State
    try {
        $null = New-NetRoute -DestinationPrefix $Prefix -InterfaceIndex $Index -NextHop $NextHop -RouteMetric 1 -PolicyStore ActiveStore
    } catch {
        $State.Routes = @($State.Routes | Where-Object { $_.Prefix -ne $Prefix })
        Save-State $State
        throw
    }
}

function Remove-Session($State) {
    $errors = [Collections.Generic.List[string]]::new()
    $routes = @($State.Routes)
    [array]::Reverse($routes)
    foreach ($route in $routes) {
        if (-not (Get-MatchingAdapter $route.Index $route.Guid)) { continue }
        try {
            $matching = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix $route.Prefix -InterfaceIndex $route.Index -PolicyStore ActiveStore -ErrorAction SilentlyContinue |
                Where-Object { $_.NextHop -eq $route.NextHop -and $_.RouteMetric -eq 1 })
            foreach ($item in $matching) { Remove-NetRoute -InputObject $item -Confirm:$false }
        } catch { $errors.Add("Could not remove route $($route.Prefix): $($_.Exception.Message)") }
    }
    if ($State.AdapterIndex -and (Get-MatchingAdapter $State.AdapterIndex $State.AdapterGuid)) {
        if ($State.DnsAttempted) {
            try {
                $current = @((Get-DnsClientServerAddress -InterfaceIndex $State.AdapterIndex -AddressFamily IPv4).ServerAddresses | Where-Object { $_ })
                if ($current.Count -eq 0 -or ($current.Count -eq 1 -and $current[0] -eq $State.DnsServer)) {
                    Set-DnsClientServerAddress -InterfaceIndex $State.AdapterIndex -ResetServerAddresses
                } else {
                    Write-Warning 'Tunnel DNS was changed externally; leaving it untouched.'
                }
            } catch { $errors.Add("Could not restore tunnel DNS: $($_.Exception.Message)") }
        }
    }
    if ($State.Pid) {
        $process = Get-Process -Id $State.Pid -ErrorAction SilentlyContinue
        if ($process) {
            try {
                if ($process.StartTime.ToUniversalTime().Ticks -eq [long]$State.StartTicks -and
                    $process.Path -ieq $State.Executable) {
                    Stop-Process -Id $State.Pid
                } else {
                    Write-Warning "Process $($State.Pid) is not the recorded iodine process; leaving it untouched."
                }
            } catch { $errors.Add("Could not stop the recorded iodine process: $($_.Exception.Message)") }
        }
    }
    if ($errors.Count -gt 0) {
        throw (($errors -join ' ') + ' State was retained; run the toggle again to retry cleanup.')
    }
    Remove-Item -LiteralPath $statePath -Force
}

function Invoke-Toggle {
    $lock = $null
    try {
        try {
            $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
        } catch { throw 'Another toggle operation is running, or the lock file is inaccessible.' }

        if ($Action -eq 'Status') {
            $result = @{ State = 'Disconnected' }
            if (Test-Path -LiteralPath $statePath) {
                $state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
                if ($state.Version -ne 1) { throw 'Unrecognized state file; no changes were made.' }
                $result.State = 'Cleanup required'
                $result.Peer = $state.Gateway
                $process = $null
                $adapter = $null
                if ($state.Pid) { $process = Get-Process -Id $state.Pid -ErrorAction SilentlyContinue }
                if ($state.AdapterIndex) { $adapter = Get-MatchingAdapter $state.AdapterIndex $state.AdapterGuid }
                if ($state.Connected -and $process -and $process.StartTime.ToUniversalTime().Ticks -eq [long]$state.StartTicks -and
                    $process.Path -ieq $state.Executable -and $adapter) {
                    $result.State = 'Connected'
                    $addresses = @(Get-NetIPAddress -InterfaceIndex $state.AdapterIndex -AddressFamily IPv4 -ErrorAction Stop)
                    $statistics = Get-NetAdapterStatistics -Name $adapter.Name -IncludeHidden -ErrorAction Stop
                    $result.Local = ($addresses.IPAddress -join ', ')
                    $result.Received = $statistics.ReceivedBytes
                    $result.Sent = $statistics.SentBytes
                }
            }
            $result | ConvertTo-Json -Compress
            return
        }

        if (Test-Path -LiteralPath $statePath) {
            if ($Action -eq 'Connect') { throw 'A tunnel session already exists; disconnect or clean it up first.' }
            $state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
            if ($state.Version -ne 1) { throw 'Unrecognized state file; no changes were made.' }
            Remove-Session $state
            Write-Host 'Tunnel disconnected; recorded routes and DNS changes removed.'
            return
        }
        if ($Action -eq 'Disconnect') {
            Write-Host 'No recorded tunnel session to disconnect.'
            return
        }

        $config = Read-Config
        $processes = @(Get-CimInstance Win32_Process -Filter "Name = 'iodine.exe'")
        $serverPattern = '(?i)(?:^|[\s"])' + [regex]::Escape($config.TUNNEL_SERVER) + '(?:[\s"]|$)'
        $domainPattern = '(?i)(?:^|[\s"])' + [regex]::Escape($config.TUNNEL_DOMAIN) + '(?:[\s"]|$)'
        $matching = @($processes | Where-Object { $_.CommandLine -match $serverPattern -and $_.CommandLine -match $domainPattern })
        if ($matching.Count -gt 1) { throw 'Multiple matching iodine processes exist; stop them manually.' }
        if ($matching.Count -eq 1 -and $Action -eq 'Toggle') {
            Stop-Process -Id $matching[0].ProcessId
            Write-Host 'Stopped the matching unmanaged iodine process. Its externally configured routes and DNS were not changed.'
            return
        }
        if ($processes.Count -gt 0) { throw 'Another iodine process is running; stop it before connecting.' }
        if (Get-NetAdapter -Name 'DNS Tunnel' -IncludeHidden -ErrorAction SilentlyContinue) {
            throw "An existing 'DNS Tunnel' adapter was found; it will not be modified."
        }
        if (-not $config.TUNNEL_PASSWORD) { throw 'Set TUNNEL_PASSWORD in .env before connecting.' }
        if ([Text.Encoding]::UTF8.GetByteCount($config.TUNNEL_PASSWORD) -gt 32) {
            throw 'TUNNEL_PASSWORD exceeds the iodine limit of 32 bytes.'
        }
        if (-not (Test-Path -LiteralPath $config.IODINE_EXE -PathType Leaf)) { throw 'IODINE_EXE does not exist.' }
        $executable = (Resolve-Path -LiteralPath $config.IODINE_EXE).Path
        $direct = @(Find-NetRoute -RemoteIPAddress $config.TUNNEL_SERVER | Where-Object { $_.PSObject.Properties.Name -contains 'DestinationPrefix' }) | Select-Object -First 1
        if (-not $direct) { throw 'No existing route to the tunnel server was found.' }
        $physical = Get-NetAdapter -InterfaceIndex $direct.InterfaceIndex

        $state = @{
            Version = 1; Pid = 0; StartTicks = 0; Executable = $executable
            AdapterIndex = 0; AdapterGuid = ''; DnsAttempted = $false
            DnsServer = $config.DNS_SERVER; Gateway = $config.TUNNEL_GATEWAY; Connected = $false; Routes = @()
        }
        Save-State $state
        try {
            Assert-NotCancelled
            Add-TrackedRoute $state "$($config.TUNNEL_SERVER)/32" $direct.InterfaceIndex $direct.NextHop $physical.InterfaceGuid.ToString()
            $previous = [Environment]::GetEnvironmentVariable('IODINE_PASS', 'Process')
            try {
                [Environment]::SetEnvironmentVariable('IODINE_PASS', $config.TUNNEL_PASSWORD, 'Process')
                $process = Start-Process -FilePath $executable -ArgumentList @('-4', '-f', '-r', $config.TUNNEL_SERVER, $config.TUNNEL_DOMAIN) -WindowStyle Hidden -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath -PassThru
            } finally {
                [Environment]::SetEnvironmentVariable('IODINE_PASS', $previous, 'Process')
            }
            $state.Pid = $process.Id
            $state.StartTicks = $process.StartTime.ToUniversalTime().Ticks
            $state.Executable = $process.Path
            Save-State $state
            Write-Host 'Connecting; iodine may take up to two minutes to probe the tunnel...'
            $ready = $false
            for ($i = 0; $i -lt 120; $i++) {
                Assert-NotCancelled
                Start-Sleep -Seconds 1
                $process.Refresh()
                if ($process.HasExited) { throw "Iodine exited; check $stderrPath (exit code $($process.ExitCode))." }
                if ((Test-Path -LiteralPath $stderrPath) -and
                    (Select-String -LiteralPath $stderrPath -SimpleMatch 'Connection setup complete, transmitting data.' -Quiet)) {
                    $ready = $true
                    break
                }
            }
            if (-not $ready) { throw "Iodine did not finish connecting within two minutes; check $stderrPath." }
            Assert-NotCancelled
            $adapter = Get-NetAdapter -Name 'DNS Tunnel' -IncludeHidden
            $state.AdapterIndex = $adapter.ifIndex
            $state.AdapterGuid = $adapter.InterfaceGuid.ToString()
            Save-State $state
            if (-not (Test-Connection -ComputerName $config.TUNNEL_GATEWAY -Count 1 -Quiet)) {
                throw 'The configured tunnel gateway did not respond.'
            }
            Assert-NotCancelled
            $existingDns = @((Get-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4).ServerAddresses | Where-Object { $_ })
            if ($existingDns.Count -gt 0) { throw 'The tunnel adapter already has IPv4 DNS settings; they will not be overwritten.' }
            Set-NetIPInterface -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 -InterfaceMetric 1
            Add-TrackedRoute $state '0.0.0.0/1' $adapter.ifIndex $config.TUNNEL_GATEWAY $state.AdapterGuid
            Add-TrackedRoute $state '128.0.0.0/1' $adapter.ifIndex $config.TUNNEL_GATEWAY $state.AdapterGuid
            $state.DnsAttempted = $true
            Save-State $state
            Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ServerAddresses $config.DNS_SERVER
            Assert-NotCancelled
            $state.Connected = $true
            Save-State $state
            Write-Host 'Tunnel connected. IPv6 and more-specific routes can bypass it; iodine is not encrypted.'
        } catch {
            $failure = $_
            try { Remove-Session $state } catch { Write-Error -ErrorAction Continue "Cleanup failed: $($_.Exception.Message)" }
            throw $failure
        }
    } finally {
        if ($lock) { $lock.Dispose() }
    }
}

$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    if ($Action -ne 'Toggle' -or $ConfigPath -ne (Join-Path $PSScriptRoot '.env') -or $RuntimeDirectory -ne $PSScriptRoot) {
        throw 'This operation requires an elevated process.'
    }
    Write-Host 'Requesting administrator approval to change the tunnel and network settings...'
    $arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $PSCommandPath + '" -ElevatedChild'
    $child = Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Verb RunAs -ArgumentList $arguments -Wait -PassThru
    if ($child.ExitCode -ne 0) { throw 'The elevated tunnel operation failed or was cancelled.' }
    exit 0
}

try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
    Invoke-Toggle
} catch {
    Write-Error -ErrorAction Continue $_
    if ($ElevatedChild) { $null = Read-Host 'Press Enter to close this window' }
    exit 1
}
if ($ElevatedChild) { $null = Read-Host 'Press Enter to close this window' }
