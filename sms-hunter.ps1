<#
.SYNOPSIS
    Keeps trying to rent a number on 1001sms.com until one matches your rules,
    then waits for the SMS and prints the code.

.DESCRIPTION
    - Cycles through every provider/operator that has stock for the chosen
      service and country, cheapest first.
    - Numbers whose local part starts with a rejected prefix are cancelled
      (refunded) in the background while the search goes on.
    - When a good number is found, the script polls for the SMS until the
      number expires. If nothing arrives, the order is cancelled for a refund.

    Your session is read from environment variables, never from this file:
      SMS1001_TOKEN        value of the __Secure-next-auth.session-token cookie (required)
      SMS1001_EMAIL        account e-mail the site adds to cancel/check-sms calls (optional)
      SMS1001_FINGERPRINT  value of the x-device-fingerprint header (optional)

.EXAMPLE
    $env:SMS1001_TOKEN = "<cookie value>"
    ./sms-hunter.ps1 -Service apple -Country turkey -RejectPrefixes 510

.EXAMPLE
    ./sms-hunter.ps1 -DryRun     # list operators, prices and stock, buy nothing

.EXAMPLE
    ./sms-hunter.ps1 -ListServices -Search telegram    # find a service slug
    ./sms-hunter.ps1 -Service apple -ListCountries     # countries for a service
#>
[CmdletBinding()]
param(
    [string]$Service = "apple",
    [string]$Country = "turkey",
    [string]$DialCode,                     # stripped before checking prefixes (looked up if omitted)
    [string[]]$RejectPrefixes = @(),       # e.g. 510  -> numbers 90510... are refunded
    [string[]]$ExcludeProviders = @(),     # "provider" or "provider/operator", e.g. grizzlysms/default
    [double]$MaxPrice = 3.75,
    [int]$PerMinute = 6,                   # purchase attempts per minute
    [int]$MaxPending = 3,                  # rejected numbers awaiting refund at the same time
    [int]$MaxRejected = 40,                # stop after this many rejected numbers
    [int]$CancelAfterSec = 75,             # providers refuse a cancel during the first 1-2 minutes
    [switch]$NoWatch,                      # do not wait for the SMS
    [switch]$KeepIfNoSms,                  # do not cancel the number if no SMS arrives
    [switch]$DryRun,
    [switch]$ListServices,                 # list service slugs (popular ones, or matching -Search) and exit
    [string]$Search,
    [switch]$ListCountries,                # list countries for -Service with price and stock, and exit
    [string]$LogFile,
    [string]$BaseUrl = "https://www.1001sms.com"
)

$ErrorActionPreference = "Stop"
$browsing = $ListServices -or $ListCountries
if (-not $env:SMS1001_TOKEN -and -not $browsing) { throw "Set `$env:SMS1001_TOKEN to your session cookie first (see README)." }

$ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"
$host_ = ([uri]$BaseUrl).Host
$session = New-Object Microsoft.PowerShell.Commands.WebRequestSession
if ($env:SMS1001_TOKEN) {
    $session.Cookies.Add((New-Object System.Net.Cookie("__Secure-next-auth.session-token", $env:SMS1001_TOKEN, "/", $host_)))
}
$headers = @{ Referer = "$BaseUrl/"; Origin = $BaseUrl }
if ($env:SMS1001_FINGERPRINT) { $headers["x-device-fingerprint"] = $env:SMS1001_FINGERPRINT }
$emailQuery = if ($env:SMS1001_EMAIL) { "?email=" + [uri]::EscapeDataString($env:SMS1001_EMAIL) } else { "" }
$delay = [math]::Max(1, [math]::Floor(60 / $PerMinute))

function Write-Log([string]$Message, [string]$Color = "Gray") {
    $line = "$(Get-Date -Format HH:mm:ss) $Message"
    Write-Host $line -ForegroundColor $Color
    if ($LogFile) { Add-Content -Path $LogFile -Value $line -Encoding utf8 }
}

