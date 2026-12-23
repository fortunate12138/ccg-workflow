$installer = Join-Path $PSScriptRoot 'install.py'
foreach ($command in 'py', 'python3', 'python') {
    if (Get-Command $command -CommandType Application -ErrorAction SilentlyContinue) {
        if ($command -eq 'py') {
            & $command -3 $installer @args
        } else {
            & $command $installer @args
        }
        exit $LASTEXITCODE
    }
}
Write-Error 'Python 3.9 or later is required.'
exit 1
