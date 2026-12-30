# Idempotent, step-selectable provisioning script for a Windows HLK test machine (SUT).
# Reads JSON config from stdin and emits __HLK_JSON__:<json>.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

$inputJson = [Console]::In.ReadToEnd().Trim()
$cfg = $inputJson | ConvertFrom-Json

$dryRun = [bool]$cfg.dry_run
$steps = @($cfg.steps)
$ctrlIp = [string]$cfg.controller_ip
$ctrlName = [string]$cfg.controller_name
$ctrlUser = [string]$cfg.controller_user
$ctrlPass = [string]$cfg.controller_password

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

$actions = @()

function Add-Action([string]$Step, [string]$Status, [string]$Summary, [hashtable]$Details = @{}) {
    $script:actions += @{
        step    = $Step
        status  = $Status
        summary = $Summary
        details = $Details
    }
}

if (-not $isAdmin) {
    Add-Action -Step 'preflight' -Status 'failed' -Summary 'SSH user is not a local Administrator; cannot provision HLK Client.'
    $out = @{ dry_run = $dryRun; hostname = $env:COMPUTERNAME; ok = $false; actions = @($actions) }
    [Console]::Out.WriteLine('__HLK_JSON__:' + ($out | ConvertTo-Json -Depth 8 -Compress))
    exit 0
}

