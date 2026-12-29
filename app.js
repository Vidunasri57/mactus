const $ = (id) => document.getElementById(id);

const MIN_PLATES = 1;
const MAX_PLATES = 8;

const pageNames = {
    overview: "Overview",
    batches: "Batches & Plates",
    machine: "Machine Control",
    history: "Run History",
    settings: "Settings"
};

let customPlateNames = {};


function showPage(name) {
    document.querySelectorAll(".page").forEach(page => {
        page.classList.remove("active");
    });

    document.querySelectorAll(".nav-item").forEach(button => {
        button.classList.toggle(
            "active",
            button.dataset.page === name
        );
    });

    const selectedPage = $("page-" + name);

    if (!selectedPage) {
        return;
    }

    selectedPage.classList.add("active");

    $("page-title").textContent = pageNames[name] || "Overview";

    if (name === "history") {
        loadHistory();
    }

    if (name === "settings") {
        loadDeleteBatchOptions();
    }

    if (name === "machine") {
        loadConnectionSettings();
        refreshMachine();
    }

    refreshOverview();
}


document.querySelectorAll(".nav-item").forEach(button => {
    button.addEventListener("click", () => {
        showPage(button.dataset.page);
    });
});


document.querySelectorAll("[data-goto]").forEach(button => {
    button.addEventListener("click", () => {
        showPage(button.dataset.goto);
    });
});


async function api(path, options = {}) {
    const response = await fetch(path, {
        headers: {
            "Content-Type": "application/json",
            ...(options.headers || {})
        },
        ...options
    });

    const data = await response.json().catch(() => ({}));

    if (!response.ok) {
        throw new Error(
            data.error || `Request failed (${response.status})`
        );
    }

    return data;
}


function setMessage(id, message, error = false) {
    const element = $(id);

    if (!element) {
        return;
    }

    element.textContent = message;
    element.classList.toggle("error", error);
}


function fmtDuration(seconds) {
    if (
        seconds === null ||
        seconds === undefined ||
        seconds === ""
    ) {
        return "0s";
    }

    const value = Math.max(0, Math.floor(Number(seconds)));

    const hours = Math.floor(value / 3600);
    const minutes = Math.floor((value % 3600) / 60);
    const remainingSeconds = value % 60;

    if (hours) {
        return `${hours}h ${minutes}m`;
    }

    if (minutes) {
        return `${minutes}m ${remainingSeconds}s`;
    }

    return `${remainingSeconds}s`;
}


function statusClass(status) {
    if (status === "COMPLETED") {
        return "completed";
    }

    if (status === "RUNNING") {
        return "exposing";
    }

    if (status === "QUEUED") {
        return "waiting";
    }

    return "";
}


function statusLabel(status) {
    if (status === "WAITING_FOR_11_ROTATIONS") {
        return "Running";
    }

    return (status || "UNKNOWN")
        .replaceAll("_", " ")
        .toLowerCase()
        .replace(/\b\w/g, character => character.toUpperCase());
}


function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, character => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;"
    })[character]);
}


function renderPlates(target, plates, machineOnline = false) {
    const container = $(target);

    if (!container) {
        return;
    }

    if (!plates || !plates.length) {
        container.innerHTML = `
            <div class="empty-state">
                No active batch.
            </div>
        `;
        return;
    }

    container.innerHTML = plates.map(plate => {
        const normalizedStatus =
            plate.status === "WAITING_FOR_11_ROTATIONS"
                ? "RUNNING"
                : plate.status;

        let detail = "Waiting for hardware signal";

        if (normalizedStatus === "COMPLETED") {
            detail = "Completed (hardware verified)";
        } else if (!machineOnline) {
            detail = "Hardware disconnected · waiting for signal";
        } else if (plate.timer_ends_at) {
            const remaining = Math.max(
                0,
                (new Date(plate.timer_ends_at).getTime() - Date.now()) / 1000
            );
            detail = remaining > 0
                ? `Hardware active · ${fmtDuration(remaining)} window remaining`
                : "Checking hardware completion signal…";
        }

        return `
            <div class="plate-row">

                <div class="plate-number">
                    ${escapeHtml(plate.plate_number)}
                </div>

                <div class="plate-meta">

                    <strong>
                        ${escapeHtml(plate.sample_id || plate.plate_id)}
                    </strong>

                    <small>
                        ${escapeHtml(plate.plate_id)} · ${detail}
                    </small>

                </div>

                <span class="plate-status ${statusClass(normalizedStatus)}">
                    ${statusLabel(normalizedStatus)}
                </span>

            </div>
        `;

    }).join("");
}


