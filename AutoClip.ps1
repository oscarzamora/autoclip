$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'The Python environment is missing. Follow the installation steps in README-YOUTUBE.md.'
}

$backend = Join-Path $PSScriptRoot 'backend'
$oldPythonPath = $env:PYTHONPATH
$oldPath = $env:PATH
$env:PYTHONPATH = if ($oldPythonPath) {
    "$backend$([IO.Path]::PathSeparator)$oldPythonPath"
} else {
    $backend
}
$wingetLinks = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links'
if (Test-Path -LiteralPath $wingetLinks -PathType Container) {
    $env:PATH = "$wingetLinks$([IO.Path]::PathSeparator)$env:PATH"
}

[string[]]$arguments = if ($args.Count -eq 0) { @('serve') } else { $args }
try {
    & $python -m autoclip.cli @arguments
    $result = $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $oldPythonPath
    $env:PATH = $oldPath
}
exit $result
