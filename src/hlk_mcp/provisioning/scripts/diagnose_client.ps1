# Read-only health check script for a Windows HLK test machine (SUT).
# Reads a single JSON config line from stdin and outputs __HLK_JSON__:<json>.

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

$inputJson = [Console]::In.ReadToEnd().Trim()
$cfg = if ($inputJson) { $inputJson | ConvertFrom-Json } else { [pscustomobject]@{} }

$ctrlIp = [string]$cfg.controller_ip
$ctrlName = [string]$cfg.controller_name

$cs = Get-CimInstance Win32_ComputerSystem
$os = Get-CimInstance Win32_OperatingSystem
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

$ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
    Select-Object -ExpandProperty IPAddress)

$netProfiles = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | ForEach-Object {
    @{ interface = $_.InterfaceAlias; category = [string]$_.NetworkCategory; name = $_.Name }
})

$pingCtrl = if ($ctrlIp) { [bool](Test-Connection -ComputerName $ctrlIp -Count 1 -Quiet -ErrorAction SilentlyContinue) } else { $null }
$resolvedIps = @()
if ($ctrlName) {
    try {
        $resolvedIps = @(Resolve-DnsName -Name $ctrlName -Type A -ErrorAction Stop | Select-Object -ExpandProperty IPAddress)
    } catch {
        try {
            $resolvedIps = @([System.Net.Dns]::GetHostAddresses($ctrlName) |
                Where-Object { $_.AddressFamily -eq 'InterNetwork' } |
                ForEach-Object { $_.IPAddressToString })
        } catch {}
    }
}

$smb445 = $null
if ($ctrlIp) {
    try {
        $tcp = New-Object System.Net.Sockets.TcpClient
        $ar = $tcp.BeginConnect($ctrlIp, 445, $null, $null)
        $smb445 = $ar.AsyncWaitHandle.WaitOne(3000, $false) -and $tcp.Connected
        $tcp.Close()
    } catch {
        $smb445 = $false
    }
}

$shareReadable = $null
$sharePath = if ($ctrlName) { "\\$ctrlName\HLKInstall\Client" } elseif ($ctrlIp) { "\\$ctrlIp\HLKInstall\Client" } else { '' }
if ($sharePath) {
    $shareReadable = [bool](Test-Path $sharePath -ErrorAction SilentlyContinue)
}

$hlkSvc = Get-Service -Name 'HLKsvc' -ErrorAction SilentlyContinue
$hlkSvcInfo = if ($hlkSvc) {
    @{ exists = $true; status = [string]$hlkSvc.Status; start_type = [string]$hlkSvc.StartType }
} else {
    @{ exists = $false; status = 'NotInstalled'; start_type = '' }
}

$hlkUsers = @()
foreach ($uname in @('DTMLLUAdminUser', 'WDKLclStdUsr')) {
    $u = Get-LocalUser -Name $uname -ErrorAction SilentlyContinue
    if ($u) {
        $hlkUsers += @{ name = $uname; exists = $true; enabled = [bool]$u.Enabled }
    } else {
        $hlkUsers += @{ name = $uname; exists = $false; enabled = $false }
    }
}

$secureBoot = $null
try { $secureBoot = [bool](Confirm-SecureBootUEFI -ErrorAction Stop) } catch { $secureBoot = $null }

$testsigning = $false
$debugEnabled = $false
try {
    $bcd = bcdedit /enum '{current}' 2>&1 | Out-String
    if ($bcd -match 'testsigning\s+Yes') { $testsigning = $true }
    if ($bcd -match 'debug\s+Yes') { $debugEnabled = $true }
} catch {}

$autoLogon = $false
$autoLogonUser = ''
try {
    $wl = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon' -ErrorAction SilentlyContinue
    if ($wl -and ([string]$wl.AutoAdminLogon -eq '1')) {
        $autoLogon = $true
        $autoLogonUser = [string]$wl.DefaultUserName
    }
} catch {}

$result = @{
    hostname          = $env:COMPUTERNAME
    os_caption        = $os.Caption
    os_version        = $os.Version
    domain            = $cs.Domain
    part_of_domain    = [bool]$cs.PartOfDomain
    is_admin          = [bool]$isAdmin
    ipv4_addresses    = @($ips)
    network_profiles  = @($netProfiles)
    utc_time          = [DateTime]::UtcNow.ToString('o')
    ping_controller   = $pingCtrl
    resolved_ctrl_ips = @($resolvedIps)
    smb_445_open      = $smb445
    share_path        = $sharePath
    share_readable    = $shareReadable
    hlk_service       = $hlkSvcInfo
    hlk_accounts      = @($hlkUsers)
    secure_boot       = $secureBoot
    testsigning       = $testsigning
    kernel_debug      = $debugEnabled
    autologon_enabled = $autoLogon
    autologon_user    = $autoLogonUser
}

$json = $result | ConvertTo-Json -Depth 8 -Compress
[Console]::Out.WriteLine('__HLK_JSON__:' + $json)
[Console]::Out.Flush()
