param(
    [ValidateSet('Test', 'Install')][string]$Mode = 'Test',
    [switch]$ReadOptions
)

$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$root = Split-Path -Parent $PSScriptRoot
$settingsPath = if ($env:HIGHLIGHT_SETTINGS_FILE) {
    [IO.Path]::GetFullPath($env:HIGHLIGHT_SETTINGS_FILE)
} else { Join-Path $root '.gui_settings.json' }
$basePython = Join-Path $root 'runtime/python/python.exe'
$python = Join-Path $root '.venv-gpu/Scripts/python.exe'
$modelRoot = Join-Path $root 'models'
$cache = Join-Path $modelRoot 'cache'
$pythonUrl = 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe'
$ffmpegUrl = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip'

function Read-Settings {
    if (Test-Path -LiteralPath $settingsPath -PathType Leaf) {
        return (Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json)
    }
    return [pscustomobject]@{}
}

$options = if ($ReadOptions) { [Console]::In.ReadToEnd() | ConvertFrom-Json } else { Read-Settings }
function Option($Key, $Default) {
    $value = $options.PSObject.Properties[$Key]
    if ($null -ne $value -and $null -ne $value.Value) { return $value.Value }
    return $Default
}

$device = Option 'device' 'cuda'
$backend = Option 'asr_backend' 'whisper'
if ($device -notin @('cpu', 'cuda') -or $backend -notin @('whisper', 'paraformer')) {
    throw 'Invalid device or speech recognizer in the settings.'
}
$videoType = Option 'video_type' 'game'
$p2 = [bool](Option 'p2' $true)
$p3 = [bool](Option 'p3' $true)
$models = [ordered]@{}
if ($p2) { $models.vlm_model = Option 'vlm_model' './Qwen2.5-VL-7B-Instruct' }
if ($p3) {
    if ($backend -eq 'paraformer') {
        $models.paraformer_model = Option 'paraformer_model' './sherpa-onnx-paraformer-zh-small-2024-03-09'
        $models.fa_model = Option 'fa_model' './funasr-fa-zh'
    } else { $models.asr_model = Option 'asr_model' './faster-whisper-medium' }
    if ($videoType -eq 'game') { $models.ast_model = Option 'ast_model' './ast' }
    if (Option "player_voice_$videoType" ($videoType -eq 'game')) {
        $models.player_voice_model = Option 'player_voice_model' './wavlm-base-plus-sv'
    }
    if (Option 'aec_enabled' $true) { $models.aec_library = Option 'aec_library' './speexdsp/libspeexdsp-1.dll' }
}
$payload = [ordered]@{
    models = $models
    demucs = if ($p3 -and ($videoType -eq 'vlog' -or (Option 'mixed' $false) -or (Option 'voice_sep' $true))) {
        Option 'demucs_model' 'htdemucs'
    } else { '' }
    device = $device
    quant = $p2 -and (Option 'vlm_4bit' $true)
    backend = if ($p3) { $backend } else { '' }
} | ConvertTo-Json -Compress -Depth 6

$manifests = @('requirements-gpu.txt', 'requirements-jianying.txt')
if ($p3 -and $backend -eq 'paraformer') { $manifests += 'requirements-paraformer.txt' }
$torchIndex = if ($device -eq 'cuda') { 'cu128' } else { 'cpu' }
$commands = @(@{
    Label = 'PyTorch'
    Args = @('-m', 'pip', 'install', 'torch==2.8.0', 'torchvision==0.23.0', 'torchaudio==2.8.0',
             '--index-url', "https://download.pytorch.org/whl/$torchIndex")
})
foreach ($manifest in $manifests) {
    $commands += @{ Label = $manifest; Args = @('-m', 'pip', 'install', '-r', (Join-Path $root $manifest)) }
}

function Test-Manifests {
    foreach ($name in @('requirements-gpu.txt', 'requirements-jianying.txt', 'requirements-paraformer.txt', 'requirements-lock-gpu.txt')) {
        $count = 0
        $lineNumber = 0
        foreach ($raw in Get-Content -LiteralPath (Join-Path $root $name) -Encoding UTF8) {
            $lineNumber++
            $line = ($raw -replace '\s+#.*$', '').Trim()
            if (!$line -or $line.StartsWith('#')) { continue }
            # Validate the requirement forms used by these checked-in manifests.
            if ($line -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]*(?:\[[A-Za-z0-9_.,-]+\])?(?:\s*@\s*(?:git\+)?https://[^\s]+|\s*(?:(?:===|==|!=|~=|<=|>=|<|>)\s*[A-Za-z0-9_.+*-]+)(?:\s*,\s*(?:===|==|!=|~=|<=|>=|<|>)\s*[A-Za-z0-9_.+*-]+)*)?$') {
                throw "${name}:${lineNumber}: invalid dependency declaration: $line"
            }
            $count++
        }
        if (!$count) { throw "$name contains no dependencies." }
        Write-Host "[OK] $name ($count dependencies)"
    }
}

