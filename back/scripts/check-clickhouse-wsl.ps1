<#
Teste la connectivite Windows -> ClickHouse (WSL2) sans exposer de credentials.

Procedure :
 1. Resout l'IP WSL si CH_HOST est vide ou vaut 'localhost'.
 2. Lit CH_USER / CH_PASSWORD depuis .env (le mot de passe n'est jamais affiche).
 3. TCP ping sur CH_PORT (8123 HTTP par defaut).
 4. Appel HTTP GET /ping (non authentifie) : doit renvoyer "Ok.".
 5. Appel HTTP GET /?query=SELECT+version() avec Basic Auth pour la version serveur.

Usage :
    .\scripts\check-clickhouse-wsl.ps1
    .\scripts\check-clickhouse-wsl.ps1 -ChHost 172.21.1.42 -Port 8123
#>
param(
    [string]$ChHost = "",
    [int]$Port = 0,
    [string]$EnvPath = "$PSScriptRoot\..\.env"
)

$ErrorActionPreference = "Stop"

function Get-EnvValue($path, $key) {
    if (-not (Test-Path $path)) { return $null }
    $pattern = "^\s*" + [regex]::Escape($key) + "\s*="
    $line = Select-String -Path $path -Pattern $pattern -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $line) { return $null }
    $val = ($line.Line -split '=', 2)[1]
    # Enlever un commentaire inline eventuel (sauf s'il est entre guillemets)
    if ($val -match '^\s*(.*?)\s+#') { $val = $Matches[1] }
    return $val.Trim()
}

function New-BasicAuthHeader($user, $password) {
    if (-not $user) { return $null }
    $pair = "{0}:{1}" -f $user, $password
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($pair)
    $b64 = [Convert]::ToBase64String($bytes)
    return @{ Authorization = "Basic $b64" }
}

if (-not $ChHost) { $ChHost = Get-EnvValue $EnvPath "CH_HOST" }
if (-not $Port) {
    $portStr = Get-EnvValue $EnvPath "CH_PORT"
    if ($portStr) { $Port = [int]$portStr } else { $Port = 8123 }
}

$chUser = Get-EnvValue $EnvPath "CH_USER"
if (-not $chUser) { $chUser = "default" }
$chPassword = Get-EnvValue $EnvPath "CH_PASSWORD"
if ($null -eq $chPassword) { $chPassword = "" }

if (-not $ChHost -or $ChHost -eq "localhost") {
    Write-Host "CH_HOST vide ou 'localhost' - tentative via l'IP WSL..." -ForegroundColor Yellow
    try {
        $raw = wsl.exe hostname -I 2>$null
        $ChHost = ($raw -split '\s+' | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' } | Select-Object -First 1)
    } catch {}
    if (-not $ChHost) {
        Write-Host "Impossible de resoudre une IP WSL. Lancez .\scripts\get-wsl-ip.ps1" -ForegroundColor Red
        exit 1
    }
}

$target = "{0}:{1}" -f $ChHost, $Port
$maskedPwd = if ($chPassword) { "(defini, {0} caracteres)" -f $chPassword.Length } else { "(vide)" }
Write-Host "Cible : $target" -ForegroundColor Cyan
Write-Host "Utilisateur CH : $chUser" -ForegroundColor Cyan
Write-Host "Mot de passe CH : $maskedPwd" -ForegroundColor Cyan
Write-Host ""

# 1. TCP ping
Write-Host "[1/3] Test TCP..." -NoNewline
$tcp = Test-NetConnection -ComputerName $ChHost -Port $Port -InformationLevel Quiet -WarningAction SilentlyContinue
if ($tcp) {
    Write-Host " OK" -ForegroundColor Green
} else {
    Write-Host " ECHEC" -ForegroundColor Red
    Write-Host "  Diagnostic :" -ForegroundColor Yellow
    Write-Host "   - ClickHouse ne tourne peut-etre pas : wsl -- sudo service clickhouse-server status"
    Write-Host "   - Pas en ecoute sur 0.0.0.0 : verifier /etc/clickhouse-server/config.d/listen.xml"
    Write-Host "   - Pare-feu Windows : autoriser les connexions sortantes vers WSL"
    exit 1
}

# 2. HTTP ping (sans auth)
Write-Host "[2/3] HTTP /ping..." -NoNewline
$pingUrl = "http://{0}:{1}/ping" -f $ChHost, $Port
try {
    $r = Invoke-WebRequest -Uri $pingUrl -UseBasicParsing -TimeoutSec 5
    if ($r.Content -match 'Ok') {
        Write-Host (" OK ({0})" -f $r.Content.Trim()) -ForegroundColor Green
    } else {
        Write-Host (" REPONSE INATTENDUE : {0}" -f $r.Content) -ForegroundColor Yellow
    }
} catch {
    Write-Host (" ECHEC : {0}" -f $_.Exception.Message) -ForegroundColor Red
    exit 1
}

# 3. Version (avec Basic Auth)
Write-Host "[3/3] SELECT version... " -NoNewline
$versionUrl = "http://{0}:{1}/?query=SELECT+version{2}" -f $ChHost, $Port, '()'
$headers = New-BasicAuthHeader $chUser $chPassword
try {
    if ($headers) {
        $r = Invoke-WebRequest -Uri $versionUrl -UseBasicParsing -TimeoutSec 5 -Headers $headers
    } else {
        $r = Invoke-WebRequest -Uri $versionUrl -UseBasicParsing -TimeoutSec 5
    }
    Write-Host "OK" -ForegroundColor Green
    Write-Host ""
    Write-Host ("Version ClickHouse : {0}" -f $r.Content.Trim()) -ForegroundColor Cyan
} catch {
    $msg = $_.Exception.Message
    Write-Host ("ECHEC : {0}" -f $msg) -ForegroundColor Red
    if ($msg -match '401') {
        Write-Host "  -> Authentification refusee. Verifiez CH_USER / CH_PASSWORD dans .env." -ForegroundColor Yellow
    }
    exit 1
}

Write-Host ""
Write-Host "Chaine Windows -> WSL2 -> ClickHouse VALIDEE." -ForegroundColor Green
Write-Host ""
Write-Host "Pour activer le mode HTTP cote application :" -ForegroundColor Cyan
Write-Host "    dans .env, remplacer CH_MODE=dryrun par CH_MODE=http"
Write-Host "    puis relancer Streamlit."
