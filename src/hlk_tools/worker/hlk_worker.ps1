# Persistent 64-bit Windows PowerShell 5.1 worker for HLK ObjectModel JSON-RPC.
# Communicates over an authenticated 127.0.0.1 loopback TCP socket.
param(
    [string]$ControllerName = '',
    [string]$StudioDir = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

$script:OutWriter = [Console]::Out

function Write-Frame {
    param(
        [string]$Prefix,
        [hashtable]$Payload
    )
    $json = $Payload | ConvertTo-Json -Depth 12 -Compress
    $script:OutWriter.WriteLine($Prefix + $json)
    $script:OutWriter.Flush()
}

function Write-Ok {
    param(
        [string]$ReqId,
        $Data
    )
    Write-Frame -Prefix '__HLK_JSON__:' -Payload @{
        id   = $ReqId
        ok   = $true
        data = $Data
    }
}

function Write-Err {
    param(
        [string]$ReqId,
        [string]$Code,
        [string]$Message,
        [string]$Hint = $null,
        [hashtable]$Details = $null
    )
    $errObj = @{
        code    = $Code
        message = $Message
    }
    if ($Hint) { $errObj['hint'] = $Hint }
    if ($Details) { $errObj['details'] = $Details }
    Write-Frame -Prefix '__HLK_JSON__:' -Payload @{
        id    = $ReqId
        ok    = $false
        error = $errObj
    }
}

function Resolve-StudioDir {
    $candidates = @()
    if ($StudioDir) { $candidates += $StudioDir }
    if ($env:HLK_STUDIO_DIR) { $candidates += $env:HLK_STUDIO_DIR }
    if ($env:WTTSTDIO) { $candidates += $env:WTTSTDIO }
    $candidates += 'C:\Program Files (x86)\Windows Kits\10\Hardware Lab Kit\Studio'
    $candidates += 'C:\Program Files\Windows Kits\10\Hardware Lab Kit\Studio'

    foreach ($dir in $candidates) {
        if ($dir -and (Test-Path (Join-Path $dir 'Microsoft.Windows.Kits.Hardware.ObjectModel.dll'))) {
            return $dir.TrimEnd('\')
        }
    }
    return $null
}

# ---- Bootstrap HLK ObjectModel ----
if (-not [Environment]::Is64BitProcess) {
    Write-Frame -Prefix '__HLK_READY__:' -Payload @{
        ok    = $false
        error = @{
            code    = 'ARCH_MISMATCH'
            message = 'HLK ObjectModel requires 64-bit Windows PowerShell 5.1.'
            hint    = 'Ensure C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe is used.'
        }
    }
    exit 1
}

$script:StudioDir = Resolve-StudioDir
if (-not $script:StudioDir) {
    Write-Frame -Prefix '__HLK_READY__:' -Payload @{
        ok    = $false
        error = @{
            code    = 'HLK_STUDIO_NOT_FOUND'
            message = 'Could not locate Microsoft.Windows.Kits.Hardware.ObjectModel.dll.'
            hint    = 'Set HLK_STUDIO_DIR or verify Windows HLK Controller/Studio is installed.'
        }
    }
    exit 1
}

try {
    $omPath = Join-Path $script:StudioDir 'Microsoft.Windows.Kits.Hardware.ObjectModel.dll'
    $dbPath = Join-Path $script:StudioDir 'Microsoft.Windows.Kits.Hardware.ObjectModel.DBConnection.dll'
    [System.Reflection.Assembly]::LoadFrom($omPath) | Out-Null
    [System.Reflection.Assembly]::LoadFrom($dbPath) | Out-Null
    foreach ($optDll in @(
        'Microsoft.Windows.Kits.Hardware.ObjectModel.Submission.dll',
        'Microsoft.Windows.Kits.Hardware.ObjectModel.Submission.Package.dll'
    )) {
        $optPath = Join-Path $script:StudioDir $optDll
        if (Test-Path $optPath) {
            try { [System.Reflection.Assembly]::LoadFrom($optPath) | Out-Null } catch {}
        }
    }

    $script:HlkVersion = (Get-Item $omPath).VersionInfo.FileVersion
    $script:ControllerName = if ($ControllerName) { $ControllerName } elseif ($env:HLK_CONTROLLER_NAME) { $env:HLK_CONTROLLER_NAME } else { $env:COMPUTERNAME }
    $script:PM = New-Object Microsoft.Windows.Kits.Hardware.ObjectModel.DBConnection.DatabaseProjectManager($script:ControllerName)
} catch {
    Write-Frame -Prefix '__HLK_READY__:' -Payload @{
        ok    = $false
        error = @{
            code    = 'OBJECTMODEL_INIT_FAILED'
            message = $_.Exception.Message
            hint    = 'Verify HLKsvc, MSSQLSERVER, and WTTServer services are running on the HLK Controller.'
        }
    }
    exit 1
}

# ---- Helper Functions ----

function Format-DateIso($dt) {
    if ($null -eq $dt) { return $null }
    try {
        if ($dt -eq [DateTime]::MinValue) { return $null }
        return $dt.ToUniversalTime().ToString('o')
    } catch {
        return [string]$dt
    }
}

function Get-RiskFlags([string]$TestName, [double]$Minutes) {
    $flags = @()
    $lower = $TestName.ToLowerInvariant()
    if ($lower -match 'chaos|reboot|sleep|hibernate|power') { $flags += 'may_reboot_or_sleep' }
    if ($lower -match 'fuzz|stress') { $flags += 'stress_or_fuzz' }
    if ($Minutes -ge 60) { $flags += 'long_running_60m_plus' }
    return @($flags)
}

function Find-PoolByName($Pool, [string]$TargetName) {
    if ($Pool.Name -ieq $TargetName -or $Pool.Path -ieq $TargetName) { return $Pool }
    foreach ($child in $Pool.GetChildPools()) {
        $found = Find-PoolByName $child $TargetName
        if ($null -ne $found) { return $found }
    }
    return $null
}

function Get-AllMachines($Pool) {
    $list = @()
    foreach ($m in $Pool.GetMachines()) { $list += $m }
    foreach ($child in $Pool.GetChildPools()) {
        $list += Get-AllMachines $child
    }
    return @($list)
}

function Find-MachineByName([string]$MachineName) {
    $all = Get-AllMachines ($script:PM.GetRootMachinePool())
    foreach ($m in $all) {
        if ($m.Name -ieq $MachineName) { return $m }
    }
    return $null
}

function Serialize-Machine($m) {
    return @{
        name           = [string]$m.Name
        pool           = if ($m.Pool) { [string]$m.Pool.Name } else { '' }
        status         = [string]$m.Status
        os             = if ($m.OSPlatform) { [string]$m.OSPlatform.Description } else { '' }
        os_edition     = [string]$m.OSEdition
        last_heartbeat = Format-DateIso $m.LastHeartbeat
    }
}

function Serialize-Pool($pool) {
    $machines = @()
    foreach ($m in $pool.GetMachines()) {
        $machines += (Serialize-Machine $m)
    }
    $children = @()
    foreach ($c in $pool.GetChildPools()) {
        $children += (Serialize-Pool $c)
    }
    return @{
        name          = [string]$pool.Name
        path          = [string]$pool.Path
        machine_count = $machines.Count
        machines      = @($machines)
        child_pools   = @($children)
    }
}

function Get-ProjectOrThrow([string]$ProjectName) {
    try {
        $proj = $script:PM.GetProject($ProjectName)
        if ($null -eq $proj) { throw "Project not found" }
        return $proj
    } catch {
        $names = @($script:PM.GetProjectNames())
        $ex = New-Object System.Exception("PROJECT_NOT_FOUND::Project '$ProjectName' not found. Available: $($names -join ', ')")
        throw $ex
    }
}

function Build-TestTargetMap($proj) {
    $map = @{}
    foreach ($pi in $proj.GetProductInstances()) {
        foreach ($tgt in $pi.GetTargets()) {
            $tInfo = @{
                name    = [string]$tgt.Name
                key     = [string]$tgt.Key
                machine = if ($tgt.Machine) { [string]$tgt.Machine.Name } else { '' }
            }
            foreach ($t in $tgt.GetTests()) {
                $k = [string]$t.InstanceId
                if (-not $k) { $k = [string]$t.Id }
                if (-not $map.ContainsKey($k)) {
                    $map[$k] = @($tInfo)
                } else {
                    $map[$k] = @($map[$k]) + $tInfo
                }
            }
        }
    }
    return $map
}

function Serialize-TestSummary {
    param(
        $Test,
        $TargetMap = $null,
        [bool]$IncludeParams = $true
    )
    $t = $Test
    $targets = @()
    $k = [string]$t.InstanceId
    if (-not $k) { $k = [string]$t.Id }
    if (($TargetMap -is [hashtable]) -and $TargetMap.ContainsKey($k)) {
        $targets = @($TargetMap[$k])
    } else {
        try {
            foreach ($tgt in $t.GetTestTargets()) {
                $targets += @{
                    name    = [string]$tgt.Name
                    key     = [string]$tgt.Key
                    machine = if ($tgt.Machine) { [string]$tgt.Machine.Name } else { '' }
                }
            }
        } catch {}
    }

    $mins = 0.0
    $rtStr = ''
    if ($null -ne $t.EstimatedRuntime) {
        $mins = [math]::Round($t.EstimatedRuntime.TotalMinutes, 1)
        $rtStr = $t.EstimatedRuntime.ToString()
    }

    $paramDict = @{}
    if ($IncludeParams) {
        try {
            $rawParams = $t.GetParameters()
            if ($null -ne $rawParams) {
                foreach ($kv in $rawParams.GetEnumerator()) {
                    $pKey = [string]$kv.Key
                    if (-not $pKey) { continue }
                    $valObj = $kv.Value
                    if ($null -eq $valObj) {
                        $paramDict[$pKey] = ''
                    } elseif ($null -ne $valObj.PSObject.Properties['ActualValue']) {
                        # Skip hidden internal WTT/TAEF parameters to keep output concise for AI
                        if ($valObj.PSObject.Properties['Visible'] -and (-not [bool]$valObj.Visible)) {
                            continue
                        }
                        $actual = [string]$valObj.ActualValue
                        $defVal = [string]$valObj.DefaultValue
                        $paramDict[$pKey] = if ($actual) { $actual } else { $defVal }
                    } else {
                        $paramDict[$pKey] = [string]$valObj
                    }
                }
            }
        } catch {}
    }

    return @{
        id                        = [string]$t.Id
        instance_id               = [string]$t.InstanceId
        name                      = [string]$t.Name
        status                    = [string]$t.Status
        execution_state           = [string]$t.ExecutionState
        estimated_runtime         = $rtStr
        estimated_runtime_minutes = $mins
        test_type                 = [string]$t.TestType
        requires_special_config   = [bool]$t.RequiresSpecialConfiguration
        are_filters_applied       = [bool]$t.AreFiltersApplied
        targets                   = @($targets)
        parameters                = $paramDict
        risk_flags                = @(Get-RiskFlags ([string]$t.Name) $mins)
    }
}

function Get-TaskLogEntries($Task) {
    $entries = @()
    try {
        foreach ($lf in $Task.GetLogFiles()) {
            $entries += @{
                log         = $lf
                name        = [string]$lf.Name
                log_type    = [string]$lf.LogType
                task_name   = [string]$Task.Name
                task_status = [string]$Task.Status
            }
        }
    } catch {}
    try {
        foreach ($child in $Task.GetChildTasks()) {
            $entries += (Get-TaskLogEntries $child)
        }
    } catch {}
    return @($entries)
}

function Find-TestResultById($Proj, [string]$ResultId) {
    foreach ($pi in $Proj.GetProductInstances()) {
        foreach ($t in $pi.GetTests()) {
            foreach ($r in $t.GetTestResults()) {
                if ([string]$r.InstanceId -ieq $ResultId) {
                    return $r
                }
            }
        }
    }
    return $null
}

function Serialize-TestResult($r) {
    return @{
        instance_id         = [string]$r.InstanceId
        test_id             = if ($r.Test) { [string]$r.Test.Id } else { '' }
        test_name           = if ($r.Test) { [string]$r.Test.Name } else { '' }
        status              = [string]$r.Status
        machine             = if ($r.Machine) { [string]$r.Machine.Name } else { '' }
        target_name         = if ($r.Target) { [string]$r.Target.Name } else { '' }
        target_key          = if ($r.Target) { [string]$r.Target.Key } else { '' }
        schedule_time       = Format-DateIso $r.ScheduleTime
        start_time          = Format-DateIso $r.StartTime
        completion_time     = Format-DateIso $r.CompletionTime
        has_bugchecked      = [bool]$r.HasBugchecked
        are_filters_applied = [bool]$r.AreFiltersApplied
    }
}

function Get-ProjectTests($proj) {
    $all = New-Object System.Collections.Generic.List[object]
    foreach ($pi in $proj.GetProductInstances()) {
        foreach ($t in $pi.GetTests()) {
            $all.Add($t)
        }
    }
    return $all
}

# ---- Action Dispatcher ----

function Invoke-Action([string]$Action, $P) {
    switch ($Action) {
        'ping' {
            return @{
                controller_name = $script:ControllerName
                hlk_version     = $script:HlkVersion
                studio_dir      = $script:StudioDir
                computer_name   = $env:COMPUTERNAME
                ps_version      = $PSVersionTable.PSVersion.ToString()
                is_64bit        = [Environment]::Is64BitProcess
            }
        }

        'list_pools_and_machines' {
            return @{
                controller_name = $script:ControllerName
                root_pool       = (Serialize-Pool ($script:PM.GetRootMachinePool()))
            }
        }

        'move_machine' {
            $m = Find-MachineByName $P.machine_name
            if ($null -eq $m) {
                throw "MACHINE_NOT_FOUND::Machine '$($P.machine_name)' not found on controller."
            }
            $root = $script:PM.GetRootMachinePool()
            $dst = Find-PoolByName $root $P.target_pool
            if ($null -eq $dst) {
                if ($P.create_pool_if_missing) {
                    $dst = $root.CreateChildPool($P.target_pool)
                } else {
                    throw "POOL_NOT_FOUND::Pool '$($P.target_pool)' not found. Set create_pool_if_missing=true to create it."
                }
            }
            $oldPool = $m.Pool.Name
            $m.Pool.MoveMachineTo($m, $dst)
            return @{
                machine   = [string]$m.Name
                from_pool = [string]$oldPool
                to_pool   = [string]$dst.Name
            }
        }

        'set_machine_status' {
            $m = Find-MachineByName $P.machine_name
            if ($null -eq $m) {
                throw "MACHINE_NOT_FOUND::Machine '$($P.machine_name)' not found on controller."
            }
            $statusEnum = [Microsoft.Windows.Kits.Hardware.ObjectModel.MachineStatus]::Parse(
                [Microsoft.Windows.Kits.Hardware.ObjectModel.MachineStatus],
                [string]$P.status,
                $true
            )
            $timeoutMs = if ($P.timeout_ms) { [int64]$P.timeout_ms } else { [int64]30000 }
            $changed = $m.SetMachineStatus($statusEnum, $timeoutMs)
            return @{
                machine = [string]$m.Name
                status  = [string]$m.Status
                changed = [bool]$changed
            }
        }

        'list_projects' {
            $items = @()
            foreach ($pn in $script:PM.GetProjectNames()) {
                $proj = $script:PM.GetProject($pn)
                $plm = New-Object Microsoft.Windows.Kits.Hardware.ObjectModel.PlaylistManager($proj)
                $items += @{
                    name                   = [string]$proj.Name
                    status                 = [string]$proj.Info.Status
                    playlist_loaded        = [bool]$plm.IsPlaylistLoaded()
                    product_instance_count = $proj.GetProductInstances().Count
                    creation_time          = Format-DateIso $proj.CreationTime
                    modified_time          = Format-DateIso $proj.ModifiedTime
                }
            }
            return @{ projects = @($items) }
        }

        'create_project' {
            $name = [string]$P.project_name
            $isDriver = if ($null -ne $P.is_windows_driver_project) { [bool]$P.is_windows_driver_project } else { $false }
            $proj = $script:PM.CreateProject($name, $isDriver)
            return @{
                project_name = [string]$proj.Name
                created      = $true
            }
        }

        'delete_project' {
            $name = [string]$P.project_name
            $script:PM.DeleteProject($name)
            return @{
                project_name = $name
                deleted      = $true
            }
        }

        'list_available_targets' {
            $root = $script:PM.GetRootMachinePool()
            $machines = if ($P.pool_name) {
                $pool = Find-PoolByName $root $P.pool_name
                if ($null -eq $pool) { throw "POOL_NOT_FOUND::Pool '$($P.pool_name)' not found." }
                @($pool.GetMachines())
            } else {
                Get-AllMachines $root
            }

            $kw = if ($P.keyword) { ([string]$P.keyword).ToLowerInvariant() } else { '' }
            $ttype = if ($P.target_type) { ([string]$P.target_type).ToLowerInvariant() } else { '' }
            $limit = if ($P.limit) { [int]$P.limit } else { 50 }

            $matched = @()
            foreach ($m in $machines) {
                if ($P.machine_name -and ($m.Name -ine $P.machine_name)) { continue }
                foreach ($td in $m.GetTestTargets()) {
                    $tTypeStr = [string]$td.TargetType
                    if ($ttype -and ($tTypeStr.ToLowerInvariant() -ne $ttype)) { continue }
                    $tName = [string]$td.Name
                    $tKey = [string]$td.Key
                    if ($kw -and (-not $tName.ToLowerInvariant().Contains($kw)) -and (-not $tKey.ToLowerInvariant().Contains($kw))) {
                        continue
                    }
                    $matched += @{
                        name        = $tName
                        key         = $tKey
                        target_type = $tTypeStr
                        machine     = [string]$m.Name
                        pool        = [string]$m.Pool.Name
                    }
                }
            }
            $sliced = @($matched | Select-Object -First $limit)
            return @{
                total   = $matched.Count
                targets = @($sliced)
            }
        }

        'list_project_targets' {
            $proj = Get-ProjectOrThrow $P.project_name
            $items = @()
            foreach ($pi in $proj.GetProductInstances()) {
                foreach ($t in $pi.GetTargets()) {
                    $items += @{
                        name             = [string]$t.Name
                        key              = [string]$t.Key
                        target_type      = [string]$t.TargetType
                        machine          = if ($t.Machine) { [string]$t.Machine.Name } else { '' }
                        is_ready         = [bool]$t.IsTargetReady
                        driver_status    = [string]$t.DriverStatus
                        product_instance = [string]$pi.Name
                        pool             = if ($pi.MachinePool) { [string]$pi.MachinePool.Name } else { '' }
                    }
                }
            }
            return @{
                project_name = [string]$proj.Name
                targets      = @($items)
            }
        }

        'add_target_to_project' {
            $proj = Get-ProjectOrThrow $P.project_name
            $m = Find-MachineByName $P.machine_name
            if ($null -eq $m) {
                throw "MACHINE_NOT_FOUND::Machine '$($P.machine_name)' not found."
            }
            $piName = if ($P.product_instance_name) { [string]$P.product_instance_name } else { [string]$m.OSPlatform.Description }
            $pi = $null
            foreach ($existing in $proj.GetProductInstances()) {
                if ($existing.Name -ieq $piName -and $existing.MachinePool.Name -ieq $m.Pool.Name) {
                    $pi = $existing
                    break
                }
            }
            if ($null -eq $pi) {
                $pi = $proj.CreateProductInstance($piName, $m.Pool, $m.OSPlatform)
            }

            $targetData = $null
            foreach ($td in $m.GetTestTargets()) {
                if ([string]$td.Key -ieq [string]$P.target_key) {
                    $targetData = $td
                    break
                }
            }
            if ($null -eq $targetData) {
                throw "TARGET_NOT_FOUND::Target key '$($P.target_key)' not found on machine '$($m.Name)'."
            }
            $created = $pi.CreateTarget($targetData)
            return @{
                project_name     = [string]$proj.Name
                product_instance = [string]$pi.Name
                target           = @{
                    name        = [string]$created.Name
                    key         = [string]$created.Key
                    target_type = [string]$created.TargetType
                    machine     = [string]$m.Name
                }
            }
        }

        'list_playlists' {
            $dirs = @()
            if ($P.dirs -and $P.dirs.Count -gt 0) {
                foreach ($d in $P.dirs) { $dirs += [Environment]::ExpandEnvironmentVariables([string]$d) }
            } else {
                $dirs += 'C:\Playlists'
                $dirs += (Join-Path $env:USERPROFILE 'Downloads')
                $dirs += (Join-Path $env:USERPROFILE 'Desktop')
                $dirs += (Join-Path $env:USERPROFILE 'Documents')
            }
            $seen = @{}
            $items = @()
            foreach ($dir in $dirs) {
                if (-not (Test-Path $dir)) { continue }
                Get-ChildItem -Path $dir -Recurse -Depth 2 -Filter '*.xml' -ErrorAction SilentlyContinue | ForEach-Object {
                    $full = $_.FullName
                    if ($seen.ContainsKey($full)) { return }
                    # Quick heuristic: inspect first 512 bytes for <Playlist
                    try {
                        $head = Get-Content -Path $full -TotalCount 5 -ErrorAction SilentlyContinue | Out-String
                        if ($head -match '<Playlist\b' -or $_.Name -match 'play') {
                            $seen[$full] = $true
                            $items += @{
                                path          = $full
                                name          = $_.Name
                                size_bytes    = $_.Length
                                last_modified = Format-DateIso $_.LastWriteTime
                            }
                        }
                    } catch {}
                }
            }
            return @{ playlists = @($items) }
        }

        'load_playlist' {
            $proj = Get-ProjectOrThrow $P.project_name
            $path = [string]$P.playlist_path
            if (-not (Test-Path $path)) {
                throw "PLAYLIST_NOT_FOUND::Playlist file '$path' does not exist on Controller."
            }
            $plm = New-Object Microsoft.Windows.Kits.Hardware.ObjectModel.PlaylistManager($proj)
            $removeOthers = if ($null -ne $P.remove_existing_tests_not_in_playlist) { [bool]$P.remove_existing_tests_not_in_playlist } else { $false }
            $disableFeat = if ($null -ne $P.disable_feature_detection) { [bool]$P.disable_feature_detection } else { $false }
            $loaded = $plm.LoadPlaylist($path, $removeOthers, $disableFeat)
            return @{
                project_name       = [string]$proj.Name
                playlist_path      = $path
                playlist_loaded    = [bool]$plm.IsPlaylistLoaded()
                matched_test_count = if ($null -ne $loaded) { $loaded.Count } else { 0 }
            }
        }

        'unload_playlist' {
            $proj = Get-ProjectOrThrow $P.project_name
            $plm = New-Object Microsoft.Windows.Kits.Hardware.ObjectModel.PlaylistManager($proj)
            $plm.UnloadPlaylist()
            return @{
                project_name    = [string]$proj.Name
                playlist_loaded = [bool]$plm.IsPlaylistLoaded()
            }
        }

        'preview_playlist_matches' {
            $proj = Get-ProjectOrThrow $P.project_name
            $path = [string]$P.playlist_path
            if (-not (Test-Path $path)) {
                throw "PLAYLIST_NOT_FOUND::Playlist file '$path' does not exist on Controller."
            }
            $limit = if ($P.limit) { [int]$P.limit } else { 50 }
            $plm = New-Object Microsoft.Windows.Kits.Hardware.ObjectModel.PlaylistManager($proj)
            $pl = [Microsoft.Windows.Kits.Hardware.ObjectModel.PlaylistManager]::DeserializePlaylist($path)
            $matched = $plm.GetTestsFromProjectThatMatchPlaylist($pl)
            $serialized = @()
            $count = 0
            foreach ($t in $matched) {
                if ($count -ge $limit) { break }
                $serialized += (Serialize-TestSummary $t)
                $count++
            }
            return @{
                project_name  = [string]$proj.Name
                playlist_path = $path
                total_matched = $matched.Count
                tests         = @($serialized)
            }
        }

        'summarize_tests' {
            $proj = Get-ProjectOrThrow $P.project_name
            $plm = New-Object Microsoft.Windows.Kits.Hardware.ObjectModel.PlaylistManager($proj)
            $tests = Get-ProjectTests $proj
            $targetMap = Build-TestTargetMap $proj

            $byStatus = @{}
            $byCat = @{}
            $byMachine = @{}
            $totalMin = 0.0

            foreach ($t in $tests) {
                $st = [string]$t.Status
                if (-not $byStatus.ContainsKey($st)) { $byStatus[$st] = 0 }
                $byStatus[$st]++

                $tName = [string]$t.Name
                $cat = ($tName -split ' - ')[0]
                if ($cat.Length -gt 28) { $cat = ($tName -split ' ')[0] }
                if (-not $byCat.ContainsKey($cat)) { $byCat[$cat] = 0 }
                $byCat[$cat]++

                if ($null -ne $t.EstimatedRuntime) {
                    $totalMin += $t.EstimatedRuntime.TotalMinutes
                }

                $k = [string]$t.InstanceId
                if (-not $k) { $k = [string]$t.Id }
                if ($targetMap.ContainsKey($k)) {
                    foreach ($tgt in $targetMap[$k]) {
                        $mn = if ($tgt.machine) { [string]$tgt.machine } else { 'unknown' }
                        if (-not $byMachine.ContainsKey($mn)) { $byMachine[$mn] = 0 }
                        $byMachine[$mn]++
                    }
                }
            }

            # Sort categories by count descending (top 30)
            $topCats = [ordered]@{}
            $byCat.GetEnumerator() | Sort-Object Value -Descending | Select-Object -First 30 | ForEach-Object {
                $topCats[$_.Key] = $_.Value
            }

            return @{
                project_name            = [string]$proj.Name
                playlist_loaded         = [bool]$plm.IsPlaylistLoaded()
                total_tests             = $tests.Count
                total_estimated_minutes = [math]::Round($totalMin, 1)
                by_status               = $byStatus
                by_category             = $topCats
                by_machine              = $byMachine
            }
        }

        'search_tests' {
            $proj = Get-ProjectOrThrow $P.project_name
            $tests = Get-ProjectTests $proj
            $targetMap = Build-TestTargetMap $proj

            $query = if ($P.query) { [string]$P.query } else { '' }
            $status = if ($P.status) { ([string]$P.status).ToLowerInvariant() } else { '' }
            $machine = if ($P.machine_name) { ([string]$P.machine_name).ToLowerInvariant() } else { '' }
            $targetKw = if ($P.target_keyword) { ([string]$P.target_keyword).ToLowerInvariant() } else { '' }
            $hasMaxMin = ($null -ne $P.max_runtime_minutes)
            $maxMin = if ($hasMaxMin) { [double]$P.max_runtime_minutes } else { 0.0 }
            $offset = if ($P.offset) { [int]$P.offset } else { 0 }
            $limit = if ($P.limit) { [int]$P.limit } else { 50 }

            $matched = New-Object System.Collections.Generic.List[object]
            foreach ($t in $tests) {
                $tName = [string]$t.Name
                if ($query -and ($tName -notmatch $query)) { continue }
                if ($status -and (([string]$t.Status).ToLowerInvariant() -ne $status)) { continue }
                if ($hasMaxMin -and ($null -ne $t.EstimatedRuntime) -and ($t.EstimatedRuntime.TotalMinutes -gt $maxMin)) { continue }

                if ($machine -or $targetKw) {
                    $k = [string]$t.InstanceId
                    if (-not $k) { $k = [string]$t.Id }
                    $tgts = if ($targetMap.ContainsKey($k)) { @($targetMap[$k]) } else { @() }
                    if ($machine) {
                        $mOk = $false
                        foreach ($tg in $tgts) {
                            if ($tg.machine -and ([string]$tg.machine).ToLowerInvariant() -eq $machine) { $mOk = $true; break }
                        }
                        if (-not $mOk) { continue }
                    }
                    if ($targetKw) {
                        $tOk = $false
                        foreach ($tg in $tgts) {
                            if (([string]$tg.name).ToLowerInvariant().Contains($targetKw) -or ([string]$tg.key).ToLowerInvariant().Contains($targetKw)) {
                                $tOk = $true; break
                            }
                        }
                        if (-not $tOk) { continue }
                    }
                }
                $matched.Add($t)
            }

            $page = @()
            $end = [math]::Min($offset + $limit, $matched.Count)
            for ($i = $offset; $i -lt $end; $i++) {
                $page += (Serialize-TestSummary -Test $matched[$i] -TargetMap $targetMap -IncludeParams $true)
            }

            return @{
                project_name  = [string]$proj.Name
                total_matched = $matched.Count
                offset        = $offset
                limit         = $limit
                tests         = @($page)
            }
        }

        'get_test_details' {
            $proj = Get-ProjectOrThrow $P.project_name
            $tid = [string]$P.test_id
            $tests = Get-ProjectTests $proj
            $found = $null
            foreach ($t in $tests) {
                if ([string]$t.InstanceId -ieq $tid -or [string]$t.Id -ieq $tid) {
                    $found = $t
                    break
                }
            }
            if ($null -eq $found) {
                throw "TEST_NOT_FOUND::Test '$tid' not found in project '$($proj.Name)'."
            }

            $detail = Serialize-TestSummary $found
            $detail['description'] = [string]$found.Description
            $detail['schedule_options'] = [string]$found.ScheduleOptions
            $detail['requires_supplemental_content'] = [bool]$found.RequiresSupplementalContent

            $recent = @()
            foreach ($r in ($found.GetTestResults() | Select-Object -Last 10)) {
                $recent += (Serialize-TestResult $r)
            }
            $detail['recent_results'] = @($recent)
            return $detail
        }

        'schedule_tests' {
            $proj = Get-ProjectOrThrow $P.project_name
            $reqIds = @($P.test_ids)
            $reqMachines = @($P.machine_names)
            $dryRun = if ($null -ne $P.dry_run) { [bool]$P.dry_run } else { $true }
            $targetKeyFilter = if ($P.target_key) { [string]$P.target_key } else { '' }

            # Validate requested machines
            $machineObjs = New-Object 'System.Collections.Generic.List[Microsoft.Windows.Kits.Hardware.ObjectModel.Machine]'
            foreach ($mn in $reqMachines) {
                $m = Find-MachineByName ([string]$mn)
                if ($null -eq $m) {
                    throw "MACHINE_NOT_FOUND::Machine '$mn' not found."
                }
                if ([string]$m.Status -ne 'Ready') {
                    throw "MACHINE_NOT_READY::Machine '$mn' is currently '$($m.Status)'. Call set_machine_status to set it to Ready first."
                }
                $machineObjs.Add($m)
            }

            $allTests = Get-ProjectTests $proj
            $selected = New-Object System.Collections.Generic.List[object]
            $missing = @()

            foreach ($id in $reqIds) {
                $idStr = [string]$id
                $hits = @()
                foreach ($t in $allTests) {
                    if ([string]$t.InstanceId -ieq $idStr -or [string]$t.Id -ieq $idStr) {
                        if ($targetKeyFilter) {
                            $hasKey = $false
                            foreach ($tg in $t.GetTestTargets()) {
                                if ([string]$tg.Key -ieq $targetKeyFilter) { $hasKey = $true; break }
                            }
                            if (-not $hasKey) { continue }
                        }
                        $hits += $t
                    }
                }
                if ($hits.Count -eq 0) {
                    $missing += $idStr
                } else {
                    foreach ($h in $hits) { $selected.Add($h) }
                }
            }

            if ($missing.Count -gt 0) {
                throw "TEST_NOT_FOUND::Test IDs not found in project '$($proj.Name)': $($missing -join ', ')"
            }

            $plan = @()
            $totalMin = 0.0
            foreach ($t in $selected) {
                $summary = Serialize-TestSummary $t
                $totalMin += [double]$summary.estimated_runtime_minutes
                $plan += $summary
            }

            if ($dryRun) {
                return @{
                    dry_run                 = $true
                    project_name            = [string]$proj.Name
                    selected_count          = $plan.Count
                    total_estimated_minutes = [math]::Round($totalMin, 1)
                    machine_names           = @($reqMachines)
                    parameters              = if ($P.parameters) { $P.parameters } else { @{} }
                    tests                   = @($plan)
                }
            }

            $scheduled = @()
            foreach ($t in $selected) {
                if ($P.parameters) {
                    foreach ($prop in $P.parameters.PSObject.Properties) {
                        $t.SetParameter([string]$prop.Name, [string]$prop.Value, [Microsoft.Windows.Kits.Hardware.ObjectModel.ParameterSetAsDefault]::DoNotSetAsDefault) | Out-Null
                    }
                }
                $resList = if ($machineObjs.Count -gt 0) {
                    $t.QueueTest($machineObjs)
                } else {
                    $t.QueueTest()
                }
                foreach ($r in $resList) {
                    $scheduled += @{
                        test_id   = [string]$t.Id
                        test_name = [string]$t.Name
                        result_id = [string]$r.InstanceId
                        machine   = if ($r.Machine) { [string]$r.Machine.Name } else { '' }
                    }
                }
            }

            return @{
                dry_run         = $false
                project_name    = [string]$proj.Name
                scheduled_count = $scheduled.Count
                scheduled       = @($scheduled)
            }
        }

        'get_run_status' {
            $proj = Get-ProjectOrThrow $P.project_name
            $statusFilter = if ($P.status) { ([string]$P.status).ToLowerInvariant() } else { '' }
            $limit = if ($P.limit) { [int]$P.limit } else { 50 }

            $counts = @{}
            $filtered = @()
            foreach ($pi in $proj.GetProductInstances()) {
                foreach ($t in $pi.GetTests()) {
                    foreach ($r in $t.GetTestResults()) {
                        $st = [string]$r.Status
                        if (-not $counts.ContainsKey($st)) { $counts[$st] = 0 }
                        $counts[$st]++
                        if (-not $statusFilter -or ($st.ToLowerInvariant() -eq $statusFilter)) {
                            $filtered += (Serialize-TestResult $r)
                        }
                    }
                }
            }
            $sliced = @($filtered | Sort-Object -Property schedule_time -Descending | Select-Object -First $limit)
            return @{
                project_name   = [string]$proj.Name
                project_status = [string]$proj.Info.Status
                counts         = $counts
                total_results  = $filtered.Count
                results        = @($sliced)
            }
        }

        'cancel_tests' {
            $proj = Get-ProjectOrThrow $P.project_name
            $targetIds = @($P.result_ids)
            $cancelled = @()
            foreach ($pi in $proj.GetProductInstances()) {
                foreach ($t in $pi.GetTests()) {
                    foreach ($r in $t.GetTestResults()) {
                        $st = [string]$r.Status
                        if ($st -notin @('InQueue', 'Running')) { continue }
                        $rid = [string]$r.InstanceId
                        $tid = [string]$t.Id
                        if ($targetIds.Count -eq 0 -or ($targetIds -contains $rid) -or ($targetIds -contains $tid)) {
                            $r.Cancel()
                            $cancelled += $rid
                        }
                    }
                }
            }
            return @{
                project_name         = [string]$proj.Name
                cancelled_count      = $cancelled.Count
                cancelled_result_ids = @($cancelled)
            }
        }

        'get_failure_logs' {
            $proj = Get-ProjectOrThrow $P.project_name
            $reqRid = if ($P.result_id) { [string]$P.result_id } else { '' }
            $reqTid = if ($P.test_id) { [string]$P.test_id } else { '' }
            $limit = if ($P.limit) { [int]$P.limit } else { 20 }

            $failures = @()
            foreach ($pi in $proj.GetProductInstances()) {
                foreach ($t in $pi.GetTests()) {
                    foreach ($r in $t.GetTestResults()) {
                        if ($failures.Count -ge $limit) { break }
                        $rid = [string]$r.InstanceId
                        $tid = [string]$t.Id
                        if ($reqRid -and ($rid -ine $reqRid)) { continue }
                        if ($reqTid -and ($tid -ine $reqTid)) { continue }
                        if (-not $reqRid -and -not $reqTid -and ([string]$r.Status -ne 'Failed')) { continue }

                        $taskList = @()
                        try {
                            foreach ($tk in $r.GetTasks()) {
                                $tkSt = [string]$tk.Status
                                if ($tkSt -eq 'Failed' -or $reqRid) {
                                    $taskLogEntries = Get-TaskLogEntries $tk
                                    $logs = @($taskLogEntries | ForEach-Object { [string]$_.name })
                                    $taskList += @{
                                        name          = [string]$tk.Name
                                        status        = $tkSt
                                        stage         = [string]$tk.Stage
                                        error_message = [string]$tk.TaskErrorMessage
                                        log_files     = @($logs)
                                    }
                                }
                            }
                        } catch {}

                        $resultLogs = @()
                        try {
                            foreach ($rl in $r.GetLogs()) {
                                if ([string]$rl.LogType -ne 'Gatherer') {
                                    $resultLogs += @{
                                        name     = [string]$rl.Name
                                        log_type = [string]$rl.LogType
                                    }
                                }
                            }
                        } catch {}

                        $failures += @{
                            result_id      = $rid
                            test_id        = $tid
                            test_name      = [string]$t.Name
                            status         = [string]$r.Status
                            machine        = if ($r.Machine) { [string]$r.Machine.Name } else { '' }
                            has_bugchecked = [bool]$r.HasBugchecked
                            result_logs    = @($resultLogs)
                            tasks          = @($taskList)
                        }
                    }
                }
            }
            return @{
                project_name = [string]$proj.Name
                failures     = @($failures)
            }
        }

        'extract_result_log' {
            $proj = Get-ProjectOrThrow $P.project_name
            $rid = [string]$P.result_id
            $reqName = if ($P.log_name) { [string]$P.log_name } else { '' }

            $resObj = Find-TestResultById $proj $rid
            if ($null -eq $resObj) {
                throw "RESULT_NOT_FOUND::TestResult '$rid' not found in project '$($proj.Name)'."
            }

            $allEntries = @()
            try {
                foreach ($tk in $resObj.GetTasks()) {
                    $allEntries += (Get-TaskLogEntries $tk)
                }
            } catch {}
            try {
                foreach ($rl in $resObj.GetLogs()) {
                    $allEntries += @{
                        log         = $rl
                        name        = [string]$rl.Name
                        log_type    = [string]$rl.LogType
                        task_name   = ''
                        task_status = ''
                    }
                }
            } catch {}

            $available = @($allEntries | Where-Object { $_.log_type -ne 'Gatherer' } | ForEach-Object {
                @{
                    name        = $_.name
                    log_type    = $_.log_type
                    task_name   = $_.task_name
                    task_status = $_.task_status
                }
            })

            $chosen = $null
            if ($reqName) {
                $chosen = $allEntries | Where-Object { $_.name -ieq $reqName } | Select-Object -First 1
                if ($null -eq $chosen) {
                    $chosen = $allEntries | Where-Object { $_.name -ilike "*$reqName*" } | Select-Object -First 1
                }
            } else {
                # Prefer .wtl from a Failed task, then any .wtl from tasks/results
                $chosen = $allEntries | Where-Object { $_.name -match '\.wtl$' -and $_.task_status -eq 'Failed' } | Select-Object -First 1
                if ($null -eq $chosen) {
                    $chosen = $allEntries | Where-Object { $_.name -match '\.wtl$' } | Select-Object -First 1
                }
            }

            if ($null -eq $chosen) {
                $namesList = ($available | ForEach-Object { $_.name }) -join ', '
                throw "LOG_NOT_FOUND::No matching WTL/log file found for result '$rid'. Available non-gatherer logs: $namesList"
            }

            $tmpDir = Join-Path $env:TEMP 'hlk_tools_logs'
            if (-not (Test-Path $tmpDir)) { New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null }
            $safeName = [System.IO.Path]::GetFileName($chosen.name)
            $tmpFile = Join-Path $tmpDir ("$([Guid]::NewGuid().ToString('N'))_$safeName")
            $chosen.log.WriteLogTo($tmpFile)

            return @{
                project_name   = [string]$proj.Name
                result_id      = $rid
                test_name      = if ($resObj.Test) { [string]$resObj.Test.Name } else { '' }
                result_status  = [string]$resObj.Status
                log_name       = [string]$chosen.name
                log_type       = [string]$chosen.log_type
                task_name      = [string]$chosen.task_name
                remote_path    = $tmpFile
                size_bytes     = (Get-Item $tmpFile).Length
                available_logs = @($available)
            }
        }

        'delete_temp_file' {
            $path = [string]$P.path
            $allowedRoot = (Join-Path $env:TEMP 'hlk_tools_logs').TrimEnd('\') + '\'
            $full = [System.IO.Path]::GetFullPath($path)
            if (-not $full.StartsWith($allowedRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw "FORBIDDEN_PATH::Refusing to delete file outside hlk_tools_logs temp folder."
            }
            if (Test-Path $full) {
                Remove-Item -Path $full -Force -ErrorAction SilentlyContinue
            }
            return @{ deleted = $true; path = $full }
        }

        'export_hlkx' {
            $proj = Get-ProjectOrThrow $P.project_name
            $outPath = [string]$P.output_path
            if (-not $outPath.EndsWith('.hlkx', [System.StringComparison]::OrdinalIgnoreCase)) {
                $outPath = $outPath + '.hlkx'
            }
            $mode = if ($P.mode) { ([string]$P.mode).ToLowerInvariant() } else { 'full' }
            $dryRun = if ($null -ne $P.dry_run) { [bool]$P.dry_run } else { $false }
            $suppDir = if ($P.supplemental_dir) { [string]$P.supplemental_dir } else { '' }

            if ($suppDir -and (-not (Test-Path $suppDir))) {
                throw "SUPPLEMENTAL_DIR_NOT_FOUND::Supplemental directory '$suppDir' does not exist on Controller."
            }

            $selectedTests = New-Object 'System.Collections.Generic.List[Microsoft.Windows.Kits.Hardware.ObjectModel.Test]'
            $selectedResults = New-Object 'System.Collections.Generic.List[Microsoft.Windows.Kits.Hardware.ObjectModel.TestResult]'

            if ($mode -eq 'partial_tests') {
                $reqIds = @($P.test_ids)
                if ($reqIds.Count -eq 0) { throw "EMPTY_TEST_LIST::test_ids is required when mode='partial_tests'." }
                $allTests = Get-ProjectTests $proj
                foreach ($id in $reqIds) {
                    $idStr = [string]$id
                    foreach ($t in $allTests) {
                        if ([string]$t.InstanceId -ieq $idStr -or [string]$t.Id -ieq $idStr) {
                            $selectedTests.Add($t)
                        }
                    }
                }
                if ($selectedTests.Count -eq 0) {
                    throw "TEST_NOT_FOUND::None of the requested test_ids matched in project '$($proj.Name)'."
                }
            } elseif ($mode -eq 'partial_results') {
                $reqRids = @($P.result_ids)
                if ($reqRids.Count -eq 0) { throw "EMPTY_RESULT_LIST::result_ids is required when mode='partial_results'." }
                foreach ($rid in $reqRids) {
                    $rObj = Find-TestResultById $proj ([string]$rid)
                    if ($null -ne $rObj) { $selectedResults.Add($rObj) }
                }
                if ($selectedResults.Count -eq 0) {
                    throw "RESULT_NOT_FOUND::None of the requested result_ids matched in project '$($proj.Name)'."
                }
            } elseif ($mode -ne 'full') {
                throw "INVALID_EXPORT_MODE::Unsupported mode '$mode'. Use 'full', 'partial_tests', or 'partial_results'."
            }

            if ($dryRun) {
                return @{
                    dry_run          = $true
                    project_name     = [string]$proj.Name
                    mode             = $mode
                    output_path      = $outPath
                    supplemental_dir = $suppDir
                    selected_tests   = $selectedTests.Count
                    selected_results = $selectedResults.Count
                }
            }

            $parentDir = [System.IO.Path]::GetDirectoryName($outPath)
            if ($parentDir -and (-not (Test-Path $parentDir))) {
                New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
            }

            $writer = New-Object Microsoft.Windows.Kits.Hardware.ObjectModel.Submission.PackageWriter($proj)
            try {
                if ($suppDir) {
                    $writer.AddSupplementalFiles($suppDir)
                }
                if ($mode -eq 'full') {
                    $writer.Save($outPath)
                } elseif ($mode -eq 'partial_tests') {
                    $writer.SavePartialPackage($outPath, $selectedTests)
                } elseif ($mode -eq 'partial_results') {
                    $writer.SavePartialPackage($outPath, $selectedResults)
                }
            } finally {
                $writer.Dispose()
            }

            $fi = Get-Item $outPath
            return @{
                dry_run          = $false
                project_name     = [string]$proj.Name
                mode             = $mode
                output_path      = $fi.FullName
                size_bytes       = $fi.Length
                supplemental_dir = $suppDir
                selected_tests   = $selectedTests.Count
                selected_results = $selectedResults.Count
            }
        }

        default {
            throw "UNKNOWN_ACTION::Unsupported worker action '$Action'."
        }
    }
}

# ---- Start Loopback Authenticated TCP Listener ----
# Avoids Windows OpenSSH 9.x stdin pipe stalling on multi-request sessions while
# requiring zero firewall rules (binds exclusively to 127.0.0.1 ephemeral port).
$listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
$listener.Start()
$listenPort = $listener.LocalEndpoint.Port
$sessionToken = [Guid]::NewGuid().ToString('N')

# Announce ready on stdout (transport reads port + token, then connects over loopback / SSH direct-tcpip)
Write-Frame -Prefix '__HLK_READY__:' -Payload @{
    ok   = $true
    data = @{
        controller_name = $script:ControllerName
        hlk_version     = $script:HlkVersion
        studio_dir      = $script:StudioDir
        port            = $listenPort
        token           = $sessionToken
    }
}

try {
    $tcpClient = $listener.AcceptTcpClient()
    $netStream = $tcpClient.GetStream()
    $reader = New-Object System.IO.StreamReader($netStream, $utf8NoBom)
    $writer = New-Object System.IO.StreamWriter($netStream, $utf8NoBom)
    $writer.AutoFlush = $true
    $script:OutWriter = $writer

    while ($true) {
        $line = $reader.ReadLine()
        if ($null -eq $line) { break }
        $trimmed = $line.Trim()
        if (-not $trimmed) { continue }

        $reqId = ''
        try {
            $req = $trimmed | ConvertFrom-Json
            $reqId = [string]$req.id
            if ([string]$req.token -ne $sessionToken) {
                Write-Err -ReqId $reqId -Code 'UNAUTHORIZED' -Message 'Invalid worker session token.'
                break
            }
            $action = [string]$req.action
            $params = $req.params
            $res = Invoke-Action -Action $action -P $params
            Write-Ok -ReqId $reqId -Data $res
        } catch {
            $msg = $_.Exception.Message
            $code = 'OBJECTMODEL_ERROR'
            $hint = $null
            if ($msg -match '^([A-Z0-9_]+)::(.+)$') {
                $code = $Matches[1]
                $msg = $Matches[2]
            }
            $stack = $_.ScriptStackTrace
            Write-Err -ReqId $reqId -Code $code -Message $msg -Hint $hint -Details @{ stack = $stack }
        }
    }
} finally {
    if ($tcpClient) { $tcpClient.Close() }
    $listener.Stop()
}
