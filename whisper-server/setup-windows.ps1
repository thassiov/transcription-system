#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Automated setup for Whisper Server on Windows

.DESCRIPTION
    Installs: OpenSSH Server, WSL2, Docker Desktop, windows_exporter
    Run as Administrator in PowerShell

.NOTES
    Requires reboot after WSL2 install, then run again with -AfterReboot
#>

param(
    [switch]$AfterReboot,
    [switch]$SkipSSH,
    [switch]$SkipWSL,
    [switch]$SkipDocker,
    [switch]$SkipExporter
)

$ErrorActionPreference = "Stop"

function Write-Step { param($msg) Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-OK { param($msg) Write-Host "    [OK] $msg" -ForegroundColor Green }
function Write-Warn { param($msg) Write-Host "    [WARN] $msg" -ForegroundColor Yellow }
function Write-Err { param($msg) Write-Host "    [ERROR] $msg" -ForegroundColor Red }

# ------------------------------------------------------------------------------
# Step 1: Enable OpenSSH Server
# ------------------------------------------------------------------------------
if (-not $SkipSSH) {
    Write-Step "Enabling OpenSSH Server..."

    $sshCapability = Get-WindowsCapability -Online | Where-Object Name -like 'OpenSSH.Server*'

    if ($sshCapability.State -eq "Installed") {
        Write-OK "OpenSSH Server already installed"
    } else {
        Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
        Write-OK "OpenSSH Server installed"
    }

    # Start and enable SSH service
    Start-Service sshd
    Set-Service -Name sshd -StartupType Automatic
    Write-OK "SSH service started and enabled"

    # Firewall rule
    $rule = Get-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -ErrorAction SilentlyContinue
    if (-not $rule) {
        New-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -DisplayName "OpenSSH Server (TCP)" `
            -Direction Inbound -Protocol TCP -LocalPort 22 -Action Allow
        Write-OK "Firewall rule added for SSH"
    } else {
        Write-OK "Firewall rule already exists"
    }

    # Show IP for SSH access
    $ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -notlike "*Loopback*" -and $_.PrefixOrigin -eq "Dhcp" }).IPAddress
    Write-Host "`n    SSH ready: ssh $env:USERNAME@$ip" -ForegroundColor Yellow
}

# ------------------------------------------------------------------------------
# Step 2: Install WSL2
# ------------------------------------------------------------------------------
if (-not $SkipWSL -and -not $AfterReboot) {
    Write-Step "Installing WSL2..."

    $wslStatus = wsl --status 2>&1
    if ($LASTEXITCODE -eq 0 -and $wslStatus -match "Default Version: 2") {
        Write-OK "WSL2 already installed"
    } else {
        Write-Host "    Installing WSL2 (this will require a reboot)..."
        wsl --install --no-distribution

        Write-Warn "REBOOT REQUIRED"
        Write-Host "`n    After reboot, run this script again with -AfterReboot:" -ForegroundColor Yellow
        Write-Host "    .\setup-windows.ps1 -AfterReboot" -ForegroundColor White

        $reboot = Read-Host "`n    Reboot now? (y/n)"
        if ($reboot -eq 'y') {
            Restart-Computer
        }
        exit 0
    }
}

# ------------------------------------------------------------------------------
# Step 3: Install Ubuntu distro (after reboot)
# ------------------------------------------------------------------------------
if ($AfterReboot -and -not $SkipWSL) {
    Write-Step "Installing Ubuntu for WSL2..."

    $distros = wsl --list --quiet 2>&1
    if ($distros -match "Ubuntu") {
        Write-OK "Ubuntu already installed"
    } else {
        wsl --install -d Ubuntu --no-launch
        Write-OK "Ubuntu installed"
        Write-Host "    Run 'wsl' to complete Ubuntu setup (create user/password)" -ForegroundColor Yellow
    }
}

# ------------------------------------------------------------------------------
# Step 4: Install Docker Desktop
# ------------------------------------------------------------------------------
if (-not $SkipDocker) {
    Write-Step "Installing Docker Desktop..."

    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if ($docker) {
        Write-OK "Docker already installed"
    } else {
        $installerUrl = "https://desktop.docker.com/win/main/amd64/Docker%20Desktop%20Installer.exe"
        $installerPath = "$env:TEMP\DockerDesktopInstaller.exe"

        Write-Host "    Downloading Docker Desktop..."
        Invoke-WebRequest -Uri $installerUrl -OutFile $installerPath -UseBasicParsing

        Write-Host "    Installing Docker Desktop (this may take a few minutes)..."
        Start-Process -Wait -FilePath $installerPath -ArgumentList "install", "--quiet", "--accept-license"

        Remove-Item $installerPath -Force
        Write-OK "Docker Desktop installed"
        Write-Warn "You may need to log out and back in, then start Docker Desktop"
    }
}

# ------------------------------------------------------------------------------
# Step 5: Install windows_exporter
# ------------------------------------------------------------------------------
if (-not $SkipExporter) {
    Write-Step "Installing windows_exporter..."

    $service = Get-Service -Name "windows_exporter" -ErrorAction SilentlyContinue
    if ($service) {
        Write-OK "windows_exporter already installed"
    } else {
        $version = "0.25.1"
        $msiUrl = "https://github.com/prometheus-community/windows_exporter/releases/download/v$version/windows_exporter-$version-amd64.msi"
        $msiPath = "$env:TEMP\windows_exporter.msi"

        Write-Host "    Downloading windows_exporter v$version..."
        Invoke-WebRequest -Uri $msiUrl -OutFile $msiPath -UseBasicParsing

        Write-Host "    Installing windows_exporter..."
        Start-Process -Wait -FilePath msiexec.exe -ArgumentList "/i", $msiPath, "/quiet", "/norestart"

        Remove-Item $msiPath -Force
        Write-OK "windows_exporter installed (port 9182)"
    }

    # Firewall rule for windows_exporter
    $rule = Get-NetFirewallRule -Name "windows_exporter" -ErrorAction SilentlyContinue
    if (-not $rule) {
        New-NetFirewallRule -Name "windows_exporter" -DisplayName "Windows Exporter (Prometheus)" `
            -Direction Inbound -Protocol TCP -LocalPort 9182 -Action Allow
        Write-OK "Firewall rule added for windows_exporter"
    }
}

# ------------------------------------------------------------------------------
# Step 6: Firewall for Whisper Server
# ------------------------------------------------------------------------------
Write-Step "Configuring firewall for Whisper Server..."

$rule = Get-NetFirewallRule -Name "Whisper-Server" -ErrorAction SilentlyContinue
if (-not $rule) {
    New-NetFirewallRule -Name "Whisper-Server" -DisplayName "Whisper Transcription Server" `
        -Direction Inbound -Protocol TCP -LocalPort 9000 -Action Allow
    Write-OK "Firewall rule added for port 9000"
} else {
    Write-OK "Firewall rule already exists"
}

# ------------------------------------------------------------------------------
# Summary
# ------------------------------------------------------------------------------
Write-Host "`n" + "="*60 -ForegroundColor Cyan
Write-Host "SETUP COMPLETE" -ForegroundColor Green
Write-Host "="*60 -ForegroundColor Cyan

$ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -notlike "*Loopback*" -and $_.PrefixOrigin -eq "Dhcp" }).IPAddress

Write-Host "`nServices:"
Write-Host "  SSH:              ssh $env:USERNAME@$ip"
Write-Host "  windows_exporter: http://${ip}:9182/metrics"
Write-Host "  Whisper Server:   http://${ip}:9000 (after docker compose up)"

Write-Host "`nNext steps:"
Write-Host "  1. Start Docker Desktop (if not running)"
Write-Host "  2. Copy whisper-server folder to C:\whisper-server"
Write-Host "  3. Create .env file with HF_TOKEN"
Write-Host "  4. Run: docker compose build && docker compose up -d"
Write-Host ""
