# Synthesises one Korean sentence with the Windows built-in voice Microsoft Heami Desktop, 16 kHz mono 16-bit.
# Text comes from a UTF-8 file so no console code page is involved. Local, free, synthetic.
param([Parameter(Mandatory=$true)][string]$TextFile, [Parameter(Mandatory=$true)][string]$Out)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice('Microsoft Heami Desktop')
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile($Out, $f)
$text = (Get-Content -LiteralPath $TextFile -Raw -Encoding UTF8).Trim()
$s.Speak($text)
$s.Dispose()
