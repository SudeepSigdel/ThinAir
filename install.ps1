# Try Thinair on this Windows computer. Needs Docker Desktop, running.
#
#   irm https://raw.githubusercontent.com/SudeepSigdel/ThinAir/main/install.ps1 | iex
#
# Puts everything in %USERPROFILE%\thinair, creates your login token, starts Thinair on
# http://localhost:8080 (this computer only) and opens it signed in. Run it again to upgrade.
# Settings (environment variables, all optional): THINAIR_DIR, THINAIR_PORT, THINAIR_VERSION,
# THINAIR_IMAGE, THINAIR_NO_BROWSER=1.
#
# For a server, or to reach it from your phone, see the README.

function Install-Thinair {
    $ErrorActionPreference = 'Stop'
    $repo = 'https://raw.githubusercontent.com/SudeepSigdel/ThinAir'
    $dir = if ($env:THINAIR_DIR) { $env:THINAIR_DIR } else { Join-Path $env:USERPROFILE 'thinair' }
    $utf8 = New-Object System.Text.UTF8Encoding($false)

    function Say($text) { Write-Host $text }
    function Invoke-Docker($arguments) {
        # Through cmd: Windows PowerShell turns a program's stderr into errors.
        $out = cmd /c "docker $arguments 2>&1"
        return @{ Ok = ($LASTEXITCODE -eq 0); Text = ($out -join "`n") }
    }

    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'Docker is not installed. Install Docker Desktop (https://docs.docker.com/desktop/), start it, and run this again.'
    }
    $info = Invoke-Docker 'info --format "{{.OSType}} {{.MemTotal}}"'
    if (-not $info.Ok) { throw 'Docker is installed but not running. Start Docker Desktop, wait for it to say it is running, and run this again.' }
    $os, $memory = ($info.Text -split "`n")[-1] -split ' '
    if ($os -ne 'linux') { throw 'Docker is set to Windows containers. Switch Docker Desktop to Linux containers and run this again.' }
    if (-not (Invoke-Docker 'compose version').Ok) { throw 'The Docker Compose plugin is missing. Update Docker Desktop.' }

    New-Item -ItemType Directory -Force $dir | Out-Null
    $free = [math]::Floor((Get-PSDrive (Get-Item $dir).PSDrive.Name).Free / 1GB)
    if ($free -lt 3) { Say "Warning: only $free GB of disk is free. Free some space if a job fails with 'no space left on device'." }

    # The compose file of the release that matches the image (main can be ahead of it).
    $compose = Join-Path $dir 'docker-compose.yml'
    if ($env:THINAIR_COMPOSE_FILE) {
        Copy-Item $env:THINAIR_COMPOSE_FILE $compose -Force   # offline installs and tests
    }
    else {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $ref = 'main'
        $version = $env:THINAIR_VERSION
        if ($version -match '^\d+\.\d+\.\d+$') { $ref = "v$version" }
        elseif (-not $version -or $version -eq 'latest') {
            try {
                $response = Invoke-WebRequest -UseBasicParsing 'https://github.com/SudeepSigdel/ThinAir/releases/latest'
                $last = ($response.BaseResponse.ResponseUri.AbsolutePath -split '/')[-1]
                if ($last -match '^v\d+\.\d+\.\d+$') { $ref = $last }
            }
            catch { }
        }
        Invoke-WebRequest -UseBasicParsing "$repo/$ref/docker-compose.yml" -OutFile $compose
    }

    $envFile = Join-Path $dir '.env'
    $lines = @()
    if (Test-Path $envFile) { $lines = @([IO.File]::ReadAllLines($envFile)) }
    function Set-Setting($key, $value) {
        $script:kept = @($script:kept | Where-Object { $_ -notmatch "^$key=" }) + "$key=$value"
    }
    $script:kept = $lines
    $first = -not ($lines -match '^THINAIR_ADMIN_TOKEN=.')
    if ($first) {
        $bytes = New-Object byte[] 32
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $token = 'thinair_' + [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
        Set-Setting 'THINAIR_ADMIN_TOKEN' $token
        Set-Setting 'THINAIR_BIND' '127.0.0.1'
        Set-Setting 'THINAIR_PORT' '8080'
        if ($free -lt 10) {
            Set-Setting 'THINAIR_AGENT_TOOLS' 'slim'
            Say "Only $free GB free: agents will use the small image (THINAIR_AGENT_TOOLS=slim in .env)."
        }
    }
    if ($env:THINAIR_PORT) { Set-Setting 'THINAIR_PORT' $env:THINAIR_PORT }
    [IO.File]::WriteAllLines($envFile, [string[]]$script:kept, $utf8)
    $port = (($script:kept -match '^THINAIR_PORT=') -replace '^THINAIR_PORT=', '' | Select-Object -Last 1)
    if (-not $port) { $port = '8080' }

    Push-Location $dir
    try {
        Say 'Downloading the images (first time: about 100 MB)...'
        if (-not (Invoke-Docker 'compose pull').Ok) { Say 'Could not download updates; using what is already on this computer.' }
        Say 'Starting Thinair...'
        $up = Invoke-Docker 'compose up -d --no-build --remove-orphans'
        $published = (Invoke-Docker 'compose port thinair 8080').Text
        if ($up.Ok -and ($published -notmatch ':[1-9]\d*')) { $up = Invoke-Docker 'compose up -d --no-build --force-recreate thinair' }
        if (-not $up.Ok) {
            if ($up.Text -match 'port is already allocated|address already in use|ports are not available') {
                throw "Port $port is already used by another program. Run `$env:THINAIR_PORT = '8081' and then this again."
            }
            throw "Docker could not start Thinair:`n$($up.Text)"
        }
        $healthy = $false
        foreach ($i in 1..45) {
            if ((Invoke-Docker 'compose exec -T thinair python -c "import urllib.request as u; u.urlopen(''http://127.0.0.1:8080/healthz'')"').Ok) { $healthy = $true; break }
            Start-Sleep -Seconds 2
        }
        if (-not $healthy) { throw "Thinair did not come up. See: cd $dir; docker compose logs thinair" }

        # In the background, so the first task doesn't have to wait for them.
        Invoke-Docker 'compose exec -d thinair thinair images' | Out-Null

        $url = "http://localhost:$port"
        $link = $null
        $qr = Invoke-Docker "compose exec -T thinair thinair qr --url $url"
        if ($qr.Text -match '(?m)^Or open: (\S+)') { $link = $Matches[1] }
    }
    finally { Pop-Location }

    Say ''
    Say "Thinair is running at $url (only this computer can reach it)."
    if ($link) { Say "Sign in (works once, for 10 minutes):  $link" }
    Say "Your token, for later: THINAIR_ADMIN_TOKEN in $envFile"
    Say 'It works while this computer is awake and Docker Desktop is running.'
    Say "Stop it:   cd $dir; docker compose stop"
    if (-not $env:THINAIR_NO_BROWSER) { Start-Process $(if ($link) { $link } else { $url }) }
}

Install-Thinair
