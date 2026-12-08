param(
    [string]$OutputRoot = ".\workspace\phase2_qwen_2026-11-28",
    [int]$MaxSources = 6,
    [int]$SourceTimeout = 12
)

$ErrorActionPreference = "Stop"

# Phase B from docs/HERMES_28_REPAIR_AND_EXPANSION_PROMPT.md. The collector
# archives public source text and asks local Qwen to extract quoted candidates.
# It cannot publish a profile or label a source human-verified.
$brands = @(
    "Chatime Canada",
    "Gong Cha Canada",
    "CoCo Fresh Tea & Juice Canada",
    "Century 21 Canada Limited Partnership",
    "Centum Financial Group Inc.",
    "BeaverTails",
    "Presotea Canada",
    "Nurse Next Door",
    "Mucho Burrito",
    "Church's Texas Chicken Canada",
    "Budget Blinds Canada",
    "Mr. Lube + Tires",
    "D Spot Dessert Cafe",
    "Stacked Pancake & Breakfast House",
    "Taco Bell Canada"
)

foreach ($brand in $brands) {
    Write-Host "Collecting: $brand"
    & python .\ai_collect_sources.py `
        --brand $brand `
        --output-root $OutputRoot `
        --max-sources $MaxSources `
        --source-timeout $SourceTimeout `
        --request-pause 0.5
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Collection failed for: $brand"
    }
}