foreach ($step in $steps) {
    switch ($step) {
        'sync_hosts' {
            if (-not $ctrlIp -or -not $ctrlName) {
                Add-Action -Step $step -Status 'skipped' -Summary 'Missing controller_ip or controller_name.'
                continue
            }
            $hostsPath = 'C:\Windows\System32\drivers\etc\hosts'
            $lines = @(Get-Content -Path $hostsPath -ErrorAction SilentlyContinue)
            $entry = "$ctrlIp`t$ctrlName`t# managed by hlk-tools"
            $exists = $lines | Where-Object { $_ -match "^\s*$([regex]::Escape($ctrlIp))\s+$([regex]::Escape($ctrlName))(\s|$)" }
            if ($exists) {
                Add-Action -Step $step -Status 'skipped' -Summary "hosts already maps $ctrlName -> $ctrlIp."
            } elseif ($dryRun) {
                Add-Action -Step $step -Status 'would_apply' -Summary "Would add '$ctrlIp $ctrlName' to $hostsPath."
            } else {
                $filtered = @($lines | Where-Object { $_ -notmatch "\s$([regex]::Escape($ctrlName))\s+# managed by hlk-tools$" })
                $filtered += $entry
                Set-Content -Path $hostsPath -Value $filtered -Encoding ASCII
                Add-Action -Step $step -Status 'applied' -Summary "Updated $hostsPath with $ctrlName -> $ctrlIp."
            }
        }

        'configure_network' {
            $pub = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object { $_.NetworkCategory -eq 'Public' })
            if ($pub.Count -eq 0) {
                Add-Action -Step $step -Status 'skipped' -Summary 'No Public network profiles found; network profile already Private/Domain.'
            } elseif ($dryRun) {
                $names = ($pub | Select-Object -ExpandProperty InterfaceAlias) -join ', '
                Add-Action -Step $step -Status 'would_apply' -Summary "Would switch network profile(s) [$names] to Private and enable File & Printer Sharing firewall rules."
            } else {
                foreach ($p in $pub) {
                    Set-NetConnectionProfile -InterfaceIndex $p.InterfaceIndex -NetworkCategory Private
                }
                Enable-NetFirewallRule -DisplayGroup 'File and Printer Sharing' -ErrorAction SilentlyContinue
                Add-Action -Step $step -Status 'applied' -Summary 'Switched Public network profile(s) to Private and enabled File & Printer Sharing.'
            }
        }

        'configure_power' {
            if ($dryRun) {
                Add-Action -Step $step -Status 'would_apply' -Summary 'Would disable monitor/disk/standby/hibernate timeouts on AC power (powercfg /change ... 0).'
            } else {
                powercfg /change monitor-timeout-ac 0 | Out-Null
                powercfg /change disk-timeout-ac 0 | Out-Null
                powercfg /change standby-timeout-ac 0 | Out-Null
                powercfg /change hibernate-timeout-ac 0 | Out-Null
                Add-Action -Step $step -Status 'applied' -Summary 'Disabled monitor/disk/standby/hibernate timeouts on AC power.'
            }
        }

        'enable_testsigning' {
            $bcd = bcdedit /enum '{current}' 2>&1 | Out-String
            if ($bcd -match 'testsigning\s+Yes') {
                Add-Action -Step $step -Status 'skipped' -Summary 'testsigning is already enabled.'
            } else {
                $sb = $false
                try { $sb = [bool](Confirm-SecureBootUEFI -ErrorAction Stop) } catch {}
                if ($sb) {
                    Add-Action -Step $step -Status 'failed' -Summary 'Secure Boot is enabled in UEFI; disable Secure Boot in BIOS before enabling testsigning.'
                } elseif ($dryRun) {
                    Add-Action -Step $step -Status 'would_apply' -Summary 'Would run "bcdedit /set testsigning on" (reboot required to take effect).'
                } else {
                    bcdedit /set testsigning on | Out-Null
                    Add-Action -Step $step -Status 'applied' -Summary 'Enabled testsigning (reboot required to take effect).'
                }
            }
        }

        'install_client' {
            $svc = Get-Service -Name 'HLKsvc' -ErrorAction SilentlyContinue
            if ($svc -and $svc.Status -eq 'Running') {
                Add-Action -Step $step -Status 'skipped' -Summary 'HLK Client (HLKsvc) is already installed and Running.'
                continue
            }
            $shareTarget = if ($ctrlName) { "\\$ctrlName\HLKInstall" } elseif ($ctrlIp) { "\\$ctrlIp\HLKInstall" } else { '' }
            if (-not $shareTarget) {
                Add-Action -Step $step -Status 'failed' -Summary 'Controller name/IP is required to locate HLKInstall share.'
                continue
            }
            if ($dryRun) {
                Add-Action -Step $step -Status 'would_apply' -Summary "Would copy $shareTarget\Client to C:\Temp\HLKClient and run Setup.exe /qn ICFAGREE=Yes."
                continue
            }

            $mounted = $false
            try {
                if ($ctrlUser -and $ctrlPass) {
                    net use $shareTarget /delete /y 2>&1 | Out-Null
                    $nu = net use $shareTarget $ctrlPass "/user:$ctrlUser" 2>&1 | Out-String
                    if ($LASTEXITCODE -ne 0) {
                        throw "Failed to authenticate to ${shareTarget}: $nu"
                    }
                    $mounted = $true
                }
                $srcClient = Join-Path $shareTarget 'Client'
                $localDir = 'C:\Temp\HLKClient'
                if (-not (Test-Path $localDir)) { New-Item -ItemType Directory -Path $localDir -Force | Out-Null }
                robocopy $srcClient $localDir /MIR /R:2 /W:2 /NFL /NDL /NJH /NJS | Out-Null
                if ($LASTEXITCODE -ge 8) {
                    throw "robocopy from $srcClient failed with exit code $LASTEXITCODE"
                }

                $setupExe = Join-Path $localDir 'Setup.exe'
                $setupCmd = Join-Path $localDir 'Setup.cmd'
                if (Test-Path $setupExe) {
                    $proc = Start-Process -FilePath $setupExe -ArgumentList '/qn', 'ICFAGREE=Yes' -Wait -PassThru
                    if ($proc.ExitCode -ne 0 -and $proc.ExitCode -ne 3010) {
                        throw "HLK Client Setup.exe exited with code $($proc.ExitCode)"
                    }
                    Add-Action -Step $step -Status 'applied' -Summary "Installed HLK Client silently (exit code $($proc.ExitCode))." -Details @{ reboot_required = ($proc.ExitCode -eq 3010) }
                } elseif (Test-Path $setupCmd) {
                    $proc = Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', "`"$setupCmd`" /qn ICFAGREE=Yes" -Wait -PassThru
                    Add-Action -Step $step -Status 'applied' -Summary "Executed Setup.cmd (exit code $($proc.ExitCode))."
                } else {
                    throw "Neither Setup.exe nor Setup.cmd found in $localDir"
                }
            } finally {
                if ($mounted) { net use $shareTarget /delete /y 2>&1 | Out-Null }
            }
        }

        'configure_autologon' {
            $alUser = [string]$cfg.autologon_user
            $alPass = [string]$cfg.autologon_password
            if (-not $alUser -or -not $alPass) {
                Add-Action -Step $step -Status 'failed' -Summary 'autologon_user and autologon_password must be explicitly provided to configure AutoLogon.'
            } elseif ($dryRun) {
                Add-Action -Step $step -Status 'would_apply' -Summary "Would configure Windows AutoAdminLogon in HKLM Winlogon for user '$alUser'."
            } else {
                $wlPath = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
                Set-ItemProperty -Path $wlPath -Name 'AutoAdminLogon' -Value '1'
                Set-ItemProperty -Path $wlPath -Name 'DefaultUserName' -Value $alUser
                Set-ItemProperty -Path $wlPath -Name 'DefaultPassword' -Value $alPass
                Add-Action -Step $step -Status 'applied' -Summary "Configured AutoAdminLogon for user '$alUser'."
            }
        }

        default {
            Add-Action -Step $step -Status 'skipped' -Summary "Unknown provisioning step '$step'."
        }
    }
}

$out = @{
    dry_run  = $dryRun
    hostname = $env:COMPUTERNAME
    ok       = ($null -eq ($actions | Where-Object { $_.status -eq 'failed' }))
    actions  = @($actions)
}
[Console]::Out.WriteLine('__HLK_JSON__:' + ($out | ConvertTo-Json -Depth 8 -Compress))
[Console]::Out.Flush()