function Find-MediaTools {
    $configured = [string](Option 'ffmpeg_dir' '')
    if ($configured) {
        $configured = [Environment]::ExpandEnvironmentVariables($configured)
        if (![IO.Path]::IsPathRooted($configured)) { $configured = Join-Path $root $configured }
    }
    foreach ($folder in @($configured, (Join-Path $root 'runtime/ffmpeg/bin'))) {
        if ($folder -and (Test-Path -LiteralPath (Join-Path $folder 'ffmpeg.exe') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $folder 'ffprobe.exe') -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $folder).Path
        }
    }
    $ffmpeg = Get-Command ffmpeg.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($ffmpeg) {
        $folder = Split-Path -Parent $ffmpeg.Source
        if (Test-Path -LiteralPath (Join-Path $folder 'ffprobe.exe') -PathType Leaf) { return $folder }
    }
}

function Invoke-Checked($File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $File $($Arguments -join ' ')" }
}

$tokens = $null
$parseErrors = $null
[void][Management.Automation.Language.Parser]::ParseFile($PSCommandPath, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors.Message -join '; ') }
Test-Manifests
if (!(Test-Path -LiteralPath (Join-Path $root 'pipeline/bootstrap_runtime.py') -PathType Leaf)) {
    throw 'Missing pipeline/bootstrap_runtime.py'
}
$ffmpegDir = Find-MediaTools
if ($Mode -eq 'Test') {
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
        if (!(Test-Path -LiteralPath $basePython -PathType Leaf)) {
            Write-Host "[MOCK] Download signed Python installer: $pythonUrl"
        }
        Write-Host "[MOCK] Create project virtual environment: $basePython -m venv $root/.venv-gpu"
    }
    if (!$ffmpegDir) { Write-Host "[MOCK] Download FFmpeg and verify its SHA256: $ffmpegUrl" }
    foreach ($command in $commands) { Write-Host "[MOCK] $python $($command.Args -join ' ')" }
    Write-Host "[MOCK] Prepare models and verify runtime: $payload"
    Write-Host "[MOCK] Publish verified settings after successful installation: $settingsPath"
    Write-Host '[OK] Offline validation passed. No programs were downloaded or installed. Settings were untouched.'
    exit 0
}

