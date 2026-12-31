[CmdletBinding()]
param(
    [string]$ReaderZip = '',
    [string]$PackageStage = '',
    [string]$KernelVersion = '',
    [switch]$Offline
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path

$version = (Get-Content -LiteralPath (Join-Path $root 'src\core\VERSION') -Raw).Trim()
if ($KernelVersion) { $version = $KernelVersion }
if ($version -notmatch '^(0|[1-9][0-9]{0,4})(\.(0|[1-9][0-9]{0,4})){2}$' -or
    ($version.Split('.') | Where-Object { [int]$_ -gt 65534 })) { throw 'Invalid kernel version.' }
$deps = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'dependencies.json') -Raw | ConvertFrom-Json

function Assert-LocalDirectory([string]$Path, [switch]$CheckChildren) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $item = Get-Item -LiteralPath $Path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "构建目录异常或被重定向: $Path"
    }
    # Windows PowerShell 5.1 的递归删除不能依靠链接本身阻止越界。
    if ($CheckChildren -and (Get-ChildItem -LiteralPath $Path -Force -Recurse -Attributes ReparsePoint |
            Select-Object -First 1)) {
        throw "构建目录中存在重解析点: $Path"
    }
}

function Get-Dependency($Spec, [string]$LocalFile) {
    $archive = $LocalFile
    if (-not $archive) {
        $cache = Join-Path $root 'deps'
        New-Item -ItemType Directory -Path $cache -Force | Out-Null
        $archive = Join-Path $cache ([IO.Path]::GetFileName($Spec.url))
    }
    if (-not $LocalFile -and -not (Test-Path -LiteralPath $archive)) {
        if ($Offline) { throw "Offline build needs a local dependency: $archive" }
        Write-Host "正在准备构建依赖: $($Spec.url)"
        $part = "$archive.part"
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -Uri $Spec.url -OutFile $part -UseBasicParsing
        if ((Get-FileHash -LiteralPath $part -Algorithm $Spec.algorithm).Hash -ne $Spec.hash) {
            throw "下载文件校验失败: $part"
        }
        Move-Item -LiteralPath $part -Destination $archive
    } elseif ((Get-FileHash -LiteralPath $archive -Algorithm $Spec.algorithm).Hash -ne $Spec.hash) {
        throw "依赖校验失败，请检查文件与 scripts/dependencies.json: $archive"
    }
    return (Resolve-Path -LiteralPath $archive).Path
}

$readerArchive = Get-Dependency $deps.reader $ReaderZip
if ($PackageStage) {
    $PackageStage = (Resolve-Path -LiteralPath $PackageStage).Path
    Assert-LocalDirectory (Join-Path $root 'build')
    Assert-LocalDirectory $PackageStage
    if ((Split-Path -Parent $PackageStage) -ne (Join-Path $root 'build') -or
        (Get-ChildItem -LiteralPath $PackageStage -Force)) {
        throw '发布构建需要 build 下单独的空暂存目录。'
    }
    $runtimeArchive = Get-Dependency $deps.runtime
    $output = $PackageStage
} else {
    Assert-LocalDirectory (Join-Path $root 'build') -CheckChildren
    # 只清理本次使用的缓存，不停止其他窗口，也不删除并行的隔离构建。
    $cache = Join-Path $root 'build\dotnet-cache'
    Assert-LocalDirectory $cache -CheckChildren
    if (Test-Path -LiteralPath $cache) {
        if ((Resolve-Path -LiteralPath $cache).Path -ne $cache) { throw "缓存路径异常: $cache" }
        Remove-Item -LiteralPath $cache -Recurse -Force
    }
    $output = $root
}

# Git 只保留图标生成源码。首次构建时补齐桌面和网页图标。
if (-not (Test-Path -LiteralPath (Join-Path $root 'src\gui\assets\app.ico')) -or
    -not (Test-Path -LiteralPath (Join-Path $root 'src\gui\web\assets\favicon.ico'))) {
    python -B (Join-Path $PSScriptRoot 'generate_app_icon.py')
    if ($LASTEXITCODE -ne 0) { throw '生成图标失败。' }
}

$readerDir = Join-Path $output 'readers\AnimeStudio'
$cacheDir = Join-Path $output 'build\dotnet-cache'
$upstream = Join-Path $cacheDir 'upstream'
$readerBin = Join-Path $upstream 'bin'
$bridgeProject = Join-Path $root 'src\bridge\GameArkive.Bridge.csproj'