function Invoke-Api([string]$Method, [string]$Path, $Body) {
    $p = @{ Uri = "$BaseUrl$Path"; Method = $Method; WebSession = $session; UserAgent = $ua; Headers = $headers }
    if ($Body) { $p.Body = ($Body | ConvertTo-Json -Compress); $p.ContentType = "application/json" }
    try {
        $r = Invoke-RestMethod @p
        return [pscustomobject]@{ Ok = [bool]$r.success; Data = $r.data; Error = $r.error; Status = 200 }
    } catch {
        $status = $null
        if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
        $err = $_.Exception.Message
        if ($_.ErrorDetails.Message) {
            try { $j = $_.ErrorDetails.Message | ConvertFrom-Json; $err = if ($j.error) { $j.error } else { $j.message } }
            catch { $err = $_.ErrorDetails.Message }
        }
        if ($status -eq 401) { throw "Session expired or invalid (401). Copy a fresh session cookie." }
        return [pscustomobject]@{ Ok = $false; Data = $null; Error = $err; Status = $status }
    }
}

function ConvertTo-LocalTime($Value) {
    if ($Value -is [datetime]) { return $Value.ToLocalTime() }
    return [datetime]::Parse($Value, [cultureinfo]::InvariantCulture).ToLocalTime()
}

function Get-Operators {
    $r = Invoke-Api GET "/api/pricing/operators?service=$Service&country=$Country&provider=all&lang=en"
    if (-not $r.Ok) { Write-Log "Operator list failed: $($r.Error)" Yellow; return @() }
    $r.Data.operators |
        Where-Object { $_.count -gt 0 -and $_.price -le $MaxPrice } |
        Where-Object { $ExcludeProviders -notcontains $_.provider -and $ExcludeProviders -notcontains "$($_.provider)/$($_.operator)" } |
        Sort-Object price
}

# Catalogue endpoints, which do not use the {success, data} envelope.
function Get-Json([string]$Path) {
    try { return Invoke-RestMethod -Uri "$BaseUrl$Path" -WebSession $session -UserAgent $ua -Headers @{ Referer = "$BaseUrl/" } -TimeoutSec 60 }
    catch { Write-Log "$Path failed: $($_.Exception.Message)" Red; return $null }
}

function Get-Services([string]$Text) {
    $items = (Get-Json "/api/content/services?lang=en").services
    if ($Text) { $items = $items | Where-Object { $_.slug -like "*$Text*" -or $_.name -like "*$Text*" } }
    else { $items = $items | Where-Object { $_.popular } }
    $items | Sort-Object { if ($_.rank) { $_.rank } else { [int]::MaxValue } }
}

function Get-Countries {
    (Get-Json "/api/services/prices?product=$([uri]::EscapeDataString($Service))&lang=en").data |
        Where-Object { $_.available } | Sort-Object price
}

function Resolve-DialCode {
    if ($script:DialCode) { return }
    $row = Get-Countries | Where-Object { $_.countrySlug -eq $Country } | Select-Object -First 1
    $code = if ($row) { "$($row.phoneCode)".TrimStart("+") } else { "" }
    if ($code) { $script:DialCode = $code; Write-Log "Dial code for ${Country}: +$code" }
    elseif ($RejectPrefixes) { throw "Could not find the dial code of '$Country', pass -DialCode." }
}

function Test-Rejected([string]$Number) {
    $local = if ($DialCode) { $Number -replace "^\+?$DialCode", "" } else { $Number.TrimStart("+") }
    foreach ($p in $RejectPrefixes) { if ($local.StartsWith($p)) { return $true } }
    return $false
}

function Invoke-Cancel($Order) {
    $r = Invoke-Api POST "/api/numbers/$($Order.Id)/cancel$emailQuery"
    if ($r.Ok) { Write-Log "   refunded $($Order.Number): +$($r.Data.refundAmount)" Green; return "done" }
    if ($r.Error -match "Already refunded") { Write-Log "   $($Order.Number) was already refunded" Green; return "done" }
    if ($r.Error -match "waiting period") { return "wait" }
    Write-Log "   cancel $($Order.Number): $($r.Error)" DarkYellow
    return "error"
}

$pending = New-Object System.Collections.Generic.List[object]

function Update-Pending {
    foreach ($o in @($pending)) {
        if (((Get-Date) - $o.Since).TotalSeconds -lt $CancelAfterSec) { continue }
        $state = Invoke-Cancel $o
        if ($state -eq "done") { [void]$pending.Remove($o) }
        else { $o.Since = (Get-Date).AddSeconds(20 - $CancelAfterSec); $o.Tries++ }   # retry in ~20 s
    }
}

