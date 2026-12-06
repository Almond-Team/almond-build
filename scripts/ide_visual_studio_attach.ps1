$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

public static class AlmondVisualStudio {
    [DllImport("ole32.dll")]
    private static extern int GetRunningObjectTable(int reserved, out IRunningObjectTable table);
    [DllImport("ole32.dll")]
    private static extern int CreateBindCtx(int reserved, out IBindCtx context);

    public static object[] RunningInstances() {
        IRunningObjectTable table;
        IBindCtx context;
        Marshal.ThrowExceptionForHR(GetRunningObjectTable(0, out table));
        Marshal.ThrowExceptionForHR(CreateBindCtx(0, out context));
        IEnumMoniker enumerator;
        table.EnumRunning(out enumerator);
        var matches = new IMoniker[1];
        var instances = new List<object>();
        while (enumerator.Next(1, matches, IntPtr.Zero) == 0) {
            try {
                string name;
                matches[0].GetDisplayName(context, null, out name);
                if (!name.StartsWith("!VisualStudio.DTE.", StringComparison.Ordinal)) continue;
                object instance;
                if (table.GetObject(matches[0], out instance) == 0) instances.Add(instance);
            } catch (COMException) { }
        }
        return instances.ToArray();
    }
}
'@

$solution = [IO.Path]::GetFullPath($env:ALMOND_ATTACH_SOLUTION)
$targetId = [int]$env:ALMOND_ATTACH_PID
$opened = $false
$deadline = [DateTime]::UtcNow.AddSeconds(75)
do {
    $instances = @([AlmondVisualStudio]::RunningInstances() | Where-Object {
        try { $_.Solution.FullName -eq $solution } catch { $false }
    })
    if ($instances.Count -gt 1) { throw "The solution is open in multiple Visual Studio instances: $solution" }
    if ($instances.Count -eq 1) {
        $target = $instances[0].Debugger.LocalProcesses | Where-Object ProcessID -eq $targetId
        if ($target) {
            $target.Attach()
            exit 0
        }
    } elseif (!$opened) {
        Start-Process -FilePath $env:ALMOND_ATTACH_IDE -ArgumentList ('"' + $solution + '"') -WindowStyle Normal
        $opened = $true
    }
    Start-Sleep -Milliseconds 250
} while ([DateTime]::UtcNow -lt $deadline)
throw "Visual Studio did not find local process $targetId in $solution"
