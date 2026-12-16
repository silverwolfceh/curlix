# Curlix

**Capture — Rebuild — Replay.** A self-hosted HTTP client and API workbench for modern development teams.

![Curlix](static/logo.png)

Send requests, manage environments, build requests from natural language via AI, and replay saved requests. Your data stays on your machine — no accounts, no cloud dependencies.

## Features

- **Multi-tab workspace** — open and manage multiple requests in parallel
- **Full HTTP method support** — GET, POST, PUT, PATCH, DELETE
- **Headers & Cookies** — collapsible editors per request
- **Environment variables** — `{{VAR}}` substitution across URL, headers, cookies, and body
- **Visual API Flows** — compose multi-step automated workflows on an interactive canvas (`/flow.html`)
- **Python Script Nodes** — write sandboxed Python scripts (`json`, `bs4` / BeautifulSoup) with response helpers, data extraction, and variable exports
- **Shared Session & Cookie Jar** — automated `Set-Cookie` handling and authentication carry-over across flow steps
- **Client-Side Vault Encryption** — master password never touches the server; authentication tokens and vault encryption keys are derived client-side via PBKDF2
- **5-Minute Inactivity Auto-Lock** — browser automatically purges encryption keys and decrypted variables from memory when idle
- **Rate-Limited Quick PIN Unlock** — fast PIN unlock with progressive rate-limiting protection and master password fallback
- **Atomic Vault Re-Keying** — change passwords with zero data loss through in-browser atomic vault re-encryption
- **Request history** — automatic logging of every request with full request/response details
- **Save & organize** — persist requests with names, tags, and AI prompts; export/import as JSON
- **AI Assist** — describe a request in plain English (or paste a curl command); AI fills the form automatically
- **Try with requests** — generate standalone Python `requests` scripts from any saved request
- **Multi-user support** — register accounts, sync data across browsers
- **Corporate-ready** — NTLM/Kerberos auth, HTTP proxy support, SSL verification toggle
- **Admin panel** — centralized configuration for AI APIs, proxy settings, user management, and role promotion
- **Dark & Light themes** — switch anytime, preference saved per browser
- **Mobile-friendly** — responsive design works on any device

## Quick Start

### Prerequisites

- Python 3.9+
- pip (Python package manager)

### Installation

```powershell
# Clone the repository
git clone https://github.com/yourusername/curlix.git
cd curlix

# Create virtual environment
python -m venv .venv

# Activate it
.venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### Running the App

```powershell
# With uv (recommended)
uv run uvicorn main:app --reload

# Or with activated virtual environment
.venv\Scripts\activate
uvicorn main:app --reload
```

- **App:** [http://localhost:5555](http://localhost:5555)
- **Flows Studio:** [http://localhost:5555/flow.html](http://localhost:5555/flow.html)
- **Admin panel:** [http://localhost:5555/admin](http://localhost:5555/admin)

### Default Admin Account

On first run, Curlix creates a default admin account:

| Field    | Value |
|----------|-------|
| Username | `admin` |
| Password | `admin` |

**⚠️ Change this password immediately** via the admin panel.

Forgot the password? Reset it:

```powershell
.venv\Scripts\python.exe reset_admin.py your_new_password
```

## Using Curlix

### Sending Your First Request

1. Open Curlix in your browser
2. Enter a URL in the request bar (e.g., `https://httpbin.org/get`)
3. Click **Send**
4. View the response in the panel below

### Using Environment Variables

1. Click the **Env** tab in the sidebar
2. Add key/value pairs (e.g., `BASE_URL` = `https://api.example.com`)
3. Reference them in requests using `{{BASE_URL}}`
4. Variables resolve automatically in URLs, headers, cookies, and body

### AI Assist & Command Importer

1. Switch to the **AI** tab in a request panel.
2. Type a description like `"GET /users with header X-Auth-Token"` or paste a raw shell command:
   - **cURL**: full support for complex curl commands, including `-k` (`--insecure`), `-G` (`--get`), and `--data-urlencode` (with CGI encoding and Windows CRLF / caret line continuations).
   - **PowerShell**: supports `Invoke-WebRequest` / `Invoke-RestMethod` (`-Uri`, `-Method`, `-Headers @{}`, `-Body`).
   - **Node.js**: parses `fetch(...)` and `axios` calls directly without needing AI.
