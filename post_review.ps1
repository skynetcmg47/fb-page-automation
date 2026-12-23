param(
    [Parameter(Mandatory = $true)][string]$ImagePath,
    [Parameter(Mandatory = $true)][string]$RectanglesJson
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$bitmap = [System.Drawing.Bitmap]::new($ImagePath)
try {
    $rectangles = ConvertFrom-Json $RectanglesJson
    if ($rectangles.Count -ne 4) { throw 'Expected four review indicators.' }
    for ($index = 0; $index -lt 4; $index++) {
        $rectangle = $rectangles[$index]
        if ($rectangle.Count -ne 4) { throw 'Invalid review bounds.' }
        $left, $top, $right, $bottom = $rectangle
        $width = $right - $left
        $height = $bottom - $top
        if ($left -lt 0 -or $top -lt 0 -or $right -gt $bitmap.Width -or
            $bottom -gt $bitmap.Height -or $width -lt 24 -or $width -gt 180 -or
            [Math]::Abs($width - $height) -gt 3) { throw 'Unsupported indicator bounds.' }
        $white = 0
        $blue = 0
        $total = 0
        for ($positionX = [int]($left + $width * 0.3); $positionX -lt $left + $width * 0.7; $positionX++) {
            for ($positionY = [int]($top + $height * 0.3); $positionY -lt $top + $height * 0.7; $positionY++) {
                $color = $bitmap.GetPixel($positionX, $positionY)
                if ($color.R -ge 245 -and $color.G -ge 245 -and $color.B -ge 245) { $white++ }
                if ($color.R -lt 70 -and $color.G -ge 80 -and $color.G -le 180 -and
                    $color.B -ge 120 -and $color.B -gt $color.G) { $blue++ }
                $total++
            }
        }
        $gray = 0
        for ($positionX = $left; $positionX -lt $right; $positionX++) {
            for ($positionY = $top; $positionY -lt $bottom; $positionY++) {
                $color = $bitmap.GetPixel($positionX, $positionY)
                if ($color.R -ge 150 -and $color.R -le 230 -and
                    [Math]::Abs([int]$color.R - [int]$color.G) -le 25 -and
                    [Math]::Abs([int]$color.G - [int]$color.B) -le 25) { $gray++ }
            }
        }
        if ($gray -lt $width * $height * 0.03) { throw 'Indicator outline missing.' }
        if ($index -eq 0) {
            if ($blue -lt $total * 0.95) { throw 'Publish now is not selected.' }
        } elseif ($white -lt $total * 0.99) {
            throw 'Draft, scheduling, or boosting is selected or unreadable.'
        }
    }
    'verified'
} finally {
    $bitmap.Dispose()
}
