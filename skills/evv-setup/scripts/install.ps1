# Install a trusted, locally built or verified Evv binary for this user.
[CmdletBinding()]
param([Parameter(Mandatory)][string]$BinaryPath)
$ErrorActionPreference = 'Stop'

$source = (Get-Item -LiteralPath $BinaryPath).FullName
$dir = Join-Path $env:LOCALAPPDATA 'Programs\Evv'
$dest = Join-Path $dir 'evv.exe'
$arch = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
if ($arch -eq 'x64') { $arch = 'amd64' }
$version = & $source --version
if ($LASTEXITCODE -ne 0 -or $version -notlike "evv * (windows/$arch)") {
    throw "Expected a Windows $arch Evv binary."
}

New-Item -ItemType Directory -Force -Path $dir | Out-Null
if ($source -ne $dest) {
    Copy-Item -LiteralPath $source -Destination $dest -Force
}
& $dest --version
if ($LASTEXITCODE -ne 0) { throw "Cannot start $dest" }

function Test-EvvPathEntry([string]$Value) {
    foreach ($entry in $Value.Split(';')) {
        if ([Environment]::ExpandEnvironmentVariables($entry.Trim().Trim('"')).TrimEnd('\') -eq $dir) {
            return $true
        }
    }
    return $false
}

# Preserve unexpanded references and the registry type of the user's PATH.
$key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
try {
    $value = $key.GetValue('Path', $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    if (-not (Test-EvvPathEntry $value)) {
        $kind = if ($null -eq $value) { 'ExpandString' } else { $key.GetValueKind('Path') }
        $updated = if ($value) { $value.TrimEnd(';') + ';' + $dir } else { $dir }
        $key.SetValue('Path', $updated, $kind)
        if (-not ('Evv.EnvironmentChange' -as [type])) {
            Add-Type -Namespace Evv -Name EnvironmentChange -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
public static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint msg, UIntPtr wParam, string lParam, uint flags, uint timeout, out UIntPtr result);
'@
        }
        $result = [UIntPtr]::Zero
        [void][Evv.EnvironmentChange]::SendMessageTimeout([IntPtr]0xffff, 0x1a, [UIntPtr]::Zero, 'Environment', 2, 1000, [ref]$result)
    }
} finally {
    $key.Dispose()
}
if (-not (Test-EvvPathEntry $env:Path)) { $env:Path += ";$dir" }
Write-Output "Installed $dest"
if ((Get-Command evv -ErrorAction SilentlyContinue).Source -ne $dest) {
    Write-Warning "Another command takes priority. Check Get-Command evv -All."
}