3. If a command is detected, Curlix parses it locally and instantly without an API call. If not, it falls back to the configured AI model to generate the request.
4. Review and edit the auto-filled fields, then send when ready.

### Saving Requests

1. After sending a request, click the **Save** button
2. Give it a name
3. Find it in the **Requests** sidebar tab for quick access

### Multi-User & Client-Side Encrypted Sync

1. Click **Register** in the top-right corner to create an account.
2. The browser generates a client-side authentication token (`auth_key`) via PBKDF2 — your plaintext password **never touches the network or the server**.
3. Environment variables are encrypted client-side using **AES-256-GCM** before being saved to the database.
4. Log in from any browser: your credentials regenerate your local keys and seamlessly decrypt your vault.
5. In **Settings (⚙️) → Account**, you can configure a **Quick PIN** for fast unlocking, change your password with zero data loss, or lock your environment immediately.

### Proxy & Corporate Auth

Access in **Settings** (⚙️ icon) or the **Settings** tab:

- **Proxy URL/User/Pass** — configure HTTP proxy for all requests
- **NT ID/Password** — Basic auth credentials
- Per-request checkboxes: **Use Proxy**, **Use NTLM**, **Use Kerberos**

## Visual API Flows (`/flow.html`)

Curlix includes a full node-based workflow builder for multi-step API chains, automated testing, and complex authentication sequences (e.g., login → extract session token → trigger build → poll status).

### Node Types

1. **Request Node**:
   - Standard HTTP request (method, URL, headers, cookies, body) with `{{VAR}}` resolution.
   - Shares a persistent cookie jar with subsequent requests (automatic `Set-Cookie` handling).
   - Built-in variable extraction rules via JSONPath, Header name, or Regex.
2. **Set Variable Node**:
   - Define or compute static and dynamic flow variables between steps.
3. **Python Code Node**:
   - Write sandboxed Python scripts or functions to transform data and parse responses.
   - **Allowed Imports**: Strictly restricted to `json` and `bs4` (`BeautifulSoup`) for security; all other modules (such as `os`, `sys`, `subprocess`, `requests`) and unsafe builtins (`open`, `eval`, `exec`) are blocked.
   - Access injected runtime context:
     - `variables` *(dict)* — read and write flow variables (`variables['KEY'] = val`).
     - `response` / `resp` — helper object with `.status_code`, `.headers`, `.cookies`, `.text`, `.json()`, `.soup()`, and `.ok`.
     - `json_data` — pre-parsed JSON response body (or `None` if non-JSON).
     - `headers` *(dict)*, `cookies` *(dict)*, `body` *(str)*, `status` *(int)*.
     - `json`, `bs4`, `BeautifulSoup` — pre-injected into globals for convenience.
   - **Example Usage**:
     ```python
     import json
     from bs4 import BeautifulSoup

     # 1. Inspect status & raw body
     print(f"Status: {status}, Body length: {len(body)}")

     # 2. Inspect headers & cookies
     content_type = headers.get('content-type', '')
     token = cookies.get('session_id') or cookies.get('token', '')

     # 3. Work with JSON responses
     if json_data:
         variables['USER_ID'] = json_data.get('id', '')

     # 4. Work with HTML responses
     elif 'html' in content_type or '<html' in body:
         soup = response.soup()  # or BeautifulSoup(body, 'html.parser')
         variables['PAGE_TITLE'] = soup.title.string.strip() if soup.title else ''

     # 5. Set variables for downstream steps (accessible as {{KEY}})
     variables['STATUS_CODE'] = status
     ```
   - **Flexible variable export**:
     - `variables['TOKEN'] = val`
     - `result = {'TOKEN': val}`
     - `return {'TOKEN': val}`
     - Any top-level variable assignment (`my_var = ...`) automatically exports to `{{my_var}}`.
   - **Tolerant JSON parser**: accepts both `json.loads(body)` and `json.load(body)` cleanly.
   - **Scope Privacy**: the inspector displays values only for variables modified in the current node, masking unmodified sensitive credentials (passwords, auth tokens).
   - **Single-Node Execution**: click **▶ Run node** to run and debug individual nodes using preserved upstream session state without executing the entire pipeline.

### Flow Execution Features

- **Real-time streaming**: execution events stream live over WebSockets with visual node highlighting.
- **Partial execution**: run starting from any node or execute a single node in isolation.
- **Emergency stop**: abort long-running or stuck requests instantly.
- **Run history**: inspect past executions with full request/response wire logs, variables, and output traces.

