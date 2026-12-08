param(
    [string]$Model = "qwen3.5:9b",
    [int]$Retries = 18
)

$ErrorActionPreference = "Stop"
$endpoint = "http://127.0.0.1:11434/api/chat"
$payload = @{
    model = $Model
    stream = $false
    think = $false
    format = "json"
    keep_alive = -1
    options = @{ temperature = 0; num_predict = 8 }
    messages = @(
        @{ role = "system"; content = "Return JSON only." },
        @{ role = "user"; content = 'Return {"status":"ready"}.' }
    )
} | ConvertTo-Json -Compress -Depth 3

for ($attempt = 1; $attempt -le $Retries; $attempt++) {
    try {
        Invoke-RestMethod -Uri $endpoint -Method Post -ContentType "application/json" -Body $payload -TimeoutSec 120 | Out-Null
        exit 0
    }
    catch {
        if ($attempt -eq $Retries) { throw }
        Start-Sleep -Seconds 5
    }
}