function Wait-Refunds {
    if ($pending.Count -eq 0) { return }
    Write-Log "Waiting for $($pending.Count) refund(s)..." DarkGray
    $end = (Get-Date).AddMinutes(6)
    while ($pending.Count -gt 0 -and (Get-Date) -lt $end) {
        Update-Pending
        if ($pending.Count -gt 0) { Start-Sleep -Seconds 15 }
    }
    foreach ($o in $pending) { Write-Log "NOT REFUNDED: $($o.Number) (order $($o.Id)), cancel it on the website." Red }
}

function Watch-Sms($Order) {
    Write-Log "Waiting for the SMS on $($Order.Number) until $($Order.Expires.ToString('HH:mm'))..." Cyan
    while ((Get-Date) -lt $Order.Expires) {
        $r = Invoke-Api GET "/api/numbers/$($Order.Id)/check-sms$emailQuery"
        if ($r.Ok -and $r.Data.hasMessage) {
            foreach ($m in $r.Data.messages) {
                Write-Log "SMS from $($m.sender): $($m.message)" Green
                if ($m.code) { Write-Log "CODE: $($m.code)" Green }
            }
            [console]::Beep(1000, 600)
            return
        }
        Start-Sleep -Seconds 5
    }
    Write-Log "No SMS before expiry." Yellow
    if ($KeepIfNoSms) { return }
    for ($i = 0; $i -lt 10; $i++) {
        if ((Invoke-Cancel $Order) -ne "wait") { return }
        Start-Sleep -Seconds 20
    }
}

# ---------------------------------------------------------------- main
if ($ListServices) {
    Get-Services $Search | Format-Table slug, name, @{ n = "providers"; e = { $_.providers -join ", " } } -AutoSize
    return
}
if ($ListCountries) {
    Get-Countries | Format-Table countrySlug, phoneCode, price, count, successRate, provider -AutoSize
    return
}
Resolve-DialCode
if ($DryRun) {
    Get-Operators | Format-Table provider, operator, price, count -AutoSize
    return
}

$kept = $null; $rejected = 0; $n = 0; $stop = $false
try {
    :search while (-not $kept -and -not $stop) {
        $ops = @(Get-Operators)
        if ($ops.Count -eq 0) { Write-Log "No operator with stock under $MaxPrice"; Start-Sleep -Seconds $delay; continue }

        foreach ($op in $ops) {
            Update-Pending
            if ($pending.Count -ge $MaxPending) {
                Write-Log "$($pending.Count) numbers awaiting refund, purchases paused" DarkGray
                Start-Sleep -Seconds 15
                continue
            }
            $n++
            $r = Invoke-Api POST "/api/numbers/purchase" @{
                country = $Country; operator = $op.operator; service = $Service
                purchaseType = "activation"; provider = $op.provider; lang = "en"
            }
            $tag = "[$n] $($op.provider)/$($op.operator)"
            if ($r.Ok) {
                $order = [pscustomobject]@{
                    Id = $r.Data.id; Number = $r.Data.phoneNumber; Price = $r.Data.price
                    Expires = ConvertTo-LocalTime $r.Data.expiresAt; Since = Get-Date; Tries = 0
                }
                if (Test-Rejected $order.Number) {
                    $rejected++
                    $pending.Add($order)
                    Write-Log "$tag rejected prefix: $($order.Number) -> refund queued ($rejected/$MaxRejected)" Yellow
                    if ($rejected -ge $MaxRejected) { Write-Log "Too many rejected numbers, stopping." Red; $stop = $true; break search }
                } else {
                    Write-Log "$tag GOT $($order.Number) ($($order.Price)), expires $($order.Expires.ToString('HH:mm'))" Green
                    Write-Log "Order id: $($order.Id)" Green
                    [console]::Beep(1000, 600)
                    $kept = $order
                    break search
                }
            } else {
                Write-Log "$tag : $($r.Error)"
            }
            Start-Sleep -Seconds ($delay + (Get-Random -Maximum 3))
        }
    }
} finally {
    Wait-Refunds   # also runs on Ctrl+C
}

if ($kept -and -not $NoWatch) { Watch-Sms $kept }