## Export & Import

Share request collections with your team:

1. Open the **Import/Export** dialog (button in sidebar)
2. **Export** — downloads all saved requests as a JSON file
3. **Import** — upload a previously exported JSON file

## Admin Panel

Visit **http://localhost:5555/admin** (admin login required) to:

- Configure AI API settings (OpenAI-compatible endpoints)
- Manage users and permissions
- View system settings
- Manage saved requests, history, and environment variables

### AI Configuration

| Field | Description |
|-------|-------------|
| API Base URL | OpenAI-compatible endpoint (e.g., `https://api.openai.com/v1`) |
| API Key | Your API key (`sk-...`) |
| Model | Model name (e.g., `gpt-4o-mini`) |
| Call API | `responses` or `completions` endpoint |
| Response Style | `strict_json` (recommended), `compact`, or `detailed` |

Users can also override AI settings in their personal Settings tab.

## Data Storage

All data stored in a single SQLite database: **`curlix.db`**

| Table | Description |
|-------|-------------|
| `users` | User accounts and roles |
| `settings` | Application configuration |
| `saved_requests` | Saved API requests |
| `history` | Request history |
| `env_vars` | Environment variables (encrypted) |
| `collections` | Request collections |
| `flows` | Visual API workflows and graph definitions |
| `flow_runs` | Historical workflow executions, logs, and results |

## Deployment Options & Cloud Database

### 1. Local SQLite (Default)

By default, Curlix stores all data in a local `curlix.db` file next to the application/executable with zero configuration required.

### 2. Cloudflare D1 (Free Persistent Database Everywhere)

You can connect Curlix to a free Cloudflare D1 (SQLite) database over HTTP so your saved requests, flows, history, and accounts persist across all your machines and `.exe` instances without needing a VPS:

- **Option A: Via Admin Panel (Recommended)**:
  1. Open the Admin Panel at **`http://localhost:5555/admin`** → **Settings** tab.
  2. Under the **Cloudflare D1 Database** section, enter:
     - **Cloudflare Account ID**
     - **D1 Database ID**
     - **Cloudflare API Token** (with *D1 Edit* permission)
  3. Click **Connect to D1**. Curlix will test the connection, save the configuration, and automatically initialize all database tables on Cloudflare's edge.

- **Option B: Via Environment Variables**:
  ```powershell
  # Windows PowerShell
  $env:CLOUDFLARE_D1_ACCOUNT_ID = "your_account_id"
  $env:CLOUDFLARE_D1_DATABASE_ID = "your_database_id"
  $env:CLOUDFLARE_D1_API_TOKEN = "your_api_token"
  ```

  ```bash
  # Linux / macOS / Docker
  export CLOUDFLARE_D1_ACCOUNT_ID="your_account_id"
  export CLOUDFLARE_D1_DATABASE_ID="your_database_id"
  export CLOUDFLARE_D1_API_TOKEN="your_api_token"
  ```

## Security & Client-Side Encryption Architecture

Curlix is engineered around a client-side encryption model where the server never receives the user's plaintext master password, and stored environment variables are encrypted at rest in the database using client-side AES-GCM.

> **Note on Runtime Request Execution:**
> While environment variables are encrypted at rest in the database and the master password never touches the server, active flow runs and proxy requests dispatch HTTP calls from the backend server. During execution, decrypted variables needed for the flow run are transmitted over TLS/WebSocket and held in memory on the backend to substitute `{{VAR}}` tokens and execute requests.

### Key Derivation & Two-Key Separation

When you register or log in:
1. **Authentication Token (`auth_key`)**:
   ```
   auth_key = PBKDF2(password, salt="curlix:auth:" + username, iterations=100,000, hash=SHA-256)
   ```
   - The browser sends **only** `auth_key` to the server for authentication (`/api/user/login` and `/api/user/register`).
   - The server stores and verifies `hash_password(auth_key)`.
   - **Your plaintext master password never touches the network or server.**
2. **Vault Encryption Key (`_envKey`)**:
   ```
   _envKey = PBKDF2(password, salt=env_salt, iterations=200,000, hash=SHA-256)
   ```
   - The browser derives this 256-bit AES-GCM key locally to encrypt and decrypt environment variables.
   - The key stays strictly in local browser memory and is **never sent to the server**.
   - Even if the SQLite database is stolen or inspected, the server has no mathematical way to derive `_envKey` or decrypt the stored ciphertext.

