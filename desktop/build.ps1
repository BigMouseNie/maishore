$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$dir = Join-Path $root '.local\build'
New-Item -ItemType Directory -Force $dir | Out-Null
$zip = Join-Path $dir 'sdk.zip'
$version = '1.0.2903.40'
if (!(Test-Path -LiteralPath $zip)) {
    Invoke-WebRequest -UseBasicParsing "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg" -OutFile $zip
}
if ((Get-FileHash -LiteralPath $zip).Hash -ne 'EF128016DD1E51C59178C827ED5B8AA3322C57AFA8675D930F8109505542AD74') {
    throw 'WebView2 SDK checksum mismatch'
}
Expand-Archive -LiteralPath $zip -DestinationPath $dir -Force
Add-Type -AssemblyName System.Drawing
$picture = [Drawing.Image]::FromFile("$root\web\avatar.jpg")
# PNG entries preserve the avatar's full colour at each Windows display scale.
$sizes = @(16, 24, 32, 48, 64, 128, 256)
$writer = [IO.BinaryWriter]::new([IO.File]::Create("$dir\app.ico"))
try {
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]$sizes.Count)
    $offset = 6 + 16 * $sizes.Count
    foreach ($size in $sizes) {
        $bitmap = [Drawing.Bitmap]::new($picture, $size, $size)
        $png = [IO.MemoryStream]::new()
        try {
            $bitmap.Save($png, [Drawing.Imaging.ImageFormat]::Png)
            $writer.Write([byte]($size % 256))
            $writer.Write([byte]($size % 256))
            $writer.Write([uint16]0)
            $writer.Write([uint16]1)
            $writer.Write([uint16]32)
            $writer.Write([uint32]$png.Length)
            $writer.Write([uint32]$offset)
            $pos = $writer.BaseStream.Position
            $writer.BaseStream.Position = $offset
            $writer.Write($png.ToArray())
            $offset += $png.Length
            $writer.BaseStream.Position = $pos
        } finally { $bitmap.Dispose(); $png.Dispose() }
    }
} finally { $writer.Dispose(); $picture.Dispose() }

$compiler = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$core = "$dir\lib\net462\Microsoft.Web.WebView2.Core.dll"
$forms = "$dir\lib\net462\Microsoft.Web.WebView2.WinForms.dll"
$output = Join-Path $dir 'MaiShore.exe'
& $compiler /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 "/out:$output" "/win32icon:$dir\app.ico" "/resource:$dir\app.ico" "/reference:$core" "/reference:$forms" "/resource:$core" "/resource:$forms" "/resource:$dir\build\native\x64\WebView2Loader.dll" "/resource:$dir\LICENSE.txt" "/resource:$dir\NOTICE.txt" "/resource:$PSScriptRoot\room.html" "$PSScriptRoot\Client.cs"
if ($LASTEXITCODE) { throw 'Client build failed' }
$target = Join-Path $root 'MaiShore.exe'
Copy-Item -LiteralPath $output -Destination $target -Force
if (-not ('MaiShoreShell' -as [type])) {
    Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class MaiShoreShell { [DllImport("shell32.dll", CharSet=CharSet.Unicode)] public static extern void SHChangeNotify(int ev, uint flags, string path, IntPtr other); }'
}
[MaiShoreShell]::SHChangeNotify(0x2000, 5, $target, [IntPtr]::Zero)
Write-Host "Ready: $target"
