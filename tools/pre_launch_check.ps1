<#
.SYNOPSIS
    Pre-launch performance & environment health check for BFV offline 32v32 TONGA sessions.
    Read-only diagnostics (except optionally restoring a minimized TongaLauncher window).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools/pre_launch_check.ps1
    powershell -ExecutionPolicy Bypass -File tools/pre_launch_check.ps1 -GameDir "D:\Games\Battlefield V"
#>
param(
    [string]$GameDir = ""
)

$ErrorActionPreference = 'SilentlyContinue'

Write-Host "================ BFV 32v32 Pre-Launch Health Check ================" -ForegroundColor Cyan

# 1. Physical RAM check
$os = Get-CimInstance Win32_OperatingSystem
$totalGB = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
$freeGB  = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
$usedGB  = [math]::Round(($os.TotalVisibleMemorySize - $os.FreePhysicalMemory) / 1MB, 1)
$memColor = if ($freeGB -ge 10.0) { 'Green' } elseif ($freeGB -ge 8.5) { 'Yellow' } else { 'Red' }
Write-Host ("`n[1] Physical RAM: Used {0} GB / {1} GB | Free {2} GB" -f $usedGB, $totalGB, $freeGB) -ForegroundColor $memColor
if ($freeGB -lt 10.0) {
    Write-Host "    Tip: Free up to 10+ GB before launching 32v32 + streaming/recording to avoid paging stutters. Top 10 processes:" -ForegroundColor Yellow
    Get-Process | Sort-Object PrivateMemorySize64 -Descending | Select-Object -First 10 `
        ProcessName, Id, @{N='Priv_MB';E={[math]::Round($_.PrivateMemorySize64/1MB,0)}}, @{N='WS_MB';E={[math]::Round($_.WorkingSet64/1MB,0)}} | Format-Table -AutoSize
}

# 2. Check if TongaLauncher.exe is minimized (causes skipped Frosty injection + 100% single-core CPU spin)
Write-Host "[2] Checking TongaLauncher.exe state..." -ForegroundColor Cyan
$tonga = Get-Process TongaLauncher -ErrorAction SilentlyContinue
if (-not $tonga) {
    Write-Host "    TongaLauncher is not running (remember: run as Administrator and NEVER minimize it)." -ForegroundColor Gray
} else {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public class TongaWinCheck {
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}
"@ -ErrorAction SilentlyContinue
    foreach ($p in $tonga) {
        $hwnd = $p.MainWindowHandle
        $iconic = ($hwnd -ne [IntPtr]::Zero) -and [TongaWinCheck]::IsIconic($hwnd)
        if ($iconic) {
            Write-Host ("    [WARNING] TongaLauncher (PID {0}) is MINIMIZED! Injection is paused and 1 CPU core is spinning at 100%!" -f $p.Id) -ForegroundColor Red
            [TongaWinCheck]::ShowWindow($hwnd, 9) | Out-Null
            Start-Sleep -Milliseconds 300
            if ([TongaWinCheck]::IsIconic($hwnd)) {
                Write-Host "    Please manually restore TongaLauncher from the taskbar (move it aside, do not minimize)." -ForegroundColor Red
            } else {
                Write-Host "    Auto-restored TongaLauncher window." -ForegroundColor Green
            }
        } else {
            Write-Host ("    [OK] TongaLauncher (PID {0}) is not minimized." -f $p.Id) -ForegroundColor Green
        }
    }
}

# 3. Check user.cfg and PROFSAVE_profile
Write-Host "`n[3] Checking BFV performance configs..." -ForegroundColor Cyan
if (-not $GameDir) {
    $candidates = @(
        "C:\Program Files (x86)\Steam\steamapps\common\Battlefield V",
        "C:\Program Files\EA Games\Battlefield V",
        "D:\SteamLibrary\steamapps\common\Battlefield V",
        "E:\SteamLibrary\steamapps\common\Battlefield V"
    )
    $steamReg = (Get-ItemProperty -Path "HKCU:\Software\Valve\Steam" -Name SteamPath -ErrorAction SilentlyContinue).SteamPath
    if ($steamReg) {
        $steamRoot = $steamReg -replace '/', '\'
        $candidates = @((Join-Path $steamRoot "steamapps\common\Battlefield V")) + $candidates
    }
    foreach ($cand in $candidates) {
        if (Test-Path (Join-Path $cand "bfv.exe")) {
            $GameDir = $cand
            break
        }
    }
}

if ($GameDir -and (Test-Path $GameDir)) {
    $userCfg = Join-Path $GameDir "user.cfg"
    if (Test-Path $userCfg) {
        Write-Host ("    [OK] user.cfg found at {0}" -f $userCfg) -ForegroundColor Green
    } else {
        Write-Host ("    [Info] No user.cfg in {0} (optional: cap FPS & reserve 1-2 CPU threads if streaming)." -f $GameDir) -ForegroundColor Yellow
    }
} else {
    Write-Host "    [Info] BFV install dir not auto-detected (pass -GameDir `"<Path>\Battlefield V`" to check user.cfg)." -ForegroundColor Gray
}

$pf = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Battlefield V\settings\PROFSAVE_profile'
if (Test-Path $pf) {
    $ffr = (Select-String -Path $pf -Pattern '^GstRender\.FutureFrameRendering\s+(\d+)' | Select-Object -First 1).Matches.Groups[1].Value
    $shd = (Select-String -Path $pf -Pattern '^GstRender\.ShadowQuality\s+(\d+)' | Select-Object -First 1).Matches.Groups[1].Value
    Write-Host ("    PROFSAVE_profile: FutureFrameRendering={0} (rec: 1), ShadowQuality={1} (rec: 0)" -f $ffr, $shd) -ForegroundColor $(if ($ffr -eq '1' -and $shd -eq '0') {'Green'} else {'Yellow'})
}

Write-Host "`nTip: In-game chat '!bots perf' shows live AI tick cost (healthy < 3 ms/tick)." -ForegroundColor Cyan
