<div align="center">

# Beyond Passwords — Secure Online Banking

**Multi-factor authenticated online banking built with Flask, MySQL, and Twilio Verify.**  
Role-based portals · Staged MFA sessions · Cryptographic HMAC receipts · External ACH linking · Domestic Fedwire origination

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Flask 3.0](https://img.shields.io/badge/Flask-3.0.3-000000?style=for-the-badge&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![MySQL](https://img.shields.io/badge/MySQL-8+-4479A1?style=for-the-badge&logo=mysql&logoColor=white)](https://www.mysql.com/)
[![Twilio Verify](https://img.shields.io/badge/Twilio-Verify_SMS-F22F46?style=for-the-badge&logo=twilio&logoColor=white)](https://www.twilio.com/verify)
[![Deployed on Vercel](https://img.shields.io/badge/Deploy-Vercel-000000?style=for-the-badge&logo=vercel&logoColor=white)](https://vercel.com/)

[Features](#-key-features) · [Architecture](#-architecture) · [Quick Start](#-quick-start-local) · [Environment Variables](#-environment-variables) · [API Overview](#-api-overview) · [Deploy on Vercel](#-deploying-on-vercel) · [Roadmap](#-roadmap)

</div>

---

## Overview

**Beyond Passwords** is a full-stack capstone banking application focused on strengthening online banking beyond single-factor passwords. It pairs bcrypt password hashing and Twilio SMS OTP verification with strict role-based dashboards (`customer`, `tier1`, `tier2`, `admin`), parameterized SQL queries, HMAC-signed transfer receipts, and modular payment rails for ACH account linking and domestic Fedwire transfers.

---

## ✨ Key Features

| Area | Capabilities |
| :--- | :--- |
| **Authentication & MFA** | Bcrypt password hashing, staged `pending_*` sessions (no access until OTP succeeds), Twilio Verify SMS OTP, dedicated `/OTPAccess` step-up check, `HttpOnly` + `SameSite=Lax` + env-configurable `Secure` cookies |
| **Role-Based Portals** | Dedicated dashboards for **Customers** (`/customer_dash`), **Tier 1 Employees** (`/tier1`), **Tier 2 Employees** (`/tier2`), and **Administrators** (`/admin`) with server-side route & tier guards |
| **Core Banking** | Checking/savings/credit accounts, fund transfers & requests, deposits & withdrawals, cashier's cheques (with HMAC receipt verification preventing double-deposit), appointments, and profile update approval workflows |
| **SQL & Integrity Hardening** | 100% parameterized queries across `customer.py` and `employee.py`, env-configured `SSN_SALT` & `RECEIPT_SECRET`, HMAC-SHA256 transaction receipts, `POST`-only state-mutating endpoints |
| **External ACH Linking** | Micro-deposit & prenote verification with HMAC-protected challenge amounts, link lifecycle controls (`pause`/`resume`/`close`/`lock`), push/pull ACH, returns, and settlement (`utility/link.py`) |
| **Domestic Fedwire** | ABA routing checksum validation, business-day & cutoff clock, injectable OFAC watchlist screening, IMAD/OMAD identifiers, flat fee policy, and dual-control release for high-value wires (`utility/wire.py`) |
| **Operations & Diagnostics** | Structured logging with `/tmp` fallback on serverless hosts, safe `GET /health` config/connectivity probe (booleans only — zero secret exposure), and admin log download (`/getSystemLogs`) |

---

## 🏗 Architecture

```mermaid
flowchart LR
    Browser["Browser (HTML / CSS / Vanilla JS)"] --> API["Flask App (app.py / api/index.py)"]
    API --> Auth["Auth & MFA Gate (Twilio Verify + bcrypt)"]
    API --> Core["Core Models (customer.py / employee.py)"]
    API --> Link["ACH Linking Service (utility/link.py)"]
    API --> Wire["Fedwire Service (utility/wire.py)"]
    API --> Receipts["HMAC-SHA256 Receipts (utility/crypto_receipt.py)"]
    Core --> MySQL[("MySQL Database")]
    Link --> LinkDB[("SQLite WAL / Memory")]
    Wire --> WireDB[("SQLite WAL / Memory")]
```

### Staged MFA Login Flow

```mermaid
sequenceDiagram
    participant U as User
    participant F as Flask Backend
    participant T as Twilio Verify
    participant D as Role Dashboard

    U->>F: POST /login (userid, password, usertype)
    F->>F: Verify bcrypt hash (do NOT grant session yet)
    F->>T: Send SMS OTP to registered phone
    T-->>U: SMS verification code
    F-->>U: Store pending_userid & redirect to /otp_page
    U->>F: POST /verify-otp (otp_code)
    F->>T: Check verification code
    T-->>F: status = "approved"
    F->>F: Promote pending_* to userid, usertype, mfa_verified=true
    F-->>D: Redirect to /customer_dash, /tier1, /tier2, or /admin
```

---

## 📁 Project Structure

```text
BeyondPasswordsSecureOnlineBanking/
├── api/
│   └── index.py                # Vercel serverless entrypoint exporting Flask app
├── app.py                      # Main Flask server, auth/MFA, core routes & wiring (43 routes)
├── customer.py                 # Parameterized MySQL customer & transaction operations
├── employee.py                 # Parameterized MySQL employee, approval & admin operations
├── create_database.py          # Initializes MySQL schema (7 tables)
├── otp.py                      # PyOTP TOTP helper interface
├── utility/
│   ├── crypto_receipt.py       # Lazy HMAC-SHA256 receipts & transfer success check
│   ├── encrypt.py              # bcrypt password helpers & env-salted SSN hashing
│   ├── link.py                 # External ACH account linking & verification (15 routes)
│   └── wire.py                 # Domestic Fedwire origination & dual-control (16 routes)
├── templates/                  # Login, OTP, Customer, Tier 1, Tier 2 & Admin HTML views
├── static/
│   ├── css/                    # Page-specific stylesheets
│   └── main_js/                # Same-origin ('/') fetch clients for each portal
├── tests/                      # 31 unittest modules (auth, routes, money, link, wire, Vercel)
├── env.example                 # Safe environment variable template (never commit .env)
├── requirements.txt            # Python runtime dependencies (Vercel & local)
├── package.json                # Node.js 26.x engine pin for Vercel + jsdom dev dependency
├── vercel.json                 # Vercel rewrite config -> /api/index
└── railway.json                # Optional Railway deployment config
```

---

## 🚀 Quick Start (Local)

### Prerequisites
- **Python 3.12+**
- **MySQL 8+** running locally (or a hosted cloud MySQL instance)
- **Twilio Verify** service (SID, Account SID, Auth Token) for SMS OTP

### 1. Clone & create a virtual environment

```bash
git clone https://github.com/Jayanth-stack/BeyondPasswordsSecureOnlineBanking.git
cd BeyondPasswordsSecureOnlineBanking

python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure environment variables

```bash
cp env.example .env
```

Edit `.env` with your MySQL credentials, Twilio Verify keys, and strong random secrets (`SECRET_KEY`, `RECEIPT_SECRET`, `SSN_SALT`, `LINK_CHALLENGE_SECRET`).

> For local HTTP testing (`http://127.0.0.1:5000`), set `SESSION_COOKIE_SECURE=false` in `.env` so browsers send session cookies over HTTP.

### 3. Initialize the MySQL database

```sql
mysql -u root -p
CREATE DATABASE bankingapplication;
CREATE USER 'bankuser'@'localhost' IDENTIFIED BY 'strong-password';
GRANT ALL PRIVILEGES ON bankingapplication.* TO 'bankuser'@'localhost';
FLUSH PRIVILEGES;
EXIT;
```

Create the schema (`Employees`, `Customers`, `Accounts`, `Transactions`, `Updateinfo`, `Appointments`, `Cheque`):

```bash
python create_database.py
```

### 4. Run the application

```bash
flask --app app run --debug
```

Open `http://127.0.0.1:5000/` (and verify setup at `http://127.0.0.1:5000/health`).

---

## ⚙ Environment Variables

| Variable | Required | Default | Purpose |
| :--- | :---: | :--- | :--- |
| `SECRET_KEY` | Yes | Random ephemeral | Flask session signing key |
| `SESSION_COOKIE_SECURE` | No | `true` | Mark session cookies HTTPS-only; aligns redirect scheme (`https`/`http`) |
| `RECEIPT_SECRET` | Yes | — | HMAC-SHA256 signing key for transfer receipts |
| `SSN_SALT` | Yes | — | Salt used for SHA-256 SSN hashing in `utility/encrypt.py` |
| `LINK_CHALLENGE_SECRET` | Yes | Random file | HMAC secret protecting ACH micro-deposit challenge amounts |
| `DB_HOST` | Yes | — | MySQL host |
| `DB_PORT` | No | `3306` | MySQL port |
| `DB_USER` | Yes | — | MySQL username |
| `DB_PASSWORD` | Yes | — | MySQL password |
| `DB_NAME` | Yes | — | MySQL database name (e.g., `bankingapplication`) |
| `TWILIO_ACCOUNT_SID` | For OTP | — | Twilio account SID |
| `TWILIO_AUTH_TOKEN` | For OTP | — | Twilio auth token |
| `TWILIO_VERIFY_SID` | For OTP | — | Twilio Verify service SID |
| `BANK_LOG_FILE` | No | `SystemLogs/bank.log` (`/tmp/bank.log` on Vercel) | Application log file path |
| `LINK_ENABLED` | No | `true` | Enable/disable external ACH linking routes |
| `LINK_ALLOW_CREDIT` | No | `false` | Allow ACH linking for credit accounts |
| `LINK_MAX_LINKS` | No | `5` | Maximum linked external accounts per customer |
| `LINK_STORE` / `LINK_DB` | No | `sqlite` / `SystemLogs/link.sqlite` (`/tmp/link.sqlite` on Vercel) | Storage backend (`sqlite` or `memory`) |
| `WIRE_STORE` / `WIRE_DB` | No | `sqlite` / `SystemLogs/wire.sqlite` (`/tmp/wire.sqlite` on Vercel) | Storage backend (`sqlite` or `memory`) |

---

## ☁ Deploying on Vercel

This repository is pre-configured for Vercel via [`vercel.json`](vercel.json), [`api/index.py`](api/index.py), and [`package.json`](package.json) (`engines.node: "26.x"`).

1. Import the repository in **Vercel** and ensure **Node.js Version** is set to `26.x` in **Settings → Build and Deployment**.
2. Add the required variables from the table above under **Settings → Environment Variables** (pointing `DB_HOST` to a publicly reachable MySQL database).
3. Deploy — Vercel installs dependencies from `requirements.txt` using Python 3.12 and routes all requests to `api/index.py`.
4. Verify at `https://<your-deployment>/health`. The response reports safe booleans only (`db_configured`, `customer_db_connected`, `employee_db_connected`, `twilio_configured`, and `secrets_configured`).

> **Serverless note:** When `VERCEL` is set, log files and SQLite stores automatically fall back to `/tmp/...`, which is ephemeral across cold starts. For durable production storage of ACH links and wire records, back those stores with your managed database (or deploy the container via [`railway.json`](railway.json)).

---

## 📡 API Overview

All state-mutating endpoints accept `POST` only (returning `405` on `GET`).

<details>
<summary><strong>Auth, UI Pages & Diagnostics</strong></summary>

| Method | Route | Description |
| :--- | :--- | :--- |
| `GET` | `/`, `/otp_page`, `/customer_dash`, `/tier1`, `/tier2`, `/admin` | Role UI pages |
| `GET` | `/health` | Safe boolean configuration & DB connectivity check |
| `POST` | `/registerCustomer`, `/registerEmployee` | Register new customer or employee |
| `POST` | `/login` | Verify password & trigger Twilio SMS OTP (sets `pending_*` session) |
| `POST` | `/verify-otp` | Verify login OTP & promote to authenticated session |
| `POST` | `/OTPAccess` | JSON step-up / password-reset OTP verification |
| `POST` | `/sendOTP`, `/resetPassword`, `/logout` | OTP resend, password reset & session clear |

</details>

<details>
<summary><strong>Core Banking & Administration</strong></summary>

| Method | Route | Description |
| :--- | :--- | :--- |
| `POST`/`GET` | `/loadCustomer`, `/loadEmployee` | Load dashboard snapshots |
| `POST` | `/openNewAccount`, `/fundTransfer`, `/requestFunds` | Account creation & transfers |
| `POST` | `/depositAmount`, `/withdrawAmount` | Deposits & withdrawals |
| `POST` | `/approveRequest`, `/approveRequestEmp`, `/denyRequest` | Customer & staff transaction approvals/denials |
| `POST` | `/getCashierCheque`, `/depositCheck` | Issue & deposit cashier's cheques (HMAC receipt protected) |
| `POST`/`GET` | `/getTransactionHistory`, `/getChequeList`, `/getAppointmentList` | Customer read endpoints |
| `POST` | `/makeAppointment`, `/updateInfo` | Appointments & profile update requests |
| `POST` | `/approveUpdateInfo`, `/denyUpdateInfo` | Tier 2+ / Admin profile update review |
| `POST`/`GET` | `/getCustomer`, `/getEmployee`, `/getSystemLogs` | Staff lookups & admin log download |
| `POST` | `/modifyCustomer`, `/modifyEmployee`, `/updateEmployee` | Staff PII updates |
| `POST` | `/deactivateAccount`, `/deactivateCustomer`, `/deactivateEmployee` | Account & user deactivation |

</details>

<details>
<summary><strong>External ACH Linking (15 routes — <code>utility/link.py</code>)</strong></summary>

`/listLinkedAccounts`, `/addLinkedAccount`, `/confirmLinkedAccount`, `/resendLinkedChallenge`, `/pauseLinkedAccount`, `/resumeLinkedAccount`, `/closeLinkedAccount`, `/forceVerifyLinkedAccount`, `/acceptPrenote`, `/rejectPrenote`, `/pushToLinked`, `/pullFromLinked`, `/listLinkedAch`, `/returnLinkedAch`, `/settleLinkedAch`

</details>

<details>
<summary><strong>Domestic Fedwire Origination (16 routes — <code>utility/wire.py</code>)</strong></summary>

`/listWires`, `/listWireBeneficiaries`, `/addWireBeneficiary`, `/pauseWireBeneficiary`, `/resumeWireBeneficiary`, `/archiveWireBeneficiary`, `/previewWire`, `/sendWire`, `/cancelWire`, `/releaseWire`, `/rejectWire`, `/completeWire`, `/recallWire`, `/overrideOfac`, `/waiveWireFee`, `/runDueWires`

</details>

---

## 🧪 Testing

Run the core verified regression suite (220 tests covering security baseline, Vercel cold start, auth, transfers, cheques, ACH linking, and Fedwire):

```bash
BANK_LOG_FILE=/tmp/bank-test.log python -m unittest \
  tests.test_vercel_config \
  tests.test_security_baseline_fixes \
  tests.test_session_auth_regressions \
  tests.test_auth_routes \
  tests.test_cheque_deposit \
  tests.test_fund_transfers \
  tests.test_encrypt \
  tests.test_crypto_receipt \
  tests.test_otp \
  tests.test_phone \
  tests.test_link \
  tests.test_link_routes \
  tests.test_link_contracts \
  tests.test_link_app_wiring \
  tests.test_wire \
  tests.test_wire_routes
```

> **Note:** Several older characterization test modules in `tests/` were originally written to lock in pre-hardening bugs (hardcoded credentials, SQL string interpolation, mutating `GET` routes, pre-OTP session bypasses) and are slated for cleanup.

---

## 🛡 Security Highlights

- Secrets, local TLS certs (`cert/`), session files (`flask_session/`), and logs (`*.log`) are excluded from git via `.gitignore`.
- Every SQL statement in `customer.py` and `employee.py` uses bind parameters (`%s`).
- Authentication enforces two distinct session stages (`pending_userid` → `userid` + `mfa_verified`) and fails closed if SMS delivery fails.
- `/approveRequestEmp` validates both session role and active employee tier before executing transfers.
- All state-mutating endpoints reject `GET` requests with `405 Method Not Allowed`.
- `deposit_check()` validates signed HMAC receipt dicts via `is_successful_transfer()` so cheques cannot be re-deposited.

---

## 🔮 Roadmap

Planned evolution from **Beyond Passwords** into **AI-Secured Adaptive Banking**:

- **Structured Transaction Ledger:** Replace concatenated HTML transaction history strings with normalized queryable rows.
- **Adaptive Risk-Based MFA:** Score logins and transfers (amount anomaly, velocity, new beneficiary, device/time signals) to dynamically trigger step-up OTP or Tier 2 dual-control holds.
- **AI-Enhanced OFAC & AML Screening:** Upgrade exact watchlist checks in `utility/wire.py` with fuzzy/phonetic matching and LLM-generated alert summaries for staff review.
- **Security & Compliance Copilot:** Add a RAG + tool-calling assistant for Tier 2/Admin staff to investigate audit trails and pending high-risk transfers.
- **Customer Finance Assistant:** Session-scoped, read-only natural-language Q&A over a user's own accounts and spending (with explicit MFA confirmation before any money-moving action).
- **Persistent Serverless Storage:** Move ACH link and wire records from SQLite into MySQL/Postgres for full durability on serverless hosts.

---

<div align="center">

Built as a capstone project by a team of 4 focused on making online banking safer — beyond passwords.

</div>
