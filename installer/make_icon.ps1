# Draws the OpenBooks app icon (a blue rounded square with an open book) and
# writes installer\openbooks.ico with 16-256 px sizes. Run by build_installer.bat.
Add-Type -AssemblyName System.Drawing
$out = Join-Path $PSScriptRoot "openbooks.ico"
$sizes = 16, 24, 32, 48, 64, 128, 256
$pngs = @()

foreach ($s in $sizes) {
    $bmp = New-Object System.Drawing.Bitmap $s, $s
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'
    $g.Clear([System.Drawing.Color]::Transparent)

    $r = [single]($s * 0.22)
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $w = [single]($s - 1)
    $path.AddArc(0, 0, $r, $r, 180, 90); $path.AddArc($w - $r, 0, $r, $r, 270, 90)
    $path.AddArc($w - $r, $w - $r, $r, $r, 0, 90); $path.AddArc(0, $w - $r, $r, $r, 90, 90)
    $path.CloseFigure()
    $g.FillPath((New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(37, 99, 235))), $path)

    # Open book: two pages meeting at a spine
    $white = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::White)
    $m = $s * 0.18; $top = $s * 0.28; $bot = $s * 0.76; $mid = $s / 2; $dip = $s * 0.05
    $left = [System.Drawing.PointF[]]@(
        (New-Object System.Drawing.PointF $m, $top), (New-Object System.Drawing.PointF ($mid - $s*0.02), ($top + $dip)),
        (New-Object System.Drawing.PointF ($mid - $s*0.02), ($bot + $dip)), (New-Object System.Drawing.PointF $m, $bot))
    $right = [System.Drawing.PointF[]]@(
        (New-Object System.Drawing.PointF ($s - $m), $top), (New-Object System.Drawing.PointF ($mid + $s*0.02), ($top + $dip)),
        (New-Object System.Drawing.PointF ($mid + $s*0.02), ($bot + $dip)), (New-Object System.Drawing.PointF ($s - $m), $bot))
    $g.FillPolygon($white, $left); $g.FillPolygon($white, $right)

    if ($s -ge 32) {
        $pen = New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(147, 180, 245)), ([single][Math]::Max(1, $s * 0.025))
        foreach ($i in 1..3) {
            $y = $top + ($bot - $top) * $i / 4.5
            $g.DrawLine($pen, [single]($m + $s*0.06), [single]$y, [single]($mid - $s*0.08), [single]($y + $dip*0.6))
            $g.DrawLine($pen, [single]($mid + $s*0.08), [single]($y + $dip*0.6), [single]($s - $m - $s*0.06), [single]$y)
        }
    }
    $g.Dispose()
    $ms = New-Object System.IO.MemoryStream
    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
    $pngs += , $ms.ToArray()
}

# ICO container holding PNG-compressed images
$fs = [System.IO.File]::Create($out); $bw = New-Object System.IO.BinaryWriter $fs
$bw.Write([uint16]0); $bw.Write([uint16]1); $bw.Write([uint16]$sizes.Count)
$offset = 6 + 16 * $sizes.Count
for ($i = 0; $i -lt $sizes.Count; $i++) {
    $d = if ($sizes[$i] -ge 256) { 0 } else { $sizes[$i] }
    $bw.Write([byte]$d); $bw.Write([byte]$d); $bw.Write([byte]0); $bw.Write([byte]0)
    $bw.Write([uint16]1); $bw.Write([uint16]32); $bw.Write([uint32]$pngs[$i].Length); $bw.Write([uint32]$offset)
    $offset += $pngs[$i].Length
}
foreach ($p in $pngs) { $bw.Write($p) }
$bw.Close()
Write-Host "Wrote $out"
