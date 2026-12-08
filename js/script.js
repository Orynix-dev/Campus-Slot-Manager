(() => {
  const DEFAULT_VALUES = {
    exam_name: "CIA-I EXAM",
    exam_date: "November 16, 2026",
    start_time: "08:00",
    end_time: "09:00",
    room_number: "Any Room",
    purpose: "Academic",
    checking_interval: "1",
  };
  const ALLOWED_ROOMS = new Set(["Any Room", "1851", "1852", "4851", "4731", "4852"]);

  const MONTHS_FULL = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
  ];
  const MONTHS_ABBR = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
  ];

  // Form elements
  const configForm = document.getElementById("configForm");
  const examNameInput = document.getElementById("examName");
  const roomNumberInput = document.getElementById("roomNumber");
  const examDateInput = document.getElementById("examDate");
  const startTimeInput = document.getElementById("startTime");
  const endTimeInput = document.getElementById("endTime");
  const purposeInput = document.getElementById("purpose");
  const checkIntervalInput = document.getElementById("checkInterval");
  const presetChips = document.querySelectorAll(".chip-btn[data-interval]");

  // Native date picker
  const datePickerBtn = document.getElementById("datePickerBtn");
  const nativeDatePicker = document.getElementById("nativeDatePicker");

  // Preview indicators
  const datePreviewTag = document.getElementById("datePreviewTag");
  const slotPreviewBox = document.getElementById("slotPreviewBox");
  const timePreviewValue = document.getElementById("timePreviewValue");

  // Action buttons
  const startBtn = document.getElementById("startBtn");
  const stopBtn = document.getElementById("stopBtn");
  const resetBtn = document.getElementById("resetBtn");
  const confirmLoginBtn = document.getElementById("confirmLoginBtn");
  const closeBrowserBtn = document.getElementById("closeBrowserBtn");
  const clearLogsBtn = document.getElementById("clearLogsBtn");

  // Contextual banners & alerts
  const loginPromptCard = document.getElementById("loginPromptCard");
  const browserOpenCard = document.getElementById("browserOpenCard");
  const alertBanner = document.getElementById("alertBanner");
  const alertMessage = document.getElementById("alertMessage");
  const alertIcon = document.getElementById("alertIcon");
  const alertCloseBtn = document.getElementById("alertCloseBtn");

  // Topbar & Dashboard status fields
  const connectionPill = document.getElementById("connectionPill");
  const connectionText = document.getElementById("connectionText");
  const topStatusPill = document.getElementById("topStatusPill");
  const topStatusText = document.getElementById("topStatusText");
  const phaseBadge = document.getElementById("phaseBadge");

  const statusBotText = document.getElementById("statusBotText");
  const statusDot = document.getElementById("statusDot");
  const statusChecks = document.getElementById("statusChecks");
  const statusExam = document.getElementById("statusExam");
  const statusDate = document.getElementById("statusDate");
  const statusTime = document.getElementById("statusTime");
  const statusRoom = document.getElementById("statusRoom");
  const statusResult = document.getElementById("statusResult");
  const statusActivity = document.getElementById("statusActivity");

  // Logs
  const logContainer = document.getElementById("logContainer");
  const logEmptyState = document.getElementById("logEmptyState");
  const autoScrollToggle = document.getElementById("autoScrollToggle");

  let lastLogId = 0;
  let eventSource = null;
  let fallbackPollTimer = null;
  let alertTimer = null;
  let defaultsSupportRooms = null;
  let defaultsCheckInFlight = false;
  let defaultsRetryTimer = null;
  let lastDefaultsRetryMs = 0;
  let statusHasRoomField = null;
  let outdatedBackendLocked = false;
  let hardMismatchLocked = false;
  let desktopWarningShown = false;
  let lastSnapshot = null;

  function isBackendRoomCapable() {
    return (
      defaultsSupportRooms === true &&
      statusHasRoomField === true &&
      !hardMismatchLocked
    );
  }

  function scheduleDefaultsRetry(delayMs = 1000) {
    if (defaultsRetryTimer || defaultsSupportRooms !== null) return;
    defaultsRetryTimer = setTimeout(() => {
      defaultsRetryTimer = null;
      if (defaultsSupportRooms === null) {
        lastDefaultsRetryMs = Date.now();
        verifyBackendCapabilities();
      }
    }, delayMs);
  }

  function maybeShowDesktopWarning(desktopName) {
    if (desktopWarningShown || outdatedBackendLocked || hardMismatchLocked) return;
    desktopWarningShown = true;
    const deskLabel = desktopName ? ` (${desktopName})` : "";
    showAlert(
      `Hidden/non-interactive desktop detected${deskLabel}: Chrome opened by this server may not appear on your screen. Start '.venv\\Scripts\\python.exe app.py' from your own visible terminal instead.`,
      "warning",
      0
    );
  }

  function markOutdatedBackend(reason, hardLock = false) {
    outdatedBackendLocked = true;
    if (hardLock) {
      hardMismatchLocked = true;
    }
    startBtn.disabled = true;
    if (statusRoom) {
      statusRoom.textContent = "Restart Required";
    }
    showAlert(
      reason ||
        "Backend update required: the active Flask server is outdated and does not support Room Selection. Stop old python app.py processes and restart it cleanly.",
      "error",
      0
    );
  }

  function showAlert(message, type = "info", durationMs = 6000) {
    if (alertTimer) {
      clearTimeout(alertTimer);
      alertTimer = null;
    }

    const icons = {
      info: "ℹ",
      success: "✓",
      warning: "⚠",
      error: "✕",
    };

    alertBanner.className = `alert-banner alert-${type}`;
    alertIcon.textContent = icons[type] || "ℹ";
    alertMessage.textContent = message;

    if (durationMs > 0) {
      alertTimer = setTimeout(() => {
        alertBanner.classList.add("hidden");
      }, durationMs);
    }
  }

  function hideAlert() {
    alertBanner.classList.add("hidden");
  }

  alertCloseBtn.addEventListener("click", hideAlert);

  // Date & Time Client-side Format Preview (mirrors bot.py formatting)
  function parseDatePreview(raw) {
    const cleaned = (raw || "").trim().replace(/\s+/g, " ");
    if (!cleaned) return { ok: false, text: "Enter exam date" };

    const validateCalDate = (y, m, d) => {
      if (m < 1 || m > 12 || d < 1 || d > 31) return false;
      const dt = new Date(y, m - 1, d);
      return dt.getFullYear() === y && dt.getMonth() === m - 1 && dt.getDate() === d;
    };

    // YYYY-MM-DD
    const iso = cleaned.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
    if (iso) {
      const y = Number(iso[1]);
      const m = Number(iso[2]);
      const d = Number(iso[3]);
      if (validateCalDate(y, m, d)) {
        return { ok: true, text: `${MONTHS_ABBR[m - 1]} ${d}, ${y}` };
      }
    }

    // Month DD, YYYY
    const stripped = cleaned.replace(/\b(\d{1,2})(st|nd|rd|th)\b/gi, "$1").replace(/\bSept\.?\b/gi, "Sep");
    const monthNames = [...MONTHS_FULL, ...MONTHS_ABBR].map((m) => m.toLowerCase());
    const mdy = stripped.match(/^([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})$/);
    if (mdy) {
      const idxRaw = monthNames.indexOf(mdy[1].toLowerCase());
      const monthIdx = idxRaw >= 0 ? idxRaw % 12 : -1;
      const d = Number(mdy[2]);
      const y = Number(mdy[3]);
      if (monthIdx >= 0 && validateCalDate(y, monthIdx + 1, d)) {
        return { ok: true, text: `${MONTHS_ABBR[monthIdx]} ${d}, ${y}` };
      }
    }

    const dmy = stripped.match(/^(\d{1,2})\s+([A-Za-z]+)\.?\s+(\d{4})$/);
    if (dmy) {
      const idxRaw = monthNames.indexOf(dmy[2].toLowerCase());
      const monthIdx = idxRaw >= 0 ? idxRaw % 12 : -1;
      const d = Number(dmy[1]);
      const y = Number(dmy[3]);
      if (monthIdx >= 0 && validateCalDate(y, monthIdx + 1, d)) {
        return { ok: true, text: `${MONTHS_ABBR[monthIdx]} ${d}, ${y}` };
      }
    }

    const slash = stripped.match(/^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$/);
    if (slash) {
      let d = Number(slash[1]);
      let m = Number(slash[2]);
      const y = Number(slash[3]);
      if (m > 12 && d <= 12) {
        [d, m] = [m, d];
      }
      if (validateCalDate(y, m, d)) {
        return { ok: true, text: `${MONTHS_ABBR[m - 1]} ${d}, ${y}` };
      }
    }

    return { ok: false, text: "Unrecognized date format" };
  }

  function parseTimePreview(raw) {
    const cleaned = (raw || "").trim().replace(/\s+/g, " ");
    if (!cleaned) return null;

    const norm = cleaned.replace(/\b([ap])\.?\s*m\.?\b/gi, (_, p) => `${p.toLowerCase()}m`);
    const m12 = norm.match(/^(\d{1,2})(?::(\d{2}))?\s*(am|pm)$/i);
    if (m12) {
      const hour = Number(m12[1]);
      const minute = Number(m12[2] || 0);
      const ampm = m12[3].toLowerCase();
      if (hour < 1 || hour > 12 || minute < 0 || minute > 59) return null;
      const period = ampm === "am" ? "a.m." : "p.m.";
      const h24 = (hour === 12 ? 0 : hour) + (ampm === "pm" ? 12 : 0);
      return {
        formattedLong: `${hour}:${String(minute).padStart(2, "0")} ${period}`,
        formattedShort: minute === 0 ? `${hour} ${period}` : `${hour}:${String(minute).padStart(2, "0")} ${period}`,
        minutes: h24 * 60 + minute,
      };
    }

    const m24 = norm.match(/^(\d{1,2}):(\d{2})$/);
    if (m24) {
      const h24 = Number(m24[1]);
      const minute = Number(m24[2]);
      if (h24 < 0 || h24 > 23 || minute < 0 || minute > 59) return null;
      const isAm = h24 < 12;
      const h12 = h24 % 12 === 0 ? 12 : h24 % 12;
      const period = isAm ? "a.m." : "p.m.";
      return {
        formattedLong: `${h12}:${String(minute).padStart(2, "0")} ${period}`,
        formattedShort: minute === 0 ? `${h12} ${period}` : `${h12}:${String(minute).padStart(2, "0")} ${period}`,
        minutes: h24 * 60 + minute,
      };
    }

    return null;
  }

  function buildTimePreviewString(startParsed, endParsed) {
    const shortRange = `${startParsed.formattedShort} - ${endParsed.formattedShort}`;
    const longRange = `${startParsed.formattedLong} - ${endParsed.formattedLong}`;
    return shortRange === longRange ? longRange : `${shortRange} / ${longRange}`;
  }

  function updateFormatPreviews() {
    const dRes = parseDatePreview(examDateInput.value);
    if (dRes.ok) {
      datePreviewTag.textContent = `Portal: ${dRes.text}`;
      datePreviewTag.classList.remove("invalid");
    } else {
      datePreviewTag.textContent = dRes.text;
      datePreviewTag.classList.add("invalid");
    }

    const startParsed = parseTimePreview(startTimeInput.value);
    const endParsed = parseTimePreview(endTimeInput.value);

    if (!startParsed || !endParsed) {
      slotPreviewBox.classList.add("invalid");
      timePreviewValue.textContent = "Select valid Start & End Time";
      return;
    }

    if (endParsed.minutes <= startParsed.minutes) {
      slotPreviewBox.classList.add("invalid");
      timePreviewValue.textContent = "End Time must be after Start Time";
      return;
    }

    slotPreviewBox.classList.remove("invalid");
    timePreviewValue.textContent = buildTimePreviewString(startParsed, endParsed);
  }

  function syncIntervalChips() {
    const val = String(checkIntervalInput.value).trim();
    presetChips.forEach((chip) => {
      chip.classList.toggle("active", chip.dataset.interval === val);
    });
  }

  examDateInput.addEventListener("input", updateFormatPreviews);
  startTimeInput.addEventListener("input", updateFormatPreviews);
  startTimeInput.addEventListener("change", updateFormatPreviews);
  endTimeInput.addEventListener("input", updateFormatPreviews);
  endTimeInput.addEventListener("change", updateFormatPreviews);
  checkIntervalInput.addEventListener("input", syncIntervalChips);

  presetChips.forEach((chip) => {
    chip.addEventListener("click", () => {
      if (checkIntervalInput.disabled) return;
      checkIntervalInput.value = chip.dataset.interval;
      syncIntervalChips();
    });
  });

  // Native date & time picker wiring
  function openNativePicker(pickerEl) {
    if (!pickerEl || pickerEl.disabled) return;
    if (typeof pickerEl.showPicker === "function") {
      try {
        pickerEl.showPicker();
        return;
      } catch (_) {
        // Fallback below when browser blocks programmatic showPicker
      }
    }
    pickerEl.focus();
  }

  datePickerBtn.addEventListener("click", () => openNativePicker(nativeDatePicker));
  nativeDatePicker.addEventListener("change", () => {
    if (!nativeDatePicker.value) return;
    const [y, m, d] = nativeDatePicker.value.split("-").map(Number);
    if (y && m && d) {
      examDateInput.value = `${MONTHS_FULL[m - 1]} ${d}, ${y}`;
      updateFormatPreviews();
    }
  });

  function format24To12(val24) {
    const match = String(val24 || "").trim().match(/^(\d{2}):(\d{2})/);
    if (!match) return "";
    const h24 = Number(match[1]);
    const m = Number(match[2]);
    if (Number.isNaN(h24) || Number.isNaN(m) || h24 < 0 || h24 > 23 || m < 0 || m > 59) {
      return "";
    }
    const period = h24 < 12 ? "AM" : "PM";
    const h12 = h24 % 12 === 0 ? 12 : h24 % 12;
    return `${String(h12).padStart(2, "0")}:${String(m).padStart(2, "0")} ${period}`;
  }

  startTimeInput.addEventListener("click", () => openNativePicker(startTimeInput));
  endTimeInput.addEventListener("click", () => openNativePicker(endTimeInput));

  function setFormDisabled(disabled) {
    [
      examNameInput,
      roomNumberInput,
      examDateInput,
      startTimeInput,
      endTimeInput,
      purposeInput,
      checkIntervalInput,
      datePickerBtn,
      resetBtn,
    ].forEach((el) => {
      if (el) el.disabled = disabled;
    });

    presetChips.forEach((chip) => {
      chip.disabled = disabled;
    });
  }

  function applyResultBadgeStyle(resultText) {
    const lower = (resultText || "").toLowerCase();
    statusResult.className = "result-badge";

    if (lower.includes("confirmed") || lower.includes("waitlist joined")) {
      statusResult.classList.add("result-success");
    } else if (lower.includes("error") || lower.includes("failed") || lower.includes("booking closed")) {
      statusResult.classList.add("result-error");
    } else if (
      lower.includes("waiting") ||
      lower.includes("already") ||
      lower.includes("unavailable") ||
      lower.includes("not found") ||
      lower.includes("full") ||
      lower.includes("not detected")
    ) {
      statusResult.classList.add("result-warning");
    } else if (lower.includes("progress") || lower.includes("monitoring") || lower.includes("launching")) {
      statusResult.classList.add("result-active");
    } else {
      statusResult.classList.add("result-neutral");
    }
  }

  function formatPhaseLabel(phase) {
    const map = {
      idle: "Idle",
      starting: "Launching Chrome",
      waiting_login: "Waiting for manual login",
      monitoring: "Monitoring Active",
      stopping: "Stopping",
      completed: "Completed",
      stopped: "Stopped",
      error: "Error",
    };
    return map[phase] || phase || "Idle";
  }

  function appendLogs(entries) {
    if (!Array.isArray(entries) || entries.length === 0) return;

    if (logEmptyState && logEmptyState.parentNode === logContainer) {
      logEmptyState.remove();
    }

    const fragment = document.createDocumentFragment();
    for (const entry of entries) {
      if (entry.id <= lastLogId) continue;
      lastLogId = entry.id;

      const row = document.createElement("div");
      row.className = `log-entry log-level-${entry.level || "info"}`;

      const timeSpan = document.createElement("span");
      timeSpan.className = "log-time";
      timeSpan.textContent = `[${entry.timestamp || "--:--:--"}]`;

      const msgSpan = document.createElement("span");
      msgSpan.className = "log-msg";
      msgSpan.textContent = entry.message || "";

      row.appendChild(timeSpan);
      row.appendChild(msgSpan);
      fragment.appendChild(row);
    }

    logContainer.appendChild(fragment);

    while (logContainer.children.length > 500) {
      logContainer.removeChild(logContainer.firstElementChild);
    }

    if (autoScrollToggle.checked) {
      logContainer.scrollTop = logContainer.scrollHeight;
    }
  }

  function renderState(snapshot) {
    if (!snapshot) return;
    lastSnapshot = snapshot;

    const isRunning = Boolean(snapshot.is_running);
    const phase = snapshot.phase || "idle";
    const hasRoomField =
      Object.prototype.hasOwnProperty.call(snapshot, "selected_room") &&
      typeof snapshot.selected_room === "string" &&
      snapshot.selected_room.trim().length > 0;
    statusHasRoomField = hasRoomField;

    // Topbar & Status indicators
    topStatusText.textContent = snapshot.bot_status || (isRunning ? "Running" : "Stopped");
    topStatusPill.classList.toggle("status-running", isRunning);
    topStatusPill.classList.toggle("status-stopped", !isRunning);

    statusBotText.textContent = snapshot.bot_status || (isRunning ? "Running" : "Stopped");
    statusDot.className = `dot-indicator ${isRunning ? "running" : "stopped"}`;
    phaseBadge.textContent = formatPhaseLabel(phase);

    if (hardMismatchLocked) {
      startBtn.disabled = true;
      if (statusRoom) {
        statusRoom.textContent = "Restart Required";
      }
      if (Array.isArray(snapshot.logs)) {
        appendLogs(snapshot.logs);
      }
      return;
    }

    if (!hasRoomField || defaultsSupportRooms === false) {
      markOutdatedBackend();
    } else if (outdatedBackendLocked && isBackendRoomCapable()) {
      outdatedBackendLocked = false;
      hideAlert();
    }

    if (defaultsSupportRooms === null && !defaultsCheckInFlight) {
      const now = Date.now();
      if (now - lastDefaultsRetryMs >= 1000) {
        lastDefaultsRetryMs = now;
        verifyBackendCapabilities();
      }
    }

    if (snapshot.non_interactive_desktop) {
      maybeShowDesktopWarning(snapshot.desktop_name);
    } else if (snapshot.non_interactive_desktop === false && desktopWarningShown) {
      desktopWarningShown = false;
      if (!outdatedBackendLocked && !hardMismatchLocked && !isRunning) {
        hideAlert();
      }
    }

    // Controls lock state
    startBtn.disabled = isRunning || !isBackendRoomCapable();
    stopBtn.disabled = !isRunning || phase === "stopping";
    setFormDisabled(isRunning);

    // Dashboard metrics
    statusChecks.textContent = String(snapshot.checks_performed ?? 0);
    statusExam.textContent = snapshot.selected_exam || "-";
    statusDate.textContent = snapshot.selected_date || "-";
    statusTime.textContent = snapshot.selected_time || "-";
    if (statusRoom) {
      statusRoom.textContent = hasRoomField && defaultsSupportRooms !== false
        ? snapshot.selected_room
        : "Restart Required";
    }
    statusActivity.textContent = snapshot.current_activity || "Idle";

    const bookingResult = snapshot.booking_result || "Not Started";
    statusResult.textContent = bookingResult;
    applyResultBadgeStyle(bookingResult);

    // Contextual banners
    loginPromptCard.classList.toggle("hidden", !(isRunning && phase === "waiting_login"));
    browserOpenCard.classList.toggle("hidden", !(!isRunning && Boolean(snapshot.browser_open)));

    // Append logs incrementally
    if (Array.isArray(snapshot.logs)) {
      appendLogs(snapshot.logs);
    }
  }

  async function fetchStatus(sinceId = lastLogId) {
    try {
      const resp = await fetch(`/api/status?since=${encodeURIComponent(sinceId)}`);
      if (!resp.ok) return;
      const data = await resp.json();
      renderState(data);
    } catch (_) {
      // Ignore transient network errors during poll
    }
  }

  function startFallbackPolling() {
    if (fallbackPollTimer) return;
    fallbackPollTimer = setInterval(() => {
      fetchStatus(lastLogId);
    }, 600);
  }

  function stopFallbackPolling() {
    if (fallbackPollTimer) {
      clearInterval(fallbackPollTimer);
      fallbackPollTimer = null;
    }
  }

  function connectEventStream() {
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }

    const url = `/api/stream?since=${encodeURIComponent(lastLogId)}`;
    eventSource = new EventSource(url);

    eventSource.onopen = () => {
      connectionPill.classList.remove("disconnected");
      connectionPill.classList.add("connected");
      connectionText.textContent = "Live Connected";
      stopFallbackPolling();
    };

    eventSource.addEventListener("state", (event) => {
      try {
        const snapshot = JSON.parse(event.data);
        renderState(snapshot);
      } catch (_) {
        // Ignore malformed frame
      }
    });

    eventSource.onerror = () => {
      connectionPill.classList.remove("connected");
      connectionPill.classList.add("disconnected");
      connectionText.textContent = "Reconnecting...";
      startFallbackPolling();
    };
  }

  function collectFormPayload() {
    const start12 = format24To12(startTimeInput.value);
    const end12 = format24To12(endTimeInput.value);
    return {
      exam_name: examNameInput.value.trim(),
      room_number: roomNumberInput ? roomNumberInput.value.trim() : DEFAULT_VALUES.room_number,
      exam_date: examDateInput.value.trim(),
      start_time: start12 || startTimeInput.value.trim(),
      end_time: end12 || endTimeInput.value.trim(),
      purpose: purposeInput.value.trim(),
      checking_interval: Number(checkIntervalInput.value),
    };
  }

  configForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    hideAlert();

    if (!isBackendRoomCapable()) {
      markOutdatedBackend();
      return;
    }

    const payload = collectFormPayload();
    if (!payload.exam_name || !payload.exam_date || !payload.start_time || !payload.end_time || !payload.purpose) {
      showAlert("Please fill in all configuration fields before starting the bot.", "error");
      return;
    }

    if (!ALLOWED_ROOMS.has(payload.room_number)) {
      showAlert("Please choose a valid Room Number (Any Room, 1851, 1852, 4851, 4731, or 4852).", "error");
      return;
    }

    const dCheck = parseDatePreview(payload.exam_date);
    if (!dCheck.ok) {
      showAlert("Invalid Exam Date. Use a format like 'November 16, 2026' or 'Nov 16, 2026'.", "error");
      return;
    }

    const sParsed = parseTimePreview(startTimeInput.value);
    const eParsed = parseTimePreview(endTimeInput.value);
    if (!sParsed || !eParsed) {
      showAlert("Please select valid Start Time and End Time values.", "error");
      return;
    }
    if (eParsed.minutes <= sParsed.minutes) {
      showAlert("End Time must be later than Start Time.", "error");
      return;
    }

    startBtn.disabled = true;
    try {
      const resp = await fetch("/api/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();

      if (!resp.ok || !data.ok) {
        if (data.status) {
          renderState(data.status);
        } else {
          startBtn.disabled = !isBackendRoomCapable();
        }
        showAlert(data.error || data.message || "Could not start the bot.", "error");
        return;
      }

      const returnedRoom =
        data.status && typeof data.status.selected_room === "string"
          ? data.status.selected_room.trim()
          : "";
      if (!returnedRoom || returnedRoom !== payload.room_number) {
        await fetch("/api/stop", { method: "POST" }).catch(() => {});
        if (data.status) {
          renderState(data.status);
        }
        markOutdatedBackend(
          `CRITICAL: Active Flask server returned selected_room="${returnedRoom || "missing"}" instead of "${payload.room_number}". Monitoring aborted — stop old python app.py processes and restart it.`,
          true
        );
        return;
      }

      if (data.status) renderState(data.status);
      showAlert("Bot started. Log in manually in Chrome, then click 'Login Completed – Start Monitoring'.", "info");
    } catch (err) {
      startBtn.disabled = !isBackendRoomCapable();
      showAlert(`Failed to reach Flask server: ${err.message}`, "error");
    }
  });

  stopBtn.addEventListener("click", async () => {
    stopBtn.disabled = true;
    try {
      const resp = await fetch("/api/stop", { method: "POST" });
      const data = await resp.json();
      if (data.status) renderState(data.status);
      showAlert(data.message || "Stopping bot safely...", "warning");
    } catch (err) {
      showAlert(`Failed to stop bot: ${err.message}`, "error");
    }
  });

  resetBtn.addEventListener("click", async () => {
    try {
      const resp = await fetch("/api/reset", { method: "POST" });
      const data = await resp.json();

      if (!resp.ok || !data.ok) {
        showAlert(data.error || data.message || "Stop the bot before resetting.", "error");
        return;
      }

      examNameInput.value = DEFAULT_VALUES.exam_name;
      if (roomNumberInput) roomNumberInput.value = DEFAULT_VALUES.room_number;
      examDateInput.value = DEFAULT_VALUES.exam_date;
      startTimeInput.value = DEFAULT_VALUES.start_time;
      endTimeInput.value = DEFAULT_VALUES.end_time;
      purposeInput.value = DEFAULT_VALUES.purpose;
      checkIntervalInput.value = DEFAULT_VALUES.checking_interval;

      updateFormatPreviews();
      syncIntervalChips();
      if (data.status) renderState(data.status);
      showAlert("Configuration reset to default values.", "success");
    } catch (err) {
      showAlert(`Reset failed: ${err.message}`, "error");
    }
  });

  confirmLoginBtn.addEventListener("click", async () => {
    confirmLoginBtn.disabled = true;
    try {
      const resp = await fetch("/api/confirm-login", { method: "POST" });
      const data = await resp.json();
      if (data.status) renderState(data.status);
      if (resp.ok && data.ok) {
        showAlert("Login confirmed. Monitoring started.", "success");
      } else {
        showAlert(data.error || data.message || "Unable to confirm login.", "warning");
      }
    } catch (err) {
      showAlert(`Error confirming login: ${err.message}`, "error");
    } finally {
      confirmLoginBtn.disabled = false;
    }
  });

  closeBrowserBtn.addEventListener("click", async () => {
    closeBrowserBtn.disabled = true;
    try {
      const resp = await fetch("/api/close-browser", { method: "POST" });
      const data = await resp.json();
      if (data.status) renderState(data.status);
      showAlert(data.message || "Browser closed.", "info");
    } catch (err) {
      showAlert(`Could not close browser: ${err.message}`, "error");
    } finally {
      closeBrowserBtn.disabled = false;
    }
  });

  clearLogsBtn.addEventListener("click", async () => {
    try {
      const resp = await fetch("/api/clear-logs", { method: "POST" });
      const data = await resp.json();
      logContainer.innerHTML = "";
      logContainer.appendChild(logEmptyState);
      if (data.status && typeof data.status.last_log_id === "number") {
        lastLogId = data.status.last_log_id;
      }
    } catch (_) {
      logContainer.innerHTML = "";
      logContainer.appendChild(logEmptyState);
    }
  });

  async function verifyBackendCapabilities() {
    if (defaultsCheckInFlight) return false;
    defaultsCheckInFlight = true;
    lastDefaultsRetryMs = Date.now();
    try {
      const resp = await fetch("/api/defaults");
      if (resp.status >= 500) {
        defaultsSupportRooms = null;
        scheduleDefaultsRetry(1000);
        return false;
      }
      if (!resp.ok) {
        defaultsSupportRooms = false;
        markOutdatedBackend();
        return false;
      }
      const data = await resp.json();
      const hasRooms =
        Array.isArray(data.room_options) &&
        data.room_options.includes("Any Room") &&
        data.room_options.includes("4731");
      defaultsSupportRooms = hasRooms;
      if (defaultsRetryTimer) {
        clearTimeout(defaultsRetryTimer);
        defaultsRetryTimer = null;
      }
      if (!hasRooms) {
        markOutdatedBackend(
          "Outdated Flask server detected (/api/defaults missing room_options). Stop old python app.py processes and restart it."
        );
      } else {
        if (lastSnapshot) {
          renderState(lastSnapshot);
        }
        if (data.non_interactive_desktop) {
          maybeShowDesktopWarning(data.desktop_name);
        }
      }
      return hasRooms;
    } catch (_) {
      defaultsSupportRooms = null;
      scheduleDefaultsRetry(1000);
      return false;
    } finally {
      defaultsCheckInFlight = false;
    }
  }

  // Initialize UI
  updateFormatPreviews();
  syncIntervalChips();
  Promise.all([verifyBackendCapabilities(), fetchStatus(0)]).then(() => {
    connectEventStream();
  });
})();