# 只替换此构建的输出，不清理同级的其他内核。
Assert-LocalDirectory (Split-Path -Parent $readerDir)
Assert-LocalDirectory $readerDir -CheckChildren
if (Test-Path -LiteralPath $readerDir) {
    $resolved = (Resolve-Path -LiteralPath $readerDir).Path
    if ($resolved -ne (Join-Path $root 'readers\AnimeStudio')) { throw "读取器路径异常: $resolved" }
    if (Get-Process -Name 'GameArkive.Bridge' -ErrorAction SilentlyContinue | Where-Object {
        $_.Path -and $_.Path.StartsWith($resolved + '\', [StringComparison]::OrdinalIgnoreCase)
    }) { throw '开发版读取器正在运行，请关闭后再构建。' }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
New-Item -ItemType Directory -Path $upstream -Force | Out-Null

Write-Host '正在解压 AnimeStudio 读取器...'
Expand-Archive -LiteralPath $readerArchive -DestinationPath $upstream -Force
if ($PackageStage) {
    Expand-Archive -LiteralPath $runtimeArchive -DestinationPath (Join-Path $output 'runtime')
}
if (-not (Test-Path -LiteralPath (Join-Path $readerBin 'AnimeStudio.dll'))) {
    throw '读取器压缩包目录结构异常，未找到 bin\AnimeStudio.dll。'
}

# 编译器响应文件也放入工程内的短路径。构建结束恢复调用方环境。
$buildEnv = @{
    TEMP = $cacheDir
    TMP = $cacheDir
    DOTNET_CLI_HOME = $cacheDir
    NUGET_PACKAGES = (Join-Path $cacheDir 'nuget')
    DOTNET_CLI_TELEMETRY_OPTOUT = '1'
    DOTNET_ADD_GLOBAL_TOOLS_TO_PATH = 'false'
    DOTNET_GENERATE_ASPNET_CERTIFICATE = 'false'
    DOTNET_NOLOGO = '1'
}
$previous = @{}
try {
    foreach ($key in $buildEnv.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $buildEnv[$key], 'Process')
    }
    # 仅从已校验的上游归档取构建工具，不能让 MSBuild 把它探测为运行依赖。
    $cecil = Join-Path $cacheDir 'Mono.Cecil.dll'
    Move-Item -LiteralPath (Join-Path $readerBin 'Mono.Cecil.dll') -Destination $cecil
    Get-ChildItem -LiteralPath $readerBin -File -Filter 'Mono.Cecil.*.dll' | Remove-Item -Force
    Remove-Item -LiteralPath (Join-Path $readerBin 'CNKeys.json') -Force
    $policy = Join-Path $cacheDir 'policy'
    dotnet build $bridgeProject -c Release --nologo -v:minimal --disable-build-servers `
        --artifacts-path (Join-Path $cacheDir 'policy-artifacts') -o $policy `
        -p:BuildReaderPolicy=true "-p:CecilPath=$cecil"
    if ($LASTEXITCODE -ne 0) { throw '读取器构建工具编译失败。' }

    Write-Host '正在编译 GameArkive.Bridge...'
    dotnet publish $bridgeProject -c Release --no-self-contained -o $readerBin `
        --artifacts-path (Join-Path $cacheDir 'artifacts') "-p:Version=$version" `
        --nologo -v:minimal -clp:Summary "-p:ReaderBin=$readerBin" -p:DebugType=None -p:DebugSymbols=false --disable-build-servers
    if ($LASTEXITCODE -ne 0) {
        throw "Bridge 编译失败，退出码: $LASTEXITCODE"
    }
    dotnet (Join-Path $policy 'ReaderPolicy.dll') $readerBin
    if ($LASTEXITCODE -ne 0) { throw '读取器写入策略应用失败。' }

    # 开发版和便携版使用同一份运行文件白名单；只对应用策略后的最终字节计算摘要。
    python -B (Join-Path $PSScriptRoot 'build_portable.py') --assemble-reader $upstream $readerDir --kernel-version $version
    if ($LASTEXITCODE -ne 0) { throw '读取器清单生成或验证失败。' }
}
finally {
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previous[$key], 'Process')
    }
    if (-not $PackageStage -and (Test-Path -LiteralPath $cacheDir)) {
        Assert-LocalDirectory (Join-Path $root 'build')
        Assert-LocalDirectory $cacheDir -CheckChildren
        $resolved = (Resolve-Path -LiteralPath $cacheDir).Path
        if ($resolved -ne (Join-Path $root 'build\dotnet-cache')) { throw "缓存路径异常: $resolved" }
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}

$bridgeExe = Join-Path $readerDir 'bin\GameArkive.Bridge.exe'
if (-not (Test-Path -LiteralPath $bridgeExe)) {
    throw "未生成目标可执行文件: $bridgeExe"
}

Write-Host "Bridge 编译完成: $bridgeExe"
