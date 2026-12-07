# 1001sms-number-hunter

A script that keeps trying to rent a number on [1001sms.com](https://www.1001sms.com)
until it gets one that matches your rules, then waits for the SMS and prints the code.

It comes in two versions with the same options and behaviour:

- `sms_hunter.py`: Python, runs on Windows, macOS and Linux
- `sms-hunter.ps1`: PowerShell, nothing to install on Windows

It was written to get a Turkish number for Apple. For that pair, the site often answers
"Choose another operator", and many of the numbers it does hand out start with a prefix
Apple refuses. The service, country and rejected prefixes are all options, so you can use it for other cases.

## What it does

1. Fetches every provider/operator with stock for the service and country, cheapest first,
   up to the max price.
2. Tries to buy from each in turn, a few attempts per minute.
3. If the number starts with one of the rejected prefixes, it queues a cancel and keeps
   searching. Providers refuse a cancel during the first 1-2 minutes, so the script retries
   it in the background. A limit on the number of rejected orders awaiting a refund at the
   same time caps the money held.
4. When a good number comes up, it stops buying and waits for every queued refund.
5. It polls for the SMS until the number expires and prints the code. If nothing arrives,
   it cancels the order so you get refunded (unless you ask it to keep the number).

Ctrl+C still waits for the pending refunds before exiting. Any order it could not refund is
printed in red with its id, so you can cancel it on the website.

## Requirements

- A 1001sms.com account with some balance
- **Python version:** Python 3.8+ and `requests` (`pip install -r requirements.txt`)
- **PowerShell version:** PowerShell 7+ (Windows PowerShell 5.1 should work too).
  On macOS/Linux, install [PowerShell](https://learn.microsoft.com/powershell/scripting/install/installing-powershell) and run it with `pwsh`.

## Setup

The site has no public API key, so the script uses your browser session. Log in on
1001sms.com, open the developer tools (F12), then:

| Variable | Where to find it | Required |
|---|---|---|
| `SMS1001_TOKEN` | Storage / Cookies → `__Secure-next-auth.session-token` | yes |
| `SMS1001_EMAIL` | Network tab → cancel a number → the `email=` query parameter | needed for cancel / check-sms on some accounts |
| `SMS1001_FINGERPRINT` | Network tab → a `purchase` request → `x-device-fingerprint` header | if purchases are refused without it |

PowerShell:

```powershell
$env:SMS1001_TOKEN = "<cookie value>"
$env:SMS1001_EMAIL = "<email from the cancel request>"
$env:SMS1001_FINGERPRINT = "<header value>"
```

bash / zsh:

```bash
export SMS1001_TOKEN="<cookie value>"
export SMS1001_EMAIL="<email from the cancel request>"
export SMS1001_FINGERPRINT="<header value>"
```

Treat the token like a password: it gives full access to your account and balance.
Never commit it, and log out of the site once you are done to invalidate it.

## Usage

### Find the service and country

These two commands work without `SMS1001_TOKEN`.

```bash
# Popular services, or the ones matching a word
python sms_hunter.py --list-services
python sms_hunter.py --list-services telegram

# Countries for a service: dial code, cheapest price, stock, success rate, provider
python sms_hunter.py --service apple --list-countries
```

```powershell
./sms-hunter.ps1 -ListServices
./sms-hunter.ps1 -ListServices -Search telegram
./sms-hunter.ps1 -Service apple -ListCountries
```

Use the `slug` / `countrySlug` column as `--service` / `--country`.

### Hunt for a number

Python:

```bash
# See the operators for that service and country, buy nothing
python sms_hunter.py --dry-run

# Turkish number for Apple, refuse numbers starting with 510
python sms_hunter.py --service apple --country turkey --reject-prefixes 510

# Skip a provider that never delivers, keep a log to follow with tail -f
python sms_hunter.py --reject-prefixes 510 --exclude-providers grizzlysms/default --log-file hunt.log
```

PowerShell:

```powershell
./sms-hunter.ps1 -DryRun
./sms-hunter.ps1 -Service apple -Country turkey -RejectPrefixes 510
./sms-hunter.ps1 -RejectPrefixes 510 -ExcludeProviders grizzlysms/default -LogFile hunt.log
```

If Windows says "running scripts is disabled on this system", unblock the downloaded file
or bypass the policy for this run only:

```powershell
Unblock-File .\sms-hunter.ps1
# or
pwsh -ExecutionPolicy Bypass -File .\sms-hunter.ps1 -DryRun
```

## Options

| Python | PowerShell | Default | Meaning |
|---|---|---|---|
| `--service` | `-Service` | `apple` | service slug as in the site URL |
| `--country` | `-Country` | `turkey` | country slug as in the site URL |
| `--dial-code` | `-DialCode` | looked up | country code stripped before checking prefixes, found from the country list if omitted |
| `--reject-prefixes` | `-RejectPrefixes` | none | local prefixes to refund automatically |
| `--exclude-providers` | `-ExcludeProviders` | none | `provider` or `provider/operator` to skip |
| `--max-price` | `-MaxPrice` | `3.75` | highest price to try |
| `--per-minute` | `-PerMinute` | `6` | purchase attempts per minute |
| `--max-pending` | `-MaxPending` | `3` | rejected numbers awaiting refund at the same time |
| `--max-rejected` | `-MaxRejected` | `40` | stop after this many rejected numbers |
| `--cancel-after` | `-CancelAfterSec` | `75` | seconds before the first cancel attempt |
| `--no-watch` | `-NoWatch` | off | do not wait for the SMS |
| `--keep-if-no-sms` | `-KeepIfNoSms` | off | keep the number if no SMS arrives |
| `--dry-run` | `-DryRun` | off | list operators, prices and stock, buy nothing |
| `--list-services [SEARCH]` | `-ListServices [-Search text]` | off | list service slugs (popular ones, or matching the search) |
| `--list-countries` | `-ListCountries` | off | list the countries of `--service` with dial code, price and stock |
| `--log-file` | `-LogFile` | none | also write the log to this file |

Several values are separated by spaces in Python (`--reject-prefixes 510 511`) and by
commas in PowerShell (`-RejectPrefixes 510,511`).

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
