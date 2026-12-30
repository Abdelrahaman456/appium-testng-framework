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

---

## Flow #4 — Closed-Loop Jira Auto-Retest (`Ready for QA` → Auto-Run → Auto-Close)

Whenever a developer moves an automated `UITEST-xxx` bug to **`Ready for QA`**, Power Automate automatically runs **only that 1 failing test** on GitHub Actions. If it passes, `scripts/create_jira_bugs.py` automatically transitions the Jira ticket to **`Done`**!

### Step 1: Jira Automation Rule (or Jira Webhook)
In Jira Project **`UITEST`** → **Project Settings → Automation → Create rule**:
1. **Trigger:** *Issue transitioned* → **To status:** `Ready for QA` (or `QA Retest`)
2. **Condition:** *Issue fields condition* → `Labels` **contains any of** `auto-mobile` *(or Description contains `Automated-Test-Filter:`)*
3. **Action:** *Send web request*
   - **Web request URL:** *(paste Power Automate Flow #4 HTTP Trigger URL)*
   - **Method:** `POST`, **Content-Type:** `application/json`
   - **Custom data:**
     ```json
     {
       "issue_key": "{{issue.key}}",
       "summary": "{{issue.summary}}",
       "description": "{{issue.description}}"
     }
     ```

### Step 2: Build Flow #4 in Power Automate
1. **Trigger (Premium):** *When an HTTP request is received* (`issue_key`, `summary`, `description`).
2. **Action 1:** *Compose* (`ExtractTestFilter`) — extracts the exact `-Dtest=` filter from `Automated-Test-Filter: <Class#method>` written by `scripts/create_jira_bugs.py`:
   ```text
   trim(first(split(last(split(triggerBody()?['description'], 'Automated-Test-Filter:')), decodeUriComponent('%0A'))))
   ```
3. **Action 2 (Premium):** *HTTP* — trigger single-test UAT verification:
   - **Method:** `POST`
   - **URI:** `https://api.github.com/repos/TreeDigitalInsurance/Mobile_Automation_Testing/actions/workflows/daily_tests.yml/dispatches`
   - **Headers:** Same GitHub PAT headers as Flow #1.
   - **Body:**
     ```json
     {
       "ref": "main",
       "inputs": {
         "env": "uat",
         "test_filter": "@{outputs('ExtractTestFilter')}",
         "skip_app_tester_update": true,
         "capture_network": true
       }
     }
     ```
4. **Action 3:** *Microsoft Teams — Post message* to `Mobile Automation`:
   - `🔄 Auto-retesting @{triggerBody()?['issue_key']} (@{outputs('ExtractTestFilter')}) — Jira will auto-close to Done if it passes!`

---

## Flow #5 — Teams Power Automate Tab: `Run Mobile Tests from Teams` (UAT)

Mirrors your Web QA team's `Run Payment Tests from Teams` experience — works on **Teams Desktop & Teams Mobile** with **zero `Switch` logic** (our `daily_tests.yml` automatically maps friendly product names like `Motor`, `Medical Malpractice`, or `All Products`).

1. In your **`Mobile Automation`** Teams channel, click **`+` → Power Automate** tab → **`+ New flow` → `Instant cloud flow` → `Manually trigger a flow`**.
2. Name it **`Run Mobile Tests from Teams`** and add **1 Drop-down Input**:
   - **Input Name:** `Select Suite` (*Add an input → Text → ⋯ → Add a drop-down list of options*)
   - **Options:**
     `All Products`, `Motor`, `Travel`, `Home`, `Pet`, `Income`, `Medical Malpractice`, `Domestic Worker`, `Individual Health`, `Family Health`, `Payment Validation`, `Claims`, `Support & Localization`, `SMEs`, `Auth & Profile`
3. **Action 1 (Premium):** *HTTP*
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
         "test_filter": "@{triggerBody()['text']}",
         "skip_app_tester_update": false,
         "capture_network": true
       }
     }
     ```
4. **Action 2:** *Microsoft Teams — Post message in a chat or channel* (`Mobile Automation` channel):
   - `🚀 Mobile UAT Automation triggered from Teams | Suite: @{triggerBody()['text']}`
5. **Share** the flow with your QA teammates as **Run-only users** so everyone in `Mobile Automation` can click **Run flow** from the Teams tab!

*(Optional: `docs/teams_run_product_card.json` is also included if you later want an inline Adaptive Card bot.)*

---

## Flow #6 — Browser-Viewable Failure Screenshots & `network_tab.html` in SharePoint

Uploads failure PNGs, `network_tab.html`, and `daily_report.md` directly into a dated SharePoint folder and adds a **"View Screenshots in SharePoint"** button onto the daily Teams Adaptive Card.

1. **Trigger (Premium):** *When an HTTP request is received* (`Anyone`)
   - **Request Body JSON Schema:**
     ```json
     {
       "type": "object",
       "properties": {
         "folder_path": { "type": "string" },
         "file_name": { "type": "string" },
         "content_base64": { "type": "string" },
         "size_bytes": { "type": "integer" }
       }
     }
     ```
2. **Action 1:** *SharePoint — Create file*
   - **Site Address:** Your QA SharePoint site
   - **Folder Path:** `/Shared Documents/@{triggerBody()?['folder_path']}`
   - **File Name:** `@{triggerBody()?['file_name']}`
   - **File Content:** `@{base64ToBinary(triggerBody()?['content_base64'])}`
3. **Action 2 (Premium):** *Response* (`Status Code: 200`, `Content-Type: application/json`)
   - **Body:**
     ```json
     {
       "folder_url": "https://<YOUR_TENANT>.sharepoint.com/sites/<YOUR_SITE>/Shared%20Documents/@{triggerBody()?['folder_path']}"
     }
     ```
4. **Save** and add the generated HTTP POST URL as GitHub Secret **`POWER_AUTOMATE_SHAREPOINT_UPLOAD_URL`**.
   - `scripts/upload_artifacts_power_automate.py` runs right before `send_teams_report.py` on both UAT and PROD, saves the returned `folder_url`, and automatically adds the **"View Screenshots in SharePoint"** button to the Teams card!


