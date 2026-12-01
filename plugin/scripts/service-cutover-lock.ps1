param(
    [Parameter(Mandatory = $true)][string]$LeasePath,
    [Parameter(Mandatory = $true)][int]$OwnerPid,
    [long]$ReleaseHandle = 0,
    [ValidateSet("Shared", "Exclusive")][string]$Mode = "Exclusive"
)

$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class ServiceCutoverLease {
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll")]
    private static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool DuplicateHandle(IntPtr sourceProcess, IntPtr source,
        IntPtr targetProcess, out IntPtr target, uint access, bool inherit, uint options);

    public static long TransferTo(int pid, IntPtr handle) {
        return Copy(pid, handle, false);
    }

    public static void ReleaseFrom(int pid, long handle) {
        Copy(pid, new IntPtr(handle), true);
    }

    private static long Copy(int pid, IntPtr handle, bool release) {
        const uint ProcessDuplicateHandle = 0x0040;
        const uint SameAccess = 0x0002;
        const uint CloseSource = 0x0001;
        IntPtr owner = OpenProcess(ProcessDuplicateHandle, false, pid);
        if (owner == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
        try {
            IntPtr current = GetCurrentProcess();
            IntPtr copy;
            if (!DuplicateHandle(release ? owner : current, handle,
                release ? current : owner, out copy, 0, false,
                release ? SameAccess | CloseSource : SameAccess))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            if (release) CloseHandle(copy);
            return copy.ToInt64();
        } finally {
            CloseHandle(owner);
        }
    }
}
'@

if ($ReleaseHandle -ne 0) {
    [ServiceCutoverLease]::ReleaseFrom($OwnerPid, $ReleaseHandle)
    exit 0
}

$sharing = [IO.FileShare]::None
if ($Mode -eq "Shared") {
    $sharing = [IO.FileShare]::ReadWrite
}
try {
    $lease = [IO.File]::Open(
        $LeasePath,
        [IO.FileMode]::OpenOrCreate,
        [IO.FileAccess]::ReadWrite,
        $sharing
    )
} catch [IO.IOException] {
    $errorDetail = $_.Exception
    while ($errorDetail.InnerException) {
        $errorDetail = $errorDetail.InnerException
    }
    if (($errorDetail.HResult -band 65535) -eq 32) { exit 75 }
    throw
}

try {
    [ServiceCutoverLease]::TransferTo($OwnerPid, $lease.SafeFileHandle.DangerousGetHandle())
} finally {
    $lease.Dispose()
}