### Storage Confinement (No Unencrypted Keys on Disk)

- Raw unencrypted master keys (`curlix:env-key`) are **strictly prohibited from `localStorage`** to prevent malicious browser extensions or disk scrapers from extracting keys.
- The active AES key lives only in transient `sessionStorage` (RAM that is automatically destroyed when the tab is closed).
- The only artifact persisted in `localStorage` is `curlix:pin-vault:${userId}`, which is encrypted ciphertext protected by PBKDF2 (100,000 rounds) and scoped strictly to each specific user account.

### Stored XSS Protection & Input Validation

- All request names, methods, and URLs are strictly HTML-escaped using comprehensive entity encoding (`&`, `<`, `>`, `"`, `'`) before being rendered in the sidebar, history, and tabs.
- Backend endpoints enforce strict HTTP method validation (`^[A-Za-z0-9_-]{1,16}$`), neutralizing script injection and malicious payloads in saved requests and history.

### 5-Minute Inactivity Auto-Lock

- The browser actively tracks user interaction (`mousedown`, `keydown`, `scroll`, `click`).
- If left idle for **5 consecutive minutes** (or when clicking **"Lock now"** in Settings):
  - The master AES key and decrypted variables are immediately purged from JavaScript memory and storage.
  - The environment locks, and the Quick Unlock prompt appears.

### Rate-Limited Quick PIN Unlock

- Users can configure an optional **4–12 digit Quick PIN** in **Settings → Account**.
- The browser derives an AES key from the PIN via PBKDF2 (`100,000` iterations) to encrypt the master key into a local client-side vault (`curlix:pin-vault`). The PIN is never stored or sent anywhere.
- **Progressive rate-limiting** protects against brute-force attacks:
  - **1–2 failed attempts**: shows remaining attempts.
  - **3 failed attempts**: 30-second lockout with a live countdown timer.
  - **4 failed attempts**: 60-second lockout.
  - **5+ failed attempts**: 5-minute lockout.
- **Master Password Fallback**: users can click *"Or unlock with account password"* at any time to bypass the lockout and unlock with their full password.

### Atomic Vault Re-Keying (Change Password)

- Users can change their password at any time in **Settings → Account**.
- The browser decrypts all environment variables using the old key, derives new authentication and encryption keys with a brand new random salt, re-encrypts all variables with fresh IVs, and submits the update to `POST /api/user/change-password`.
- The database commits the new credentials, salt, and re-encrypted variables in a single atomic transaction with **zero data loss**.

### Scoped Variable Privacy in Flows

- Python code nodes and execution logs mask sensitive credentials (passwords, tokens, API keys) in the inspector, displaying values only for variables modified or created in the current step.

### Role-Based Admin Access

- Accounts promoted to `role = 'admin'` in the SQLite `users` table are recognized across both user and administration endpoints, can log in directly at `/admin`, and gain access to the **🔒 Admin** dashboard.

## Development

### Project Structure

```
main.py              # Application entry point
reset_admin.py       # Admin password recovery utility
app/                 # Backend package
  config.py          # App factory and initialization
  db.py              # Database operations
  auth.py            # Authentication logic
  proxy.py           # Request proxy endpoint & send_via_session core
  llm.py             # AI assistant endpoint
  flows_routes.py    # Visual flow runner, code execution, & WebSockets
  history.py         # Request history API
  env_vars.py        # Encrypted environment variables API
  saved_requests.py  # Saved request management API
  collections_routes.py # Request collections API
  ...                # Supporting modules
static/              # Frontend files
  index.html         # Main application workbench
  flow.html          # Visual flow canvas
  admin.html         # Admin panel
  app.js             # Main workbench frontend logic
  flow.js            # Flow canvas & runner engine
  flow.css           # Flow styling
  style.css          # Core workbench styling
requirements.txt     # Python dependencies
```

### Running Tests

Curlix is verified through manual testing. Check these areas after changes:

1. Request sending (all methods)
2. Environment variable substitution
3. Login/logout flow
4. Data sync between local and server
5. Admin panel functionality

## License

This project is licensed under the MIT License with Attribution Requirement. Anyone using, modifying, or distributing this code must include the note: **"(inspired by Curlix)"**. See the [LICENSE](LICENSE) file for details.

---

**Built for developers who value simplicity, privacy, and control.**