if ($env:OS -ne 'Windows_NT' -or $env:PROCESSOR_ARCHITECTURE -notin @('AMD64', 'ARM64')) {
    throw 'The bundled environment installer requires Windows x64 or an x64-compatible Windows system.'
}
$sha256 = [Security.Cryptography.SHA256]::Create()
try { $rootHash = [BitConverter]::ToString($sha256.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))) }
finally { $sha256.Dispose() }
$installLock = [Threading.Mutex]::new($false, "Local\VideoEnvironment-$rootHash")
try {
    $hasLock = $installLock.WaitOne(0)
} catch [Threading.AbandonedMutexException] {
    $hasLock = $true
}
if (!$hasLock) {
    $installLock.Dispose()
    throw 'An environment installation is already running for this program directory.'
}
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUNBUFFERED = '1'
$env:HIGHLIGHT_MODEL_ROOT = $modelRoot
$env:HF_HOME = Join-Path $cache 'huggingface'
$env:HF_HUB_CACHE = Join-Path $env:HF_HOME 'hub'
$env:HUGGINGFACE_HUB_CACHE = $env:HF_HUB_CACHE
$env:TORCH_HOME = Join-Path $cache 'torch'
$env:MODELSCOPE_CACHE = Join-Path $cache 'modelscope'
$temp = Join-Path ([IO.Path]::GetTempPath()) ('video-runtime-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $temp | Out-Null
Push-Location -LiteralPath $root
try {
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
        if (!(Test-Path -LiteralPath $basePython -PathType Leaf)) {
            $installer = Join-Path $temp 'python-installer.exe'
            Write-Host "Downloading $pythonUrl"
            Invoke-WebRequest -Uri $pythonUrl -OutFile $installer -UseBasicParsing
            $signature = Get-AuthenticodeSignature -LiteralPath $installer
            if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
                throw 'The Python installer signature could not be verified.'
            }
            $pythonDir = Split-Path -Parent $basePython
            $result = Start-Process -FilePath $installer -ArgumentList @('/quiet', 'InstallAllUsers=0',
                "TargetDir=`"$pythonDir`"", 'Include_pip=1', 'Include_tcltk=1', 'Include_launcher=0',
                'Include_test=0', 'AssociateFiles=0', 'PrependPath=0', 'Shortcuts=0') -Wait -PassThru -WindowStyle Hidden
            if ($result.ExitCode -ne 0 -or !(Test-Path -LiteralPath $basePython -PathType Leaf)) {
                throw "Python installation failed ($($result.ExitCode))."
            }
        }
        Invoke-Checked $basePython @('-m', 'venv', (Split-Path -Parent (Split-Path -Parent $python)))
    }
    if (!$ffmpegDir) {
        $zip = Join-Path $temp 'ffmpeg.zip'
        Write-Host "Downloading $ffmpegUrl"
        $sha = (Invoke-WebRequest -Uri "$ffmpegUrl.sha256" -UseBasicParsing).Content
        Invoke-WebRequest -Uri $ffmpegUrl -OutFile $zip -UseBasicParsing
        $hash = [regex]::Match([string]$sha, '(?i)\b[a-f0-9]{64}\b').Value
        if (!$hash -or (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $hash) {
            throw 'FFmpeg SHA256 verification failed.'
        }
        $expanded = Join-Path $temp 'ffmpeg'
        Expand-Archive -LiteralPath $zip -DestinationPath $expanded
        $build = Get-ChildItem -LiteralPath $expanded -Directory | Where-Object {
            Test-Path -LiteralPath (Join-Path $_.FullName 'bin/ffprobe.exe')
        } | Select-Object -First 1
        if (!$build) { throw 'FFmpeg archive did not contain the expected executable files.' }
        $ffmpegDir = Join-Path $root 'runtime/ffmpeg/bin'
        New-Item -ItemType Directory -Path $ffmpegDir -Force | Out-Null
        foreach ($name in @('ffmpeg.exe', 'ffprobe.exe', 'ffplay.exe')) {
            $source = Join-Path $build.FullName "bin/$name"
            if (Test-Path -LiteralPath $source) { Copy-Item -LiteralPath $source -Destination $ffmpegDir -Force }
        }
    }
    $env:PATH = "$ffmpegDir;" + $env:PATH
    foreach ($command in $commands) {
        Write-Host "Installing $($command.Label)"
        Invoke-Checked $python $command.Args
    }
    $payload | & $python -m pipeline.bootstrap_runtime models
    if ($LASTEXITCODE -ne 0) { throw 'Model installation failed.' }
    $verified = $payload | & $python -m pipeline.bootstrap_runtime verify
    if ($LASTEXITCODE -ne 0) { throw 'Runtime verification failed.' }
    $verified = ($verified | Select-Object -Last 1) | ConvertFrom-Json

    $latest = Read-Settings
    $updates = [ordered]@{ py = $python; ffmpeg_dir = $ffmpegDir; model_root = $modelRoot; model_cache = $cache
                           device = $device; asr_backend = $backend }
    foreach ($entry in $verified.PSObject.Properties) { $updates[$entry.Name] = $entry.Value }
    foreach ($entry in $updates.GetEnumerator()) {
        $latest | Add-Member -NotePropertyName $entry.Key -NotePropertyValue $entry.Value -Force
    }
    $settingsDir = Split-Path -Parent $settingsPath
    New-Item -ItemType Directory -Path $settingsDir -Force | Out-Null
    $pending = Join-Path $settingsDir ('.video-runtime-' + [guid]::NewGuid() + '.json')
    [IO.File]::WriteAllText($pending, ($latest | ConvertTo-Json -Depth 24), [Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath $settingsPath -PathType Leaf) {
        [IO.File]::Replace($pending, $settingsPath, "$pending.bak")
        Remove-Item -LiteralPath "$pending.bak"
    } else { [IO.File]::Move($pending, $settingsPath) }
    Write-Host "[OK] Runtime verified and settings saved: $settingsPath"
}
finally {
    Pop-Location
    $installLock.ReleaseMutex()
    $installLock.Dispose()
    # Temporary installers are kept outside the program directory for diagnostics.
    if (Get-ChildItem -LiteralPath $temp -Force | Select-Object -First 1) {
        Write-Host "Temporary installer files: $temp"
    } else { Remove-Item -LiteralPath $temp }
}