function renderOverviewBatches(batches) {
    const container = $("overview-batches-table");
    if (!container) {
        return;
    }

    if (!batches || !batches.length) {
        container.innerHTML = `
            <div class="empty-state">
                No batches yet.
            </div>
        `;
        return;
    }

    container.innerHTML = `
        <table>
            <thead>
                <tr>
                    <th>Name</th>
                    <th>Status</th>
                    <th>Time Taken</th>
                </tr>
            </thead>
            <tbody>
                ${batches.map(batch => `
                    <tr>
                        <td>${escapeHtml(batch.batch_name)}</td>
                        <td>${escapeHtml(statusLabel(batch.status))}</td>
                        <td>${escapeHtml(batch.time_taken || "—")}</td>
                    </tr>
                `).join("")}
            </tbody>
        </table>
    `;
}


// --------------------------------------------------
// OVERVIEW
// --------------------------------------------------

async function refreshOverview() {
    try {
        const data = await api("/api/overview");

        $("stat-active").textContent =
            data.batch ? data.batch.batch_id : "—";

        $("stat-batch-name").textContent =
            data.batch ? data.batch.batch_name : "No active batch";

        $("stat-plates").textContent = data.completed_plates;
        $("stat-batches").textContent = data.completed_batches;

        $("stat-machine").textContent =
            data.machine.connected ? "Online" : "Offline";

        $("stat-machine-message").textContent =
            data.machine.connected
                ? `Klipper: ${data.machine.state || "Connected"}`
                : "Check IP / API key";

        if ($("overview-plate-tag")) {
            $("overview-plate-tag").textContent = data.batch
                ? `${data.batch.total_plates} plates / batch`
                : "1–8 plates / batch";
        }

        const connection = await api("/api/connection");

        $("overview-pi-ip").textContent =
            connection.ip || "Not configured";

        $("overview-key-state").textContent =
            connection.has_api_key ? "Saved" : "Not configured";

        const pill = $("connection-pill");

        pill.classList.toggle(
            "online",
            data.machine.connected
        );

        pill.classList.toggle(
            "offline",
            !data.machine.connected
        );

        pill.innerHTML = `
            <i></i>
            ${data.machine.connected ? "Connected" : "Disconnected"}
        `;

        renderPlates("overview-plates", data.plates, data.machine.connected);
        renderPlates("batch-plates", data.plates, data.machine.connected);
        renderOverviewBatches(data.overview_batches || []);

    } catch (error) {
        console.error("Overview refresh failed:", error);
    }
}


// --------------------------------------------------
// MACHINE CONNECTION
// --------------------------------------------------

async function refreshMachine() {
    try {
        const data = await api("/api/machine");

        $("machine-state-text").textContent =
            data.connected ? "Connected" : "Disconnected";

        $("machine-state-detail").textContent = data.message;

        $("machine-state-dot").classList.toggle(
            "online",
            data.connected
        );

        const connection = await api("/api/connection");

        $("machine-host").textContent =
            connection.ip || "Not configured";

    } catch (error) {
        $("machine-state-text").textContent = "Disconnected";
        $("machine-state-detail").textContent = error.message;
        $("machine-state-dot").classList.remove("online");
    }
}


$("refresh-machine").addEventListener("click", refreshMachine);


// --------------------------------------------------
// BATCH CREATION & PLATE AUTOGENERATION
// --------------------------------------------------

function getPlateCount() {
    const raw = Number($("plate-count").value);
    if (!Number.isFinite(raw)) {
        return MAX_PLATES;
    }
    return Math.min(MAX_PLATES, Math.max(MIN_PLATES, Math.floor(raw)));
}


function defaultPlateName(index) {
    const prefix = ($("sample-prefix").value || "SAMPLE").trim() || "SAMPLE";
    return `${prefix}-${String(index).padStart(2, "0")}`;
}


function defaultPlateId(index) {
    return `P${String(index).padStart(2, "0")}`;
}


