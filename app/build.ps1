$ErrorActionPreference = 'Stop'

$source = $PSScriptRoot
$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
if (-not (Test-Path -LiteralPath (Join-Path $framework 'csc.exe'))) {
    $framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319'
}

$compiler = Join-Path $framework 'csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) {
    throw '.NET Framework 4.x C# compiler was not found.'
}

$outputDirectory = Join-Path $source 'bin'
$null = New-Item -ItemType Directory -Path $outputDirectory -Force
$output = Join-Path $outputDirectory 'VoiceMystery.exe'
$references = @(
    'WPF\WindowsBase.dll', 'WPF\PresentationCore.dll', 'WPF\PresentationFramework.dll',
    'System.Xaml.dll', 'System.Web.Extensions.dll', 'System.Runtime.Serialization.dll', 'System.Xml.Linq.dll'
) | ForEach-Object { '/reference:' + (Join-Path $framework $_) }
$sources = @('Program.cs', 'MainWindow.cs', 'SessionClient.cs', 'AudioSettings.cs', 'WaveRecording.cs', 'HandsFreeCapture.cs', 'ReplyPlayback.cs') | ForEach-Object { Join-Path $source $_ }

& $compiler /nologo /target:winexe /langversion:5 /codepage:65001 "/out:$output" @references @sources
if ($LASTEXITCODE -ne 0) {
    throw "WPF build failed (exit code $LASTEXITCODE)."
}
Write-Output $output
