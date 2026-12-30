# Power Automate Premium Setup Guide (Tree Mobile QA)

This guide wires **Power Automate Premium** directly into our GitHub Actions UAT & PROD mobile automation workflows (`daily_tests.yml` and `prod_daily_tests.yml`).

---

## Flow #1 — Auto-Trigger UAT Tests on New Firebase App Tester Build Email

Automatically kicks off the 5-module UAT suite within minutes whenever a new UAT build is published to Firebase App Distribution.

### Step 1: Create a GitHub Fine-Grained Personal Access Token (PAT)
1. Go to GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens**.
2. Scope it to **only** `TreeDigitalInsurance/Mobile_Automation_Testing`.
3. Grant **Repository permissions → Actions: Read and write**.
4. Copy the token (keep it private in Power Automate; never commit it to git).

### Step 2: Build the Cloud Flow in Power Automate
1. **Trigger:** *Office 365 Outlook — When a new email arrives (V3)*
   - **Folder:** `Inbox`
   - **From:** `firebase-noreply@google.com` *(or your Firebase distribution sender)*
   - **Subject Filter:** `New release` *(or `Tree` / `UAT` — match your exact Firebase email subject)*
2. **Action 1 (Premium):** *HTTP*
   - **Method:** `POST`
   - **URI:**
     ```
     https://api.github.com/repos/TreeDigitalInsurance/Mobile_Automation_Testing/actions/workflows/daily_tests.yml/dispatches
     ```
   - **Headers:**
     - `Authorization`: `Bearer <YOUR_GITHUB_PAT>`
     - `Accept`: `application/vnd.github+json`
     - `X-GitHub-Api-Version`: `2022-11-28`
     - `Content-Type`: `application/json`
   - **Body:**
     ```json
     {
       "ref": "main",
       "inputs": {
         "env": "uat",
         "skip_app_tester_update": false,
         "capture_network": true
       }
     }
     ```
3. **Action 2 (Optional):** *Microsoft Teams — Post message in a chat or channel*
   - Channel: `Mobile Automation`
   - Message: `New UAT build email detected — triggered Daily Appium Mobile Tests (5 horizontal modules) automatically!`

---

## Flow #3 — QA Metrics Trend Logger (SharePoint Excel / Power BI + PROD Alert)

Logs every UAT & PROD run into a SharePoint Excel table automatically (ready for Power BI dashboards) and sends an urgent Teams alert if PROD drops below 25 passes.

### Step 1: Create the Excel Table in SharePoint / OneDrive
Create an Excel file `Mobile_QA_Metrics.xlsx` with a formatted Table named **`QARuns`** and these exact columns:

`RunDate` | `TimestampUTC` | `Environment` | `AppVersion` | `DeviceInfo` | `Total` | `Passed` | `Failed` | `Skipped` | `Flaky` | `PassRatePct` | `Status` | `RunURL` | `CommitSHA` | `FailedTests`

### Step 2: Build the Cloud Flow in Power Automate
1. **Trigger (Premium):** *When an HTTP request is received*
   - **Who can trigger the flow:** `Anyone`
   - **Request Body JSON Schema** (paste directly):
     ```json
     {
       "type": "object",
       "properties": {
         "run_date": { "type": "string" },
         "timestamp_utc": { "type": "string" },
         "environment": { "type": "string" },
         "app_version": { "type": "string" },
         "device_info": { "type": "string" },
         "total": { "type": "integer" },
         "passed": { "type": "integer" },
         "failed": { "type": "integer" },
         "skipped": { "type": "integer" },
         "flaky": { "type": "integer" },
         "pass_rate_pct": { "type": "number" },
         "status": { "type": "string" },
         "run_url": { "type": "string" },
         "commit_sha": { "type": "string" },
         "commit_message": { "type": "string" },
         "failed_tests_summary": { "type": "string" }
       }
     }
     ```
2. **Action 1:** *Excel Online (Business) — Add a row into a table*
   - Point to `Mobile_QA_Metrics.xlsx` → Table `QARuns`.
   - Map each column to the matching dynamic content field from the HTTP trigger (`run_date`, `environment`, `app_version`, `passed`, `failed`, `pass_rate_pct`, etc.).
3. **Action 2 (Optional — PROD Incident Alert):** *Condition*
   - `environment` **is equal to** `PROD` **AND** `passed` **is less than** `25`
   - **If Yes:** *Microsoft Teams — Post message in a chat or channel* (mark Urgent + `@mention` Release/QA leads with `app_version`, `passed`/`total`, `failed_tests_summary`, and `run_url`).
4. **Save the Flow** and copy the generated **HTTP POST URL**.

### Step 3: Add the Webhook URL to GitHub Secrets
1. Open `https://github.com/TreeDigitalInsurance/Mobile_Automation_Testing/settings/secrets/actions`.
2. Click **New repository secret**:
   - **Name:** `POWER_AUTOMATE_METRICS_URL`
   - **Value:** *(paste the HTTP POST URL from Step 2)*

From the very next UAT and PROD run onward, `scripts/send_power_automate_metrics.py` will automatically populate your Excel / Power BI tracker!

---

## Flow #2 — Interactive Teams "Command Center" Buttons

Adds one-click **"Re-run Failed Modules"** and **"Run PROD Smoke Now"** buttons directly onto every daily Microsoft Teams report card (`scripts/send_teams_report.py`).

### Flow #2A: One-Click "Re-run Failed Modules"
1. **Trigger (Premium):** *When an HTTP request is received*
   - **Method:** `GET`
   - **Who can trigger the flow:** `Anyone`
2. **Action 1 (Premium):** *HTTP*
   - **Method:** `POST`
   - **URI:**
     ```
     https://api.github.com/repos/TreeDigitalInsurance/Mobile_Automation_Testing/actions/runs/@{triggerOutputs()['queries']['run_id']}/rerun-failed-jobs
     ```
   - **Headers:**
     - `Authorization`: `Bearer <YOUR_GITHUB_PAT>`
     - `Accept`: `application/vnd.github+json`
     - `X-GitHub-Api-Version`: `2022-11-28`
3. **Action 2:** *Response* (`Status Code: 200`, Body: `Triggered re-run of failed modules for GitHub Run @{triggerOutputs()['queries']['run_id']}!`)
4. **Save** and store the generated HTTP URL as GitHub Secret **`POWER_AUTOMATE_RERUN_URL`**.

### Flow #2B: One-Click "Run PROD Smoke Now"
1. **Trigger (Premium):** *When an HTTP request is received* (`Method: GET`, `Anyone`)
2. **Action 1 (Premium):** *HTTP*
   - **Method:** `POST`
   - **URI:**
     ```
     https://api.github.com/repos/TreeDigitalInsurance/Mobile_Automation_Testing/actions/workflows/prod_daily_tests.yml/dispatches
     ```
   - **Headers:** Same GitHub PAT headers as Flow #1.
   - **Body:** `{"ref":"main","inputs":{"skip_playstore_update":false}}`
3. **Action 2:** *Response* (`Status Code: 200`, Body: `Triggered Daily Production Smoke & Quote Tests on main!`)
4. **Save** and store the generated HTTP URL as GitHub Secret **`POWER_AUTOMATE_TRIGGER_PROD_URL`**.

> Once those secrets are saved, the buttons appear automatically on every daily Teams Adaptive Card!