function renderAutogeneratedPlates(resetCustom = false) {
    const count = getPlateCount();
    $("plate-count").value = count;

    if ($("batch-plate-badge")) {
        $("batch-plate-badge").textContent =
            `${count} ${count === 1 ? "plate" : "plates"}`;
    }

    if (resetCustom) {
        customPlateNames = {};
    }

    const listEl = $("autogenerated-plates-list");
    if (!listEl) {
        return;
    }

    listEl.innerHTML = "";

    for (let i = 1; i <= count; i++) {
        const plateId = defaultPlateId(i);
        const generatedName = defaultPlateName(i);
        const currentValue = Object.prototype.hasOwnProperty.call(customPlateNames, i)
            ? customPlateNames[i]
            : generatedName;

        const row = document.createElement("div");
        row.className = "autogen-plate-row";

        const idTag = document.createElement("span");
        idTag.className = "autogen-plate-id";
        idTag.textContent = plateId;

        const nameInput = document.createElement("input");
        nameInput.type = "text";
        nameInput.className = "autogen-plate-input";
        nameInput.value = currentValue;
        nameInput.dataset.plateNumber = String(i);
        nameInput.setAttribute("aria-label", `Plate ${i} name`);

        nameInput.addEventListener("input", () => {
            customPlateNames[i] = nameInput.value;
        });

        row.appendChild(idTag);
        row.appendChild(nameInput);
        listEl.appendChild(row);
    }
}


function collectPlatesPayload() {
    const count = getPlateCount();
    const plates = [];

    for (let i = 1; i <= count; i++) {
        const inputEl = document.querySelector(`.autogen-plate-input[data-plate-number="${i}"]`);
        const typedName = inputEl ? inputEl.value.trim() : "";
        plates.push({
            plate_number: i,
            plate_id: defaultPlateId(i),
            sample_id: typedName || defaultPlateName(i)
        });
    }

    return plates;
}


function getSelectedMediaType() {
    const selected = $("media-type").value;
    if (selected === "Others") {
        return ($("media-type-other").value || "").trim();
    }
    return selected.trim();
}


function toggleOtherMediaInput() {
    const isOthers = $("media-type").value === "Others";
    const wrap = $("media-other-wrap");
    const input = $("media-type-other");

    if (wrap) {
        wrap.classList.toggle("hidden", !isOthers);
    }
    if (input) {
        input.required = isOthers;
        if (!isOthers) {
            input.value = "";
        }
    }
}


function exposureSeconds() {
    const value = Number($("duration-value").value);
    const unit = $("duration-unit").value;

    return Math.round(value * (
        unit === "hours"
            ? 3600
            : unit === "minutes"
                ? 60
                : 1
    ));
}


function updateReview() {
    const count = getPlateCount();
    const value = Number($("duration-value").value);
    const unit = $("duration-unit").value;
    const plateWord = count === 1 ? "plate" : "plates";

    $("batch-review").textContent =
        `${count} ${plateWord} will run on hardware. Each plate will use ${value} ${unit}.`;
}


$("decrease-plates-btn").addEventListener("click", () => {
    $("plate-count").value = Math.max(MIN_PLATES, getPlateCount() - 1);
    renderAutogeneratedPlates(false);
    updateReview();
});


$("increase-plates-btn").addEventListener("click", () => {
    $("plate-count").value = Math.min(MAX_PLATES, getPlateCount() + 1);
    renderAutogeneratedPlates(false);
    updateReview();
});


$("plate-count").addEventListener("change", () => {
    renderAutogeneratedPlates(false);
    updateReview();
});


$("sample-prefix").addEventListener("input", () => {
    renderAutogeneratedPlates(true);
});


$("media-type").addEventListener("change", toggleOtherMediaInput);


$("duration-value").addEventListener("input", updateReview);
$("duration-unit").addEventListener("change", updateReview);


$("batch-form").addEventListener("submit", async event => {
    event.preventDefault();

    setMessage(
        "batch-message",
        "Sending batch G-code to hardware…"
    );

    const plateCount = getPlateCount();
    const mediaType = getSelectedMediaType();

    if (!mediaType) {
        setMessage(
            "batch-message",
            "Enter a media type.",
            true
        );
        return;
    }

    const durationValue = Number($("duration-value").value);
    const durationUnit = $("duration-unit").value;
    const totalSeconds = exposureSeconds();

    const payload = {
        batch_name: $("batch-name").value.trim(),
        operator: $("batch-operator").value.trim(),
        plate_count: plateCount,
        media_type: mediaType,
        sample_prefix: $("sample-prefix").value.trim(),
        plates: collectPlatesPayload(),
        exposure_value: durationValue,
        exposure_unit: durationUnit,
        exposure_seconds: totalSeconds,
        exposure_label: `${durationValue} ${durationUnit}`,
        notes: $("batch-notes").value
    };

    if (!$("confirm-batch").checked) {
        setMessage(
            "batch-message",
            "Confirm the batch settings before starting.",
            true
        );
        return;
    }

    if (
        !Number.isFinite(payload.exposure_seconds) ||
        payload.exposure_seconds < 1
    ) {
        setMessage(
            "batch-message",
            "Enter a valid exposure duration.",
            true
        );
        return;
    }

    try {
        const data = await api("/api/batches", {
            method: "POST",
            body: JSON.stringify(payload)
        });

        setMessage(
            "batch-message",
            `Batch ${data.batch_id} started for ${plateCount} plates.${data.gcode_message ? " " + data.gcode_message : ""}`
        );

        $("confirm-batch").checked = false;

        await refreshOverview();

    } catch (error) {
        setMessage(
            "batch-message",
            error.message,
            true
        );
    }
});


