# Windows PowerShell 5.1+ and PowerShell 7. Keep the interactive TUI out of the log.
param([switch]$Local, [switch]$NoLaunch)
& {
    $ErrorActionPreference = 'Stop'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $root = Join-Path $env:LOCALAPPDATA 'SawStream'
    New-Item -ItemType Directory -Force -Path $root | Out-Null
    $log = Join-Path $root 'setup.log'
    $temp = Join-Path $root ([guid]::NewGuid().ToString())
    New-Item -ItemType Directory -Path $temp | Out-Null
    try {
        Start-Transcript -Path $log -Force | Out-Null
        try {
            $python = $null
            $candidates = @()
            foreach ($ver in '313','312','314','311','310') {
                $candidates += "$env:LOCALAPPDATA\Programs\Python\Python$ver\python.exe"
                $candidates += "$env:ProgramFiles\Python$ver\python.exe"
            }
            $candidates += @(Get-Command python.exe -All -ErrorAction SilentlyContinue |
                Where-Object { $_.Source -notlike '*\WindowsApps\*' } | ForEach-Object { $_.Source })
            foreach ($exe in $candidates) {
                if (Test-Path -LiteralPath $exe -PathType Leaf) {
                    try {
                        & $exe -I -c 'import ensurepip,struct,sys,venv; sys.exit(not ((3,10)<=sys.version_info<(3,15) and struct.calcsize(chr(80))==8))'
                        if ($LASTEXITCODE -eq 0) { $python = $exe; break }
                    } catch { continue }
                }
            }
            if (-not $python) {
                Write-Host 'Installing 64-bit Python for this user...'
                $setup = Join-Path $temp 'python.exe'
                Invoke-WebRequest -UseBasicParsing 'https://www.python.org/ftp/python/3.13.9/python-3.13.9-amd64.exe' -OutFile $setup
                $sig = Get-AuthenticodeSignature $setup
                if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
                    throw 'Python installer signature verification failed.'
                }
                $job = Start-Process -FilePath $setup -ArgumentList '/quiet InstallAllUsers=0 Include_launcher=0 Include_test=0 Include_pip=1' -PassThru -Wait
                if ($job.ExitCode -notin 0,3010) { throw "Python setup failed ($($job.ExitCode))." }
                $python = "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe"
            }
            Write-Host "Using $python"
            if ($Local) {
                & $python -I "$PSScriptRoot\install.py" --local --repair
            } else {
                $scriptPath = Join-Path $temp 'install.py'
                Invoke-WebRequest -UseBasicParsing 'https://raw.githubusercontent.com/5ivesaw/SawStream/main/install.py' -OutFile $scriptPath
                & $python -I $scriptPath --repair
            }
            if ($LASTEXITCODE -ne 0) { throw "SawStream installation failed ($LASTEXITCODE)." }
        } finally {
            Stop-Transcript | Out-Null
        }
    } catch {
        Write-Host "Setup failed. See $log" -ForegroundColor Red
        throw
    } finally {
        Remove-Item -LiteralPath $temp -Force -Recurse -ErrorAction SilentlyContinue
    }
    if (-not $NoLaunch) {
        $env:Path = "$root\bin;$env:Path"
        & "$root\venv\Scripts\python.exe" -I -m sawstream
        if ($LASTEXITCODE -ne 0) { throw "SawStream exited with code $LASTEXITCODE. Setup log at $log" }
    }
}
