[CmdletBinding()]
param(
    [switch]$IncludeReaders,
    [switch]$IncludeRuntimeData
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path

function Stop-ProjectProcesses {
    param([string]$ProjectRoot)
    $names = @('GameArkive', 'GameArkive.Bridge', 'AnimeStudio.CLI')
    $running = @(Get-Process -Name $names -ErrorAction SilentlyContinue | Where-Object {
        $_.Path -and $_.Path.StartsWith($ProjectRoot + '\', [StringComparison]::OrdinalIgnoreCase)
    })
    foreach ($proc in $running) {
        Write-Host "停止占用进程: $($proc.ProcessName) (PID $($proc.Id))"
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($running.Count -gt 0) {
        Start-Sleep -Milliseconds 400
    }
}

function Remove-IfExists {
    param([string]$TargetPath)
    if (Test-Path -LiteralPath $TargetPath) {
        $path = (Resolve-Path -LiteralPath $TargetPath).Path
        if (-not $path.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw "清理路径超出项目目录: $path"
        }
        $item = Get-Item -LiteralPath $path -Force
        while ($item.FullName -ne $root) {
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "跳过链接目录: $($item.FullName)"
            }
            $item = $item.Parent
        }
        Remove-Item -LiteralPath $path -Recurse -Force
        Write-Host "已清理: $path"
    }
}

Stop-ProjectProcesses -ProjectRoot $root

# 清理编译缓存与临时构建目录
Remove-IfExists (Join-Path $root 'src\bridge\bin')
Remove-IfExists (Join-Path $root 'src\bridge\obj')
Remove-IfExists (Join-Path $root 'build')

# 只处理源码和测试目录，不遍历用户导出文件。
Remove-IfExists (Join-Path $root '__pycache__')
foreach ($dir in 'src', 'scripts', 'tools', 'tests') {
    $targetDir = Join-Path $root $dir
    if (Test-Path -LiteralPath $targetDir) {
        Get-ChildItem -LiteralPath $targetDir -Directory -Recurse -Filter '__pycache__' | ForEach-Object {
            Remove-IfExists $_.FullName
        }
    }
}

if ($IncludeReaders) {
    Remove-IfExists (Join-Path $root 'readers')
}

if ($IncludeRuntimeData) {
    # 保留用户配置、名称映射和导出文件。
    foreach ($dir in 'libraries', 'thumbs_sample', 'temp') {
        Remove-IfExists (Join-Path $root "data\$dir")
    }
}

Write-Host '清理完成。'
