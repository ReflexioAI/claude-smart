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
$ownerSeen = $false
foreach ($process in Get-CimInstance Win32_Process -Filter "Name = 'bash.exe'") {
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
        if (!$process.CreationDate -or !$process.CommandLine) { exit 75 }
        $ownerSeen = $true
    } else {
        exit 75
    }
}
if (!$ownerSeen) { exit 75 }
