# Check for earlier Git Bash service starts without reading or modifying caches.
param(
    [Parameter(Mandatory=$true)]
    [ValidateSet('backend', 'dashboard')]
    [string]$Role,
    [Parameter(Mandatory=$true)]
    [uint32]$OwnerPid
)
$ErrorActionPreference = 'Stop'
$account = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$launcher = '(?:^|[\\/\s"])' + $Role + '-service\.sh(?:[\s"]|$)'
$processes = @(Get-CimInstance Win32_Process -Filter "Name = 'bash.exe'")
$owner = $processes | Where-Object ProcessId -eq $OwnerPid | Select-Object -First 1
if (!$owner -or !$owner.CreationDate -or !$owner.CommandLine) { exit 75 }

# Git for Windows can keep bin\bash.exe alive while usr\bin\bash.exe runs
# the script. Only excuse this shell's verified forwarding parent.
$wrapper = $null
if ($owner.ExecutablePath -match '^(.*)\\usr\\bin\\bash[.]exe$') {
    $wrapper = Join-Path $Matches[1] 'bin\bash.exe'
}
$ownerSeen = $false
foreach ($process in $processes) {
    $isOwner = $process.ProcessId -eq $OwnerPid
    if (!$isOwner -and $process.CommandLine -and $process.CommandLine -notmatch $launcher) {
        continue
    }
    try {
        $sid = Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid
    } catch {
        # A process that exited between observations cannot mutate the record.
        if (Get-CimInstance Win32_Process -Filter "ProcessId = $($process.ProcessId)") {
            throw
        }
        continue
    }
    if ($sid.ReturnValue -ne 0) {
        if (Get-CimInstance Win32_Process -Filter "ProcessId = $($process.ProcessId)") {
            exit 75
        }
        continue
    }
    if ($sid.Sid -ne $account) { continue }
    if ($isOwner) {
        $ownerSeen = $true
    } elseif (!$wrapper -or $process.ProcessId -ne $owner.ParentProcessId -or
        $process.ExecutablePath -ne $wrapper -or !$process.CreationDate -or
        $process.CreationDate -gt $owner.CreationDate) {
        exit 75
    }
}
if (!$ownerSeen) { exit 75 }
