# CIA BOT CONTROLLER

A local web-based graphical controller built with **Python Flask**, **HTML**, **CSS**, and **Vanilla JavaScript** around your existing **Playwright** automation (`bot.py`) for monitoring and booking CIA examination slots on the Saveetha Academic Events portal.

> **Security & Ethics Notice**: This controller never collects, stores, or auto-fills your college login credentials, and never bypasses CAPTCHAs, authentication gates, or website security controls. You log in manually inside Chrome.

---

## Project Folder Structure

```text
CIA-BOT-CONTROLLER/
│
├── .venv/               # Local Python virtual environment (ignored by git)
├── app.py               # Flask local bridge server, API routes, SSE log stream
├── bot.py               # Playwright automation logic with dynamic configuration
├── index.html           # Dark-and-blue web control dashboard
├── requirements.txt     # Python package dependencies (Flask, playwright)
├── ruff.toml            # Ruff linter configuration
├── README.md            # Project documentation and local run guide
│
├── css/
│   └── style.css        # Responsive dark-and-blue dashboard styling
│
└── js/
    └── script.js        # Frontend configuration, SSE log viewer, and API calls
```

---

## Prerequisites

- **Operating System**: Windows 10 / 11
- **Python**: Python 3.13+ installed and added to `PATH`
- **Editor**: Visual Studio Code (recommended)
- **Browser Runtime**: Playwright Chromium (installed during setup)

---

## Installation Instructions (Windows / VS Code)

1. **Open the Project in VS Code**
   - Open VS Code.
   - Click **File -> Open Folder...** and select `c:\web development\CIA-BOT-CONTROLLER`.
   - Open the integrated terminal by pressing **`Ctrl + \``** (or **Terminal -> New Terminal**).

2. **Activate the Existing Virtual Environment (`.venv`)**
   ```powershell
   .\.venv\Scripts\Activate.ps1
   ```
   > **If PowerShell blocks script execution** (`running scripts is disabled on this system`), run this once for the current terminal session and then activate again:
   > ```powershell
   > Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
   > .\.venv\Scripts\Activate.ps1
   > ```
   > Alternatively, you can skip activation and invoke `.\.venv\Scripts\python.exe` and `.\.venv\Scripts\pip.exe` directly.

   *(If `.venv` does not exist on a fresh machine, create it first with `python -m venv .venv`.)*

3. **Install Python Dependencies (if needed)**
   ```powershell
   pip install -r requirements.txt
   ```

4. **Install Playwright Chromium (if needed)**
   ```powershell
   playwright install chromium
   ```

---

## Startup Instructions

1. Ensure you are in `CIA-BOT-CONTROLLER` with `.venv` active (or use `.\.venv\Scripts\python.exe`).
2. Start the local Flask bridge server:
   ```powershell
   python app.py
   ```
3. Wait until you see Flask listening on `http://127.0.0.1:5000`.
4. Open your web browser (Chrome or Edge) and go to:
   ```text
   http://127.0.0.1:5000
   ```

---

## How to Use the Dashboard

1. **Configure Target Slot**
   - **Exam Name**: e.g. `CIA-I EXAM`
   - **Exam Date**: e.g. `November 16, 2026` (automatically matched as `Nov 16, 2026` on the portal; calendar button also supported)
   - **Start Time / End Time**: e.g. `08:00 AM` and `09:00 AM` (automatically converted to exact portal format, e.g. `8:00 a.m. - 9:00 a.m.` or `3:00 p.m. - 4:29 p.m.`)
   - **Purpose**: e.g. `Academic`
   - **Checking Interval**: e.g. `1` second (minimum `0.1` seconds)

2. **Start the Bot**
   - Click **Start Bot**.
   - A visible Chrome window opens to the college event-booking URL.
   - The dashboard status changes to **Running** and displays **Waiting for manual login**.

3. **Log In Manually & Confirm**
   - Enter your college credentials inside the Chrome window (including any OTP or CAPTCHA if prompted).
   - Confirm you have reached the Academic Events booking page in Chrome.
   - Return to the dashboard and click **Login Completed – Start Monitoring**.

4. **Monitor Live Status & Logs**
   - **Bot Status Dashboard** updates **Checks Performed**, **Selected Exam**, **Selected Date**, **Selected Time**, **Current Activity**, and **Booking Result** in real time.
   - **Live Activity Logs** streams timestamped bot messages over Server-Sent Events (`/api/stream`).
   - When `Book Now` or `Join Waitlist` is clicked, the bot inspects the page response and card state before reporting **`Booking confirmed.`** or **`Waitlist joined.`**.
   - After a confirmed booking or waitlist join, monitoring stops automatically while Chrome stays open so you can visually verify your slot. Click **Close Browser** on the dashboard when finished.

5. **Stop the Bot & Shut Down Safely**
   - To stop monitoring or cancel login wait at any time, click **Stop Bot**. This safely terminates checks and closes the bot's Chrome session.
   - Click **Reset Configuration** (only available while stopped) to restore default inputs.
   - To shut down the Flask server completely, go to the VS Code terminal running `python app.py` and press **`Ctrl + C`**.

---

## Troubleshooting

- **`.venv\Scripts\Activate.ps1` blocked by execution policy**
  - Run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` before activating, or run `.\.venv\Scripts\python.exe app.py` directly.
- **Port `5000` is already in use**
  - Close any other terminal running `app.py` or another service listening on port `5000`, then run `python app.py` again.
- **`Executable doesn't exist` / Playwright browser missing**
  - Run `.\.venv\Scripts\playwright.exe install chromium` inside `CIA-BOT-CONTROLLER`.
- **`Bot is already running` (`409` error)**
  - Only one bot session can run at a time. Click **Stop Bot** before starting a new run or resetting configuration.
- **`Booking confirmation not detected.`**
  - The button click did not produce a detectable confirmation alert or `Booked` / `Waitlisted` card status. Check the open Chrome window manually; the bot refuses to fake success and continues monitoring until stopped.
- **Live logs show `Reconnecting...`**
  - Verify `python app.py` is still running in VS Code. The frontend automatically polls `/api/status` if SSE drops and reconnects when the server returns.

---

## Known Limitations

- **Local Development Server Only**: Uses Flask's built-in local server bound to `127.0.0.1:5000` (not hardened or configured for remote/public deployment).
- **Single-Slot Monitoring per Run**: Monitors one configured exam, date, and start–end time window per session.
- **Fresh Manual Login per Bot Session**: Because passwords and session cookies are never saved, you must log in manually each time **Start Bot** opens Chrome.
- **Live Portal Not Exercised in Automated Tests**: Automated browser tests verify UI, API, login-wait, confirmation verification, and shutdown against a local mock portal; live portal DOM changes on `learner.saveetha.in` could affect card/notice matching until verified manually.
