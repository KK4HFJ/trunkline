# For GitHub's throwaway Windows machines only: turns on Microsoft's SSH server and
# makes two accounts with random passwords, for tests/test_windows_live.py.
$ErrorActionPreference = "Stop"
if (-not $env:GITHUB_ACTIONS) { throw "This changes accounts and services. It is meant for GitHub's test machines." }

if (-not (Get-Service sshd -ErrorAction SilentlyContinue)) {
    Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null
}
Start-Service sshd
# The first start writes the settings file. Ask for passwords by name, so a changed default can't hide a failure.
$cfg = "$env:ProgramData\ssh\sshd_config"
"PasswordAuthentication yes", "PubkeyAuthentication yes" + (Get-Content $cfg) | Set-Content $cfg
Restart-Service sshd

function New-Password { -join ((1..24) | ForEach-Object { [char](Get-Random -InputObject (48..57 + 65..90 + 97..122)) }) + "a1A!" }
foreach ($who in "tluser", "tladmin") {
    $pw = New-Password
    Write-Output "::add-mask::$pw"
    New-LocalUser $who -Password (ConvertTo-SecureString $pw -AsPlainText -Force) -PasswordNeverExpires | Out-Null
    $group = if ($who -eq "tladmin") { "S-1-5-32-544" } else { "S-1-5-32-545" }
    Add-LocalGroupMember -SID $group -Member $who
    # Server 2025 lets in only administrators and this group.
    if (Get-LocalGroup "OpenSSH Users" -ErrorAction SilentlyContinue) { Add-LocalGroupMember "OpenSSH Users" $who }
    "$($who.ToUpper())_PASSWORD=$pw" | Out-File $env:GITHUB_ENV -Append -Encoding utf8
}
"TRUNKLINE_WINDOWS_SSH=127.0.0.1" | Out-File $env:GITHUB_ENV -Append -Encoding utf8
$v = (Get-Item "$env:SystemRoot\System32\OpenSSH\sshd.exe").VersionInfo.ProductVersion
Write-Output "$((Get-CimInstance Win32_OperatingSystem).Caption), sshd $v"
