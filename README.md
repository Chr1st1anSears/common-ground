# Common Ground

Two people describe their movie mood. Claude finds three films they can agree
on.

No third-party packages. Needs only Python 3.10+ (and `gcloud` for live mode).

## Run it without Google Cloud

```bash
cd ~/common-ground
python3 server.py                       # UI only: "Find" explains Claude isn't connected
COMMON_GROUND_MOCK=1 python3 server.py  # Demo mode: "Find" returns sample picks
```

Open http://127.0.0.1:8080. Mock mode has its own daily counter, so testing
never uses up your real Claude requests.

Run the tests:

```bash
python3 -m unittest discover -s tests -v
```

## Connect Claude on Vertex AI (personal account)

1.  **Create a project** at https://console.cloud.google.com/projectcreate
    in your personal account and link a billing account.
2.  **Set a budget alert** first: Billing > Budgets & alerts > Create budget
    (for example \$5, alerts at 50% / 90% / 100%). Alerts warn you but
    don't stop spending. The app's 3-per-day limit is what stops it.
3.  **Enable the Vertex AI API**:
    `gcloud services enable aiplatform.googleapis.com --project=YOUR_PROJECT`
4.  **Enable Claude Haiku** in Model Garden (console > Vertex AI > Model
    Garden > search "Claude Haiku" > Enable) and accept the terms.
5.  **Optional hard cap:** In IAM & Admin > Quotas, lower the Claude Haiku
    requests-per-minute quota for your project to 1.
6.  **Sign in** (opens a browser):
    `gcloud auth application-default login`
7.  **Run**:

    ```bash
    export GOOGLE_CLOUD_PROJECT=your-project-id
    export CLOUD_ML_REGION=global              # optional
    export CLAUDE_MODEL=claude-haiku-4-5@20251001  # optional; check Model Garden for the current ID
    python3 server.py
    ```

When you're done, delete the project or disable the API so nothing can bill.

## Settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `GOOGLE_CLOUD_PROJECT` | (none) | Turns on live mode |
| `CLOUD_ML_REGION` | `global` | Vertex AI region |
| `CLAUDE_MODEL` | `claude-haiku-4-5@20251001` | Claude model ID |
| `COMMON_GROUND_MOCK` | (off) | `1` returns sample picks |
| `PORT` | `8080` | Local port (1024–65535) |

The daily limit is `DAILY_LIMIT` in `quota.py`. Usage is stored in
`data/usage.json`. If that file is ever corrupted, the app refuses all
requests until you delete it.

## Security measures

**Cost controls**

-   3 requests per local calendar day, stored on disk. Restarting the server
    doesn't reset it.
-   The count is reserved *before* calling Claude, under a file lock. Even 20
    simultaneous clicks can't get past it (tested).
-   Only one Claude call can be in flight at a time.
-   Output capped at 700 tokens. 30-second timeout. No automatic retries.
-   Failed calls still count, because Vertex may have billed them.
-   Blank input, and the "not connected" state, never use up quota.

**Network and browser**

-   Listens on `127.0.0.1` only. Other machines can't reach it.
-   Host-header allow-list blocks DNS-rebinding attacks.
-   POST requests need a same-origin `Origin` header, `Sec-Fetch-Site`
    (when the browser sends it), and a random per-launch CSRF token. Other
    websites you visit can't spend your quota.
-   Strict CSP (`default-src 'none'`, no inline scripts, Trusted Types),
    `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, Permissions-Policy,
    COOP/CORP, and `Cache-Control: no-store`.
-   Only GET and POST are allowed. Everything else returns 405.
-   Static files come from a fixed in-memory map, so path traversal isn't
    possible.

**Input and output**

-   Moods: exact JSON keys, strings only, 240 characters max (enforced in
    both browser and server). Invisible and control characters are rejected.
    Request bodies over 2 KB are rejected.
-   Prompt-injection defenses: moods are wrapped in data tags with `<` and
    `>` neutralized, and the system prompt says to treat them as data only.
    Claude must answer through a strict JSON tool schema.
-   Claude's answer is re-validated on the server: exactly 3 picks, field
    types, lengths, and a plausible year. The page renders it with
    `textContent` only, never HTML.

**Credentials and logging**

-   No API keys or key files. Uses short-lived `gcloud` OAuth tokens, kept
    in memory only.
-   HTTPS only, with certificate checks and TLS 1.2+. Redirects are refused,
    so the token can't leak to another host.
-   Moods and tokens are never logged. Users see generic error messages,
    with details in the server log.

**Known limits**

-   No user login. It's a local, single-user app (see `TODO(security)` in
    `server.py`). Don't expose it to a network without adding authentication
    and HTTPS. For example, deploy it behind Identity-Aware Proxy.
-   Uses Python's built-in `http.server`, which is fine for local use but
    isn't a production web server.
