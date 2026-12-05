# Creates "Cortana" shortcuts on the Desktop and in the Start menu that open
# the desktop app (desktop.py) with her icon, without a console window.
#
#   Right-click this file -> "Run with PowerShell", or:
#   powershell -ExecutionPolicy Bypass -File create_shortcuts.ps1
#
# The shortcuts carry the same app ID as her window (desktop.py, APP_ID),
# so when you pin her to the taskbar, the pinned icon and the open window
# are one and the same button. Run it again after moving the project folder.

$ErrorActionPreference = "Stop"

$project = $PSScriptRoot
$pythonw = Join-Path $project ".venv\Scripts\pythonw.exe"
$script  = Join-Path $project "desktop.py"
$icon    = Join-Path $project "static\cortana.ico"
$appId   = "Cortana.Assistant.Desktop"   # must match APP_ID in desktop.py

foreach ($file in @($pythonw, $script, $icon)) {
    if (-not (Test-Path $file)) {
        throw "Missing $file. Run run_desktop.bat once first (it sets up .venv)."
    }
}

# Windows' own shortcut interfaces: the usual WScript.Shell can't set the
# app ID, so the shortcut is written through IShellLink + IPropertyStore.
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;

[ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IShellLinkW {
    void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder file, int size, IntPtr data, uint flags);
    void GetIDList(out IntPtr idList);
    void SetIDList(IntPtr idList);
    void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder name, int size);
    void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string name);
    void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder dir, int size);
    void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string dir);
    void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder args, int size);
    void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string args);
    void GetHotkey(out short hotkey);
    void SetHotkey(short hotkey);
    void GetShowCmd(out int showCmd);
    void SetShowCmd(int showCmd);
    void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int size, out int index);
    void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string path, int index);
    void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string path, uint reserved);
    void Resolve(IntPtr hwnd, uint flags);
    void SetPath([MarshalAs(UnmanagedType.LPWStr)] string file);
}

[ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPropertyStore {
    void GetCount(out uint count);
    void GetAt(uint index, out PropertyKey key);
    void GetValue(ref PropertyKey key, out PropVariant value);
    void SetValue(ref PropertyKey key, ref PropVariant value);
    void Commit();
}

[StructLayout(LayoutKind.Sequential, Pack = 4)]
struct PropertyKey { public Guid FormatId; public uint PropertyId; }

[StructLayout(LayoutKind.Explicit)]
struct PropVariant {
    [FieldOffset(0)] public ushort Type;
    [FieldOffset(8)] public IntPtr Pointer;
}

[ComImport, Guid("00021401-0000-0000-C000-000000000046")]
class ShellLink { }

public static class CortanaShortcut {
    public static void Save(string path, string target, string args, string workDir,
                            string icon, string description, string appId) {
        var link = (IShellLinkW)new ShellLink();
        link.SetPath(target);
        link.SetArguments(args);
        link.SetWorkingDirectory(workDir);
        link.SetIconLocation(icon, 0);
        link.SetDescription(description);

        // System.AppUserModel.ID
        var key = new PropertyKey {
            FormatId = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), PropertyId = 5 };
        var value = new PropVariant { Type = 31 /* VT_LPWSTR */,
                                      Pointer = Marshal.StringToCoTaskMemUni(appId) };
        try {
            var store = (IPropertyStore)link;
            store.SetValue(ref key, ref value);
            store.Commit();
        } finally {
            Marshal.FreeCoTaskMem(value.Pointer);
        }

        ((IPersistFile)link).Save(path, true);
    }
}
"@

$places = @(
    [Environment]::GetFolderPath("Desktop"),
    [Environment]::GetFolderPath("Programs")   # Start menu
)

foreach ($folder in $places) {
    $lnk = Join-Path $folder "Cortana.lnk"
    [CortanaShortcut]::Save($lnk, $pythonw, "`"$script`"", $project, $icon,
                            "Cortana - personal AI assistant", $appId)
    Write-Host "Created $lnk"
}

Write-Host ""
Write-Host "Done. To add her to the taskbar: open Start, find Cortana,"
Write-Host "right-click -> Pin to taskbar (or right-click her taskbar button while she's open)."