// --------------------------------------------------
// RUN HISTORY & BATCH DELETION
// --------------------------------------------------

async function deleteBatchById(batchId) {
    return api(`/api/batches/${encodeURIComponent(batchId)}`, {
        method: "DELETE"
    });
}


async function loadDeleteBatchOptions() {
    const select = $("delete-batch-select");
    if (!select) {
        return;
    }

    try {
        const data = await api("/api/history");
        select.innerHTML = `<option value="">Select a batch to delete</option>`;

        (data.batches || []).forEach(batch => {
            const option = document.createElement("option");
            option.value = batch.batch_id;
            option.textContent = `${batch.batch_name} (${batch.batch_id} · ${statusLabel(batch.status)})`;
            select.appendChild(option);
        });
    } catch (error) {
        setMessage("delete-batch-message", error.message, true);
    }
}


if ($("delete-batch-btn")) {
    $("delete-batch-btn").addEventListener("click", async () => {
        const select = $("delete-batch-select");
        const batchId = select ? select.value : "";

        if (!batchId) {
            setMessage("delete-batch-message", "Please select a batch to delete.", true);
            return;
        }

        if (!window.confirm(`Delete batch ${batchId} and its plate/event records?`)) {
            return;
        }

        setMessage("delete-batch-message", "Deleting batch…");

        try {
            await deleteBatchById(batchId);
            setMessage("delete-batch-message", `Deleted batch ${batchId}.`);
            await loadDeleteBatchOptions();
            await refreshOverview();
            if ($("page-history").classList.contains("active")) {
                await loadHistory();
            }
        } catch (error) {
            setMessage("delete-batch-message", error.message, true);
        }
    });
}


async function loadHistory() {
    try {
        const data = await api("/api/history");

        if (!data.batches.length) {
            $("history-table").innerHTML = `
                <div class="empty-state">
                    No batch records yet.
                </div>
            `;
            return;
        }

        $("history-table").innerHTML = `
            <table>

                <thead>
                    <tr>
                        <th>Batch ID</th>
                        <th>Name</th>
                        <th>Created</th>
                        <th>Time Taken</th>
                        <th>Status</th>
                        <th>Action</th>
                    </tr>
                </thead>

                <tbody>

                    ${data.batches.map(batch => `
                        <tr>
                            <td>${escapeHtml(batch.batch_id)}</td>
                            <td>${escapeHtml(batch.batch_name)}</td>
                            <td>${new Date(batch.created_at).toLocaleString()}</td>
                            <td>${escapeHtml(batch.time_taken || "—")}</td>
                            <td>${escapeHtml(statusLabel(batch.status))}</td>
                            <td>
                                <button
                                    type="button"
                                    class="table-delete-btn"
                                    data-delete-batch="${escapeHtml(batch.batch_id)}"
                                >
                                    Delete
                                </button>
                            </td>
                        </tr>
                    `).join("")}

                </tbody>

            </table>
        `;

        document.querySelectorAll("[data-delete-batch]").forEach(btn => {
            btn.addEventListener("click", async () => {
                const targetId = btn.dataset.deleteBatch;
                if (!targetId) return;
                if (!window.confirm(`Delete batch ${targetId}?`)) return;

                try {
                    await deleteBatchById(targetId);
                    await loadHistory();
                    await loadDeleteBatchOptions();
                    await refreshOverview();
                } catch (err) {
                    alert(err.message);
                }
            });
        });

    } catch (error) {
        $("history-table").textContent = error.message;
    }
}


// --------------------------------------------------
// CONNECTION SETTINGS
// --------------------------------------------------

