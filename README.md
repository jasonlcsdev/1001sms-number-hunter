# 1001sms-number-hunter

A PowerShell script that keeps trying to rent a number on [1001sms.com](https://www.1001sms.com)
until it gets one that matches your rules, then waits for the SMS and prints the code.

It was written to get a Turkish number for Apple. For that pair, the site often answers
"Choose another operator", and many of the numbers it does hand out start with a prefix
Apple refuses. The service, country and rejected prefixes are all options, so you can use it for other cases.

## What it does

1. Fetches every provider/operator with stock for the service and country, cheapest first,
   up to `-MaxPrice`.
2. Tries to buy from each in turn, `-PerMinute` attempts per minute.
3. If the number starts with one of `-RejectPrefixes`, it queues a cancel and keeps searching.
   Providers refuse a cancel during the first 1-2 minutes, so the script retries it in
   the background. At most `-MaxPending` rejected numbers wait for a refund at the same time,
   which caps the money held.
4. When a good number comes up, it stops buying and waits for every queued refund.
5. It polls for the SMS until the number expires and prints the code. If nothing
   arrives, it cancels the order so you get refunded (`-KeepIfNoSms` turns this off).

Ctrl+C still waits for the pending refunds before exiting. Any order it could not refund is
printed in red with its id, so you can cancel it on the website.

## Requirements

- PowerShell 7+ (Windows PowerShell 5.1 should work too)
- A 1001sms.com account with some balance

## Setup

The site has no public API key, so the script uses your browser session. Log in on
1001sms.com, open the developer tools (F12), then:

| Variable | Where to find it | Required |
|---|---|---|
| `SMS1001_TOKEN` | Storage / Cookies → `__Secure-next-auth.session-token` | yes |
| `SMS1001_EMAIL` | Network tab → cancel a number → the `email=` query parameter | needed for cancel / check-sms on some accounts |
| `SMS1001_FINGERPRINT` | Network tab → a `purchase` request → `x-device-fingerprint` header | if purchases are refused without it |

```powershell
$env:SMS1001_TOKEN = "<cookie value>"
$env:SMS1001_EMAIL = "<email from the cancel request>"
$env:SMS1001_FINGERPRINT = "<header value>"
```

Treat the token like a password: it gives full access to your account and balance.
Never commit it, and log out of the site once you are done to invalidate it.

## Usage

```powershell
# See what is available, buy nothing
./sms-hunter.ps1 -DryRun

# Turkish number for Apple, refuse numbers starting with 510
./sms-hunter.ps1 -Service apple -Country turkey -DialCode 90 -RejectPrefixes 510

# Skip a provider that never delivers, keep a log to follow with Get-Content -Wait
./sms-hunter.ps1 -RejectPrefixes 510 -ExcludeProviders grizzlysms/default -LogFile hunt.log
```

| Option | Default | Meaning |
|---|---|---|
| `-Service` | `apple` | service slug as in the site URL |
| `-Country` | `turkey` | country slug as in the site URL |
| `-DialCode` | `90` | country code stripped before checking prefixes |
| `-RejectPrefixes` | none | local prefixes to refund automatically |
| `-ExcludeProviders` | none | `provider` or `provider/operator` to skip |
| `-MaxPrice` | `3.75` | highest price to try |
| `-PerMinute` | `6` | purchase attempts per minute |
| `-MaxPending` | `3` | rejected numbers awaiting refund at the same time |
| `-MaxRejected` | `40` | stop after this many rejected numbers |
| `-CancelAfterSec` | `75` | wait before the first cancel attempt |
| `-NoWatch` | off | do not wait for the SMS |
| `-KeepIfNoSms` | off | keep the number if no SMS arrives |
| `-LogFile` | none | also write the log to this file |

## Notes

- A number that receives an SMS is no longer refundable.
- Not every number receives every sender's SMS. If one stays silent, let the script
  cancel it and try again later. Requesting many codes in a row can get you
  rate-limited by the service that sends them.
- This uses the website's private endpoints, which can change at any time. It is not
  affiliated with 1001sms.com. Keep the request rate low, follow the site's terms and the
  terms of the service you verify with, and use it at your own risk.

## License

MIT, see [LICENSE](LICENSE).