async function loadConnectionSettings() {
    try {
        const data = await api("/api/connection");

        $("pi-ip").value = data.ip || "";

        $("api-key").value = "";

        $("api-key").placeholder = data.has_api_key
            ? "API key saved (leave blank to keep it)"
            : "Paste API key";

    } catch (error) {
        console.error("Could not load connection settings:", error);
    }
}


$("connection-form").addEventListener("submit", async event => {
    event.preventDefault();

    setMessage(
        "connection-message",
        "Saving settings and testing Moonraker…"
    );

    try {
        const data = await api("/api/settings/connection", {
            method: "POST",

            body: JSON.stringify({
                ip: $("pi-ip").value.trim(),
                api_key: $("api-key").value.trim()
            })
        });

        setMessage(
            "connection-message",
            data.machine.connected
                ? "Saved. Moonraker connection successful."
                : "Saved, but Moonraker did not respond: " + data.machine.message,
            !data.machine.connected
        );

        $("api-key").value = "";

        await refreshOverview();
        await refreshMachine();

    } catch (error) {
        setMessage(
            "connection-message",
            error.message,
            true
        );
    }
});


// --------------------------------------------------
// USER ACCOUNT MANAGEMENT
// --------------------------------------------------

const accountDialog = $("account-dialog");


function switchAccountMode(mode) {
    if (!accountDialog) {
        return;
    }

    document.querySelectorAll("[data-account-mode]").forEach(button => {
        button.classList.toggle(
            "active",
            button.dataset.accountMode === mode
        );
    });

    $("create-user-form").hidden = mode !== "create";
    $("reset-user-form").hidden = mode !== "reset";

    setMessage("create-user-message", "");
    setMessage("reset-user-message", "");
}


async function loadUsers() {
    const select = $("existing-username");

    if (!select) {
        return;
    }

    select.innerHTML = `
        <option value="">Loading users…</option>
    `;

    try {
        const data = await api("/api/users");

        select.innerHTML = `
            <option value="">Select user</option>
        `;

        data.users.forEach(user => {
            const option = document.createElement("option");

            option.value = user.username;
            option.textContent = user.username;

            select.appendChild(option);
        });

    } catch (error) {
        select.innerHTML = `
            <option value="">Could not load users</option>
        `;

        setMessage(
            "reset-user-message",
            error.message,
            true
        );
    }
}


if ($("manage-users-btn")) {
    $("manage-users-btn").addEventListener("click", async () => {
        accountDialog.showModal();

        switchAccountMode("create");

        await loadUsers();
    });
}


if ($("close-account-dialog")) {
    $("close-account-dialog").addEventListener("click", () => {
        accountDialog.close();
    });
}


document.querySelectorAll("[data-account-mode]").forEach(button => {
    button.addEventListener("click", () => {
        switchAccountMode(button.dataset.accountMode);
    });
});


if ($("create-user-form")) {
    $("create-user-form").addEventListener("submit", async event => {
        event.preventDefault();

        setMessage(
            "create-user-message",
            "Creating account…"
        );

        const username = $("new-username").value.trim();
        const password = $("new-user-password").value;

        try {
            const data = await api("/api/users/create", {
                method: "POST",

                body: JSON.stringify({
                    username: username,
                    password: password
                })
            });

            setMessage(
                "create-user-message",
                data.message
            );

            $("new-username").value = "";
            $("new-user-password").value = "";

            await loadUsers();

        } catch (error) {
            setMessage(
                "create-user-message",
                error.message,
                true
            );
        }
    });
}


if ($("reset-user-form")) {
    $("reset-user-form").addEventListener("submit", async event => {
        event.preventDefault();

        setMessage(
            "reset-user-message",
            "Resetting password…"
        );

        const username = $("existing-username").value;
        const password = $("reset-user-password").value;

        try {
            const data = await api("/api/users/reset-password", {
                method: "POST",

                body: JSON.stringify({
                    username: username,
                    password: password
                })
            });

            setMessage(
                "reset-user-message",
                data.message
            );

            $("reset-user-password").value = "";

        } catch (error) {
            setMessage(
                "reset-user-message",
                error.message,
                true
            );
        }
    });
}


// --------------------------------------------------
// INITIAL LOAD
// --------------------------------------------------

toggleOtherMediaInput();
renderAutogeneratedPlates(true);
updateReview();
refreshOverview();

setInterval(refreshOverview, 3000);