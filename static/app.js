(() => {
  "use strict";

  const state = {
    fileId: null,
    sheets: [],
    selectedSheet: null,
    columns: [],
    masterId: null,
    masterSheets: [],
    jobId: null,
    resultColumns: [],
    agentColumn: null,
    page: 1,
    pageSize: 100,
    totalFiltered: 0,
    activeListTab: "generic_words",
    configLists: {
      generic_words: "",
      geography: "",
      legal_suffixes: "",
      branch_words: "",
    },
    configLoaded: false,
    registryGroups: [],
    relevantRegistryGroups: [],
    showAllRegistryGroups: false,
  };

  const els = {
    errorBanner: document.getElementById("errorBanner"),
    errorMessage: document.getElementById("errorMessage"),
    closeErrorBtn: document.getElementById("closeErrorBtn"),

    mainDropZone: document.getElementById("mainDropZone"),
    mainFileInput: document.getElementById("mainFileInput"),
    mainFileName: document.getElementById("mainFileName"),
    mainFileMeta: document.getElementById("mainFileMeta"),
    fileSelectors: document.getElementById("fileSelectors"),
    sheetSelectWrap: document.getElementById("sheetSelectWrap"),
    sheetSelect: document.getElementById("sheetSelect"),
    columnSelect: document.getElementById("columnSelect"),
    autoColTag: document.getElementById("autoColTag"),

    masterDropZone: document.getElementById("masterDropZone"),
    masterFileInput: document.getElementById("masterFileInput"),
    masterFileName: document.getElementById("masterFileName"),
    masterFileMeta: document.getElementById("masterFileMeta"),
    masterSelectors: document.getElementById("masterSelectors"),
    masterSheetWrap: document.getElementById("masterSheetWrap"),
    masterSheetSelect: document.getElementById("masterSheetSelect"),
    masterColSelect: document.getElementById("masterColSelect"),
    masterMemberWrap: document.getElementById("masterMemberWrap"),
    masterMemberSelect: document.getElementById("masterMemberSelect"),
    clearMasterBtn: document.getElementById("clearMasterBtn"),

    settingsToggleBtn: document.getElementById("settingsToggleBtn"),
    settingsArrow: document.getElementById("settingsArrow"),
    settingsPanel: document.getElementById("settingsPanel"),
    fuzzyThresholdRange: document.getElementById("fuzzyThresholdRange"),
    fuzzyThreshold: document.getElementById("fuzzyThreshold"),
    minFamilySize: document.getElementById("minFamilySize"),
    suffixMode: document.getElementById("suffixMode"),
    badgeThreshold: document.getElementById("badgeThreshold"),
    badgeMinFamily: document.getElementById("badgeMinFamily"),
    badgeSuffix: document.getElementById("badgeSuffix"),

    configEditor: document.getElementById("configEditor"),
    reloadConfigBtn: document.getElementById("reloadConfigBtn"),
    saveConfigBtn: document.getElementById("saveConfigBtn"),
    configStatusMsg: document.getElementById("configStatusMsg"),

    extractBtn: document.getElementById("extractBtn"),
    extractSpinner: document.getElementById("extractSpinner"),
    saveNewGroupsCheckbox: document.getElementById("saveNewGroupsCheckbox"),
    previewOnlyCheckbox: document.getElementById("previewOnlyCheckbox"),
    registrySection: document.getElementById("registrySection"),
    registryStatus: document.getElementById("registryStatus"),
    refreshRegistryBtn: document.getElementById("refreshRegistryBtn"),
    registryGroupsBody: document.getElementById("registryGroupsBody"),
    toggleAllRegistryGroupsBtn: document.getElementById("toggleAllRegistryGroupsBtn"),
    renameGroupSelect: document.getElementById("renameGroupSelect"),
    renamedGroupInput: document.getElementById("renamedGroupInput"),
    renameGroupBtn: document.getElementById("renameGroupBtn"),
    mergeSourceSelect: document.getElementById("mergeSourceSelect"),
    mergeSurvivorSelect: document.getElementById("mergeSurvivorSelect"),
    mergeGroupsBtn: document.getElementById("mergeGroupsBtn"),
    removeGroupSelect: document.getElementById("removeGroupSelect"),
    removeGroupBtn: document.getElementById("removeGroupBtn"),
    registryManagementFeedback: document.getElementById("registryManagementFeedback"),

    resultsSection: document.getElementById("resultsSection"),
    statTotalRows: document.getElementById("statTotalRows"),
    statUniqueNames: document.getElementById("statUniqueNames"),
    statParentsFound: document.getElementById("statParentsFound"),
    statMatchedMaster: document.getElementById("statMatchedMaster"),
    statMatchedAutoCreated: document.getElementById("statMatchedAutoCreated"),
    statStandalone: document.getElementById("statStandalone"),
    statNeedsReview: document.getElementById("statNeedsReview"),
    reviewStatCard: document.getElementById("reviewStatCard"),
    elapsedLabel: document.getElementById("elapsedLabel"),
    acceptStandaloneBtn: document.getElementById("acceptStandaloneBtn"),
    downloadBtn: document.getElementById("downloadBtn"),

    searchInput: document.getElementById("searchInput"),
    statusFilter: document.getElementById("statusFilter"),
    confidenceFilter: document.getElementById("confidenceFilter"),
    reviewOnlyCheckbox: document.getElementById("reviewOnlyCheckbox"),
    actionFeedback: document.getElementById("actionFeedback"),
    applyAllSameAgent: document.getElementById("applyAllSameAgent"),

    tableHead: document.getElementById("tableHead"),
    tableBody: document.getElementById("tableBody"),
    pageInfo: document.getElementById("pageInfo"),
    prevPageBtn: document.getElementById("prevPageBtn"),
    nextPageBtn: document.getElementById("nextPageBtn"),
  };

  function showError(msg) {
    els.errorMessage.textContent = msg;
    els.errorBanner.classList.remove("hidden");
  }

  function clearError() {
    els.errorBanner.classList.add("hidden");
    els.errorMessage.textContent = "";
  }

  els.closeErrorBtn.addEventListener("click", clearError);

  // Load config lists from /config on startup
  async function loadConfig() {
    try {
      const resp = await fetch("/api/config");
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to load config");
      state.configLists = data.lists || state.configLists;
      state.configLoaded = true;
      els.configEditor.value = state.configLists[state.activeListTab] || "";
    } catch (err) {
      showError(err.message);
    }
  }
  loadConfig();

  function renderRegistryStatus(status) {
    els.registryStatus.textContent =
      `Registry: ${status.groups} groups (${status.master} from master, ${status.auto_created} auto-created)`;
  }

  async function loadRegistryStatus() {
    try {
      const resp = await fetch("/api/registry/status");
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to load registry status");
      renderRegistryStatus(data);
    } catch (err) {
      showError(err.message);
    }
  }
  loadRegistryStatus();

  function setGroupOptions(select, groups, includePlaceholder = true) {
    const previousValue = select.value;
    select.replaceChildren();
    if (includePlaceholder) {
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "Select a group";
      select.appendChild(placeholder);
    }
    groups.forEach((group) => {
      const option = document.createElement("option");
      option.value = group.group_name;
      option.textContent = `${group.group_name} (${group.source})`;
      select.appendChild(option);
    });
    if ([...select.options].some((option) => option.value === previousValue)) {
      select.value = previousValue;
    }
    select.disabled = groups.length === 0;
  }

  function renderRegistryTable() {
    const groupsByName = new Map(
      state.registryGroups.map((group) => [group.group_name.toLocaleLowerCase(), group]),
    );
    const shown = [];
    const included = new Set();
    state.relevantRegistryGroups.forEach((group) => {
      const key = group.group_name.toLocaleLowerCase();
      const currentGroup = groupsByName.get(key);
      shown.push(currentGroup || group);
      included.add(key);
    });
    if (state.showAllRegistryGroups) {
      state.registryGroups.forEach((group) => {
        const key = group.group_name.toLocaleLowerCase();
        if (!included.has(key)) shown.push(group);
      });
    }

    els.registryGroupsBody.replaceChildren();
    shown.forEach((group) => {
      const row = document.createElement("tr");
      const members = Array.isArray(group.members) ? group.members : [];
      [group.group_name, group.source, String(group.times_used || 0), members.join(", ")].forEach((value, index) => {
        const cell = document.createElement("td");
        cell.textContent = value;
        if (index === 3) cell.classList.add("registry-members");
        row.appendChild(cell);
      });
      els.registryGroupsBody.appendChild(row);
    });

    els.toggleAllRegistryGroupsBtn.textContent = state.showAllRegistryGroups
      ? "Show only groups from this run"
      : "Show all registry groups";
    els.toggleAllRegistryGroupsBtn.setAttribute("aria-expanded", String(state.showAllRegistryGroups));
  }

  function renderRegistryGroups(groups, relevantGroups = null) {
    state.registryGroups = groups;
    if (relevantGroups) state.relevantRegistryGroups = relevantGroups;
    renderRegistryTable();

    setGroupOptions(els.renameGroupSelect, groups);
    setGroupOptions(els.mergeSourceSelect, groups);
    setGroupOptions(els.mergeSurvivorSelect, groups);
    const autoCreatedGroups = groups.filter((group) => group.source === "Auto-created");
    setGroupOptions(els.removeGroupSelect, autoCreatedGroups);
    els.removeGroupBtn.disabled = autoCreatedGroups.length === 0;
    els.renameGroupBtn.disabled = groups.length === 0;
    els.mergeGroupsBtn.disabled = groups.length < 2;
  }

  async function loadRegistryGroups(relevantGroups = null) {
    try {
      const resp = await fetch("/api/registry/groups");
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to load registry groups");
      renderRegistryGroups(data.groups || [], relevantGroups);
    } catch (err) {
      showError(err.message);
    }
  }

  async function submitRegistryChange(url, payload, successMessage) {
    els.registryManagementFeedback.textContent = "";
    try {
      const resp = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Registry update failed");
      if (url === "/api/registry/rename") {
        state.relevantRegistryGroups = state.relevantRegistryGroups.map((group) => (
          group.group_name.toLocaleLowerCase() === payload.old_name.toLocaleLowerCase()
            ? { ...group, group_name: payload.new_name }
            : group
        ));
      } else if (url === "/api/registry/merge") {
        state.relevantRegistryGroups = state.relevantRegistryGroups.filter(
          (group) => group.group_name.toLocaleLowerCase() !== payload.source_name.toLocaleLowerCase(),
        );
      } else if (url === "/api/registry/remove") {
        state.relevantRegistryGroups = state.relevantRegistryGroups.filter(
          (group) => group.group_name.toLocaleLowerCase() !== payload.group_name.toLocaleLowerCase(),
        );
      }
      renderRegistryGroups(data.groups || []);
      renderRegistryStatus(data.status);
      els.registryManagementFeedback.textContent = successMessage;
    } catch (err) {
      showError(err.message);
    }
  }

  els.refreshRegistryBtn.addEventListener("click", async () => {
    await loadRegistryGroups();
    await loadRegistryStatus();
  });
  els.toggleAllRegistryGroupsBtn.addEventListener("click", () => {
    state.showAllRegistryGroups = !state.showAllRegistryGroups;
    renderRegistryTable();
  });
  els.renameGroupBtn.addEventListener("click", async () => {
    const oldName = els.renameGroupSelect.value;
    const newName = els.renamedGroupInput.value.trim();
    if (!oldName || !newName) {
      showError("Select a group and enter its new name.");
      return;
    }
    await submitRegistryChange(
      "/api/registry/rename",
      { old_name: oldName, new_name: newName },
      "Group renamed.",
    );
    els.renamedGroupInput.value = "";
  });
  els.mergeGroupsBtn.addEventListener("click", async () => {
    const sourceName = els.mergeSourceSelect.value;
    const survivorName = els.mergeSurvivorSelect.value;
    if (!sourceName || !survivorName || sourceName === survivorName) {
      showError("Choose two different groups to merge.");
      return;
    }
    await submitRegistryChange(
      "/api/registry/merge",
      { source_name: sourceName, survivor_name: survivorName },
      "Groups merged.",
    );
  });
  els.removeGroupBtn.addEventListener("click", async () => {
    const groupName = els.removeGroupSelect.value;
    if (!groupName) {
      showError("Select an auto-created group to remove.");
      return;
    }
    await submitRegistryChange(
      "/api/registry/remove",
      { group_name: groupName },
      "Auto-created group removed.",
    );
  });

  // Drag & drop visual highlight
  function setupDropZone(zone, input, onFile) {
    ["dragenter", "dragover"].forEach((evt) => {
      zone.addEventListener(evt, (e) => {
        e.preventDefault();
        zone.classList.add("dragover");
      });
    });
    ["dragleave", "drop"].forEach((evt) => {
      zone.addEventListener(evt, (e) => {
        e.preventDefault();
        zone.classList.remove("dragover");
      });
    });
    zone.addEventListener("drop", (e) => {
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
        onFile(e.dataTransfer.files[0]);
      }
    });
    input.addEventListener("change", () => {
      if (input.files && input.files[0]) {
        onFile(input.files[0]);
      }
    });
  }

  setupDropZone(els.mainDropZone, els.mainFileInput, handleMainFileUpload);
  setupDropZone(els.masterDropZone, els.masterFileInput, handleMasterFileUpload);

  async function handleMainFileUpload(file) {
    clearError();
    els.mainFileName.textContent = `Uploading ${file.name}...`;
    const form = new FormData();
    form.append("file", file);
    try {
      const resp = await fetch("/api/inspect", { method: "POST", body: form });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to read file");

      state.fileId = data.file_id;
      state.sheets = data.sheets || [];
      state.selectedSheet = data.selected_sheet;
      state.columns = data.columns || [];

      els.mainFileName.textContent = data.filename;
      els.mainFileMeta.textContent = `${data.row_count.toLocaleString()} rows • ${state.sheets.length} sheet(s)`;
      populateSheets(data.sheets, data.selected_sheet);
      populateColumns(data.columns, data.detected_column);
      els.fileSelectors.classList.remove("hidden");
      els.extractBtn.disabled = false;
    } catch (err) {
      state.fileId = null;
      els.extractBtn.disabled = true;
      els.mainFileName.textContent = "Choose a file or drag & drop here";
      els.mainFileMeta.textContent = "Supports multi-sheet Excel & CSV (50,000+ rows)";
      showError(err.message);
    }
  }

  function populateSheets(sheets, selected) {
    els.sheetSelect.innerHTML = "";
    sheets.forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s;
      opt.textContent = s;
      if (s === selected) opt.selected = true;
      els.sheetSelect.appendChild(opt);
    });
    if (sheets.length <= 1 && sheets[0] === "CSV") {
      els.sheetSelectWrap.classList.add("hidden");
    } else {
      els.sheetSelectWrap.classList.remove("hidden");
    }
  }

  function populateColumns(columns, detected) {
    els.columnSelect.innerHTML = "";
    columns.forEach((col) => {
      const opt = document.createElement("option");
      opt.value = col;
      opt.textContent = col.replace(/\s+/g, " ");
      if (col === detected) opt.selected = true;
      els.columnSelect.appendChild(opt);
    });
    els.autoColTag.classList.toggle("hidden", !detected);
  }

  els.sheetSelect.addEventListener("change", async () => {
    if (!state.fileId) return;
    clearError();
    const sheetName = els.sheetSelect.value;
    try {
      const resp = await fetch("/api/inspect_sheet", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ file_id: state.fileId, sheet_name: sheetName }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to read sheet");
      state.selectedSheet = sheetName;
      state.columns = data.columns || [];
      els.mainFileMeta.textContent = `${data.row_count.toLocaleString()} rows • ${state.sheets.length} sheet(s)`;
      populateColumns(data.columns, data.detected_column);
    } catch (err) {
      showError(err.message);
    }
  });

  els.columnSelect.addEventListener("change", () => {
    els.autoColTag.classList.add("hidden");
  });

  async function handleMasterFileUpload(file) {
    clearError();
    els.masterFileName.textContent = `Uploading ${file.name}...`;
    const form = new FormData();
    form.append("file", file);
    try {
      const resp = await fetch("/api/inspect_master", { method: "POST", body: form });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to read master list");
      state.masterId = data.master_id;
      state.masterSheets = data.sheets || [];
      els.masterFileName.textContent = data.filename;
      els.masterFileMeta.textContent = `${data.unique_count.toLocaleString()} official parent names loaded`;

      els.masterSheetSelect.innerHTML = "";
      data.sheets.forEach((s) => {
        const opt = document.createElement("option");
        opt.value = s;
        opt.textContent = s;
        els.masterSheetSelect.appendChild(opt);
      });
      els.masterSheetWrap.classList.toggle("hidden", data.sheets.length <= 1);

      els.masterColSelect.innerHTML = "";
      data.columns.forEach((c) => {
        const opt = document.createElement("option");
        opt.value = c;
        opt.textContent = c.replace(/\s+/g, " ");
        if (c === data.selected_column) opt.selected = true;
        els.masterColSelect.appendChild(opt);
      });

      els.masterMemberSelect.innerHTML = "";
      const noneOpt = document.createElement("option");
      noneOpt.value = "";
      noneOpt.textContent = "None (1-column list)";
      els.masterMemberSelect.appendChild(noneOpt);
      data.columns.forEach((c) => {
        const opt = document.createElement("option");
        opt.value = c;
        opt.textContent = c.replace(/\s+/g, " ");
        if (data.member_column && c === data.member_column) opt.selected = true;
        els.masterMemberSelect.appendChild(opt);
      });
      els.masterMemberWrap.classList.toggle("hidden", data.columns.length < 2);

      els.masterSelectors.classList.remove("hidden");
    } catch (err) {
      clearMaster();
      showError(err.message);
    }
  }

  function clearMaster() {
    state.masterId = null;
    state.masterSheets = [];
    els.masterFileInput.value = "";
    els.masterFileName.textContent = "Upload official parent group names (optional)";
    els.masterFileMeta.textContent = "Matches to master first; falls back to discovery for new names";
    els.masterSelectors.classList.add("hidden");
  }
  els.clearMasterBtn.addEventListener("click", clearMaster);

  // Settings panel toggle & syncing
  els.settingsToggleBtn.addEventListener("click", () => {
    const isHidden = els.settingsPanel.classList.toggle("hidden");
    els.settingsArrow.innerHTML = isHidden ? "&#9654;" : "&#9660;";
    els.settingsToggleBtn.setAttribute("aria-expanded", String(!isHidden));
  });

  function updateSettingBadges() {
    els.badgeThreshold.textContent = els.fuzzyThreshold.value;
    els.badgeMinFamily.textContent = els.minFamilySize.value;
    els.badgeSuffix.textContent = els.suffixMode.value;
  }

  els.fuzzyThresholdRange.addEventListener("input", () => {
    els.fuzzyThreshold.value = els.fuzzyThresholdRange.value;
    updateSettingBadges();
  });
  els.fuzzyThreshold.addEventListener("input", () => {
    els.fuzzyThresholdRange.value = els.fuzzyThreshold.value;
    updateSettingBadges();
  });
  els.minFamilySize.addEventListener("input", updateSettingBadges);
  els.suffixMode.addEventListener("change", updateSettingBadges);

  // Config word-list tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.configLists[state.activeListTab] = els.configEditor.value;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.activeListTab = btn.dataset.list;
      els.configEditor.value = state.configLists[state.activeListTab] || "";
    });
  });

  els.configEditor.addEventListener("input", () => {
    state.configLists[state.activeListTab] = els.configEditor.value;
  });

  els.reloadConfigBtn.addEventListener("click", async () => {
    await loadConfig();
    els.configStatusMsg.textContent = "Reloaded from /config";
    setTimeout(() => (els.configStatusMsg.textContent = ""), 2500);
  });

  els.saveConfigBtn.addEventListener("click", async () => {
    state.configLists[state.activeListTab] = els.configEditor.value;
    try {
      const resp = await fetch("/api/config/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lists: state.configLists }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to save config");
      els.configStatusMsg.textContent = "Saved to /config!";
      setTimeout(() => (els.configStatusMsg.textContent = ""), 2500);
    } catch (err) {
      showError(err.message);
    }
  });

  // Extract Parent Names
  els.extractBtn.addEventListener("click", async () => {
    if (!state.fileId) return;
    clearError();
    state.configLists[state.activeListTab] = els.configEditor.value;

    els.extractBtn.disabled = true;
    els.extractSpinner.classList.remove("hidden");

    const payload = {
      file_id: state.fileId,
      sheet_name: els.sheetSelect.value || state.selectedSheet,
      agent_column: els.columnSelect.value,
      master_id: state.masterId,
      master_sheet: els.masterSheetSelect.value || null,
      master_column: els.masterColSelect.value || null,
      master_member_column: els.masterMemberSelect.value || null,
      fuzzy_threshold: parseInt(els.fuzzyThreshold.value, 10) || 90,
      min_family_size: parseInt(els.minFamilySize.value, 10) || 2,
      suffix_mode: els.suffixMode.value || "Never",
      config_lists: state.configLoaded ? state.configLists : null,
      save_new_groups: els.saveNewGroupsCheckbox.checked,
      preview_only: els.previewOnlyCheckbox.checked,
      review_only: true,
    };

    try {
      const resp = await fetch("/api/extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Extraction failed");

      state.jobId = data.job_id;
      state.resultColumns = data.columns;
      state.agentColumn = data.agent_column;
      state.page = 1;
      state.totalFiltered = data.total_filtered;

      els.searchInput.value = "";
      els.confidenceFilter.value = "All";
      els.reviewOnlyCheckbox.checked = true;
      els.statusFilter.value = "Needs Review";
      els.actionFeedback.textContent = "";

      updateSummary(data.summary);
      renderRegistryStatus(data.registry);
      updateActiveCard("Needs Review");
      els.elapsedLabel.textContent = `Processed in ${data.elapsed_ms} ms`;
      renderHeader();
      renderRows(data.rows);
      updatePagination();
      els.resultsSection.classList.remove("hidden");
      els.registrySection.classList.remove("hidden");
      await loadRegistryGroups(data.relevant_groups || []);
    } catch (err) {
      showError(err.message);
    } finally {
      els.extractBtn.disabled = false;
      els.extractSpinner.classList.add("hidden");
    }
  });

  function updateSummary(summary) {
    els.statTotalRows.textContent = (summary.total_rows || 0).toLocaleString();
    els.statUniqueNames.textContent = (summary.unique_names || 0).toLocaleString();
    els.statParentsFound.textContent = (summary.parents_found || 0).toLocaleString();
    els.statMatchedMaster.textContent = (summary.matched_to_master || 0).toLocaleString();
    els.statMatchedAutoCreated.textContent = (summary.matched_to_auto_created_group || 0).toLocaleString();
    els.statStandalone.textContent = (summary.standalone || 0).toLocaleString();
    els.statNeedsReview.textContent = (summary.needs_review || 0).toLocaleString();
  }

  function updateActiveCard(statusVal) {
    document.querySelectorAll(".stat-card[data-status-card]").forEach((card) => {
      card.classList.toggle("active-card", card.dataset.statusCard === statusVal);
    });
  }

  const NEW_COLUMNS = new Set([
    "Parent Name",
    "Group Size",
    "Confidence",
    "Status",
    "Source",
    "Match Reason",
  ]);

  function renderHeader() {
    els.tableHead.innerHTML = "";
    const tr = document.createElement("tr");
    state.resultColumns.forEach((col) => {
      const th = document.createElement("th");
      th.textContent = col.replace(/\s+/g, " ");
      if (NEW_COLUMNS.has(col)) th.classList.add("col-new");
      tr.appendChild(th);
    });
    els.tableHead.appendChild(tr);
  }

  function statusBadgeClass(statusVal) {
    if (statusVal === "Matched to master") return "badge-status-master";
    if (statusVal === "Matched to auto-created group") return "badge-status-auto-created";
    if (statusVal === "Standalone") return "badge-status-standalone";
    return "badge-status-review";
  }

  function renderRows(rows) {
    els.tableBody.innerHTML = "";
    if (!rows || rows.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = Math.max(1, state.resultColumns.length);
      td.textContent = els.reviewOnlyCheckbox.checked
        ? "No rows need review! Uncheck 'Needs Review only' or click a status card to inspect other rows."
        : "No matching rows found.";
      td.style.textAlign = "center";
      td.style.padding = "20px";
      tr.appendChild(td);
      els.tableBody.appendChild(tr);
      return;
    }

    const frag = document.createDocumentFragment();
    rows.forEach((row) => {
      const tr = document.createElement("tr");
      if (row["Status"] === "Needs Review") {
        tr.classList.add("row-review");
      }

      state.resultColumns.forEach((col) => {
        const td = document.createElement("td");
        const val = row[col] ?? "";

        if (col === "Parent Name") {
          const inp = document.createElement("input");
          inp.type = "text";
          inp.className = "parent-input";
          inp.value = val;
          inp.dataset.original = val;
          inp.dataset.rowIdx = row._row_idx;
          if (row["Match Reason"] === "manual edit") {
            inp.classList.add("edited");
          }
          inp.addEventListener("keydown", (e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              inp.blur();
            }
          });
          inp.addEventListener("blur", () => saveParentEdit(inp, tr));
          td.appendChild(inp);
        } else if (col === "Confidence") {
          const badge = document.createElement("span");
          badge.className = `badge badge-${val.toLowerCase()}`;
          badge.textContent = val;
          td.appendChild(badge);
        } else if (col === "Status") {
          const badge = document.createElement("span");
          badge.className = `badge ${statusBadgeClass(val)}`;
          badge.textContent = val;
          td.appendChild(badge);
        } else {
          td.textContent = val;
          td.title = val;
        }
        tr.appendChild(td);
      });
      frag.appendChild(tr);
    });
    els.tableBody.appendChild(frag);
  }

  async function saveParentEdit(inputEl, trEl) {
    const newVal = inputEl.value.trim();
    if (newVal === inputEl.dataset.original) return;
    const rowIdx = parseInt(inputEl.dataset.rowIdx, 10);
    const applyAll = els.applyAllSameAgent.checked;
    try {
      const resp = await fetch("/api/edit_cell", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_id: state.jobId,
          row_idx: rowIdx,
          parent_name: newVal,
          apply_to_same_agent: applyAll,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to save edit");
      inputEl.dataset.original = newVal;
      inputEl.classList.add("edited");
      trEl.classList.remove("row-review");
      updateSummary(data.summary);
      await Promise.all([
        loadRegistryGroups(data.relevant_groups || []),
        loadRegistryStatus(),
      ]);
      if (applyAll && data.updated_count > 1) {
        fetchRows();
      }
    } catch (err) {
      showError(err.message);
    }
  }

  async function fetchRows() {
    if (!state.jobId) return;
    const params = new URLSearchParams({
      job_id: state.jobId,
      page: String(state.page),
      page_size: String(state.pageSize),
      review_only: String(els.reviewOnlyCheckbox.checked),
      status: els.statusFilter.value,
      confidence: els.confidenceFilter.value,
      search: els.searchInput.value.trim(),
    });
    try {
      const resp = await fetch(`/api/rows?${params.toString()}`);
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to load rows");
      state.totalFiltered = data.total_filtered;
      renderRows(data.rows);
      updatePagination();
    } catch (err) {
      showError(err.message);
    }
  }

  function updatePagination() {
    const total = state.totalFiltered;
    const start = total === 0 ? 0 : (state.page - 1) * state.pageSize + 1;
    const end = Math.min(total, state.page * state.pageSize);
    els.pageInfo.textContent = `Showing ${start.toLocaleString()}–${end.toLocaleString()} of ${total.toLocaleString()}`;
    els.prevPageBtn.disabled = state.page <= 1;
    els.nextPageBtn.disabled = end >= total;
  }

  let searchTimer = null;
  els.searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.page = 1;
      fetchRows();
    }, 220);
  });

  els.confidenceFilter.addEventListener("change", () => {
    state.page = 1;
    fetchRows();
  });

  els.statusFilter.addEventListener("change", () => {
    const val = els.statusFilter.value;
    els.reviewOnlyCheckbox.checked = val === "Needs Review";
    updateActiveCard(val);
    state.page = 1;
    fetchRows();
  });

  els.reviewOnlyCheckbox.addEventListener("change", () => {
    const isRev = els.reviewOnlyCheckbox.checked;
    els.statusFilter.value = isRev ? "Needs Review" : "All";
    updateActiveCard(els.statusFilter.value);
    state.page = 1;
    fetchRows();
  });

  document.querySelectorAll(".stat-card[data-status-card]").forEach((card) => {
    card.addEventListener("click", () => {
      const targetStatus = card.dataset.statusCard;
      els.statusFilter.value = targetStatus;
      els.reviewOnlyCheckbox.checked = targetStatus === "Needs Review";
      updateActiveCard(targetStatus);
      state.page = 1;
      fetchRows();
    });
  });

  els.acceptStandaloneBtn.addEventListener("click", async () => {
    if (!state.jobId) return;
    clearError();
    try {
      const resp = await fetch("/api/accept_standalone", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: state.jobId }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to accept standalone rows");
      updateSummary(data.summary);
      els.actionFeedback.textContent = `Accepted ${data.accepted_count.toLocaleString()} Standalone row(s)`;
      setTimeout(() => (els.actionFeedback.textContent = ""), 3500);
      fetchRows();
    } catch (err) {
      showError(err.message);
    }
  });

  els.prevPageBtn.addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      fetchRows();
    }
  });

  els.nextPageBtn.addEventListener("click", () => {
    if (state.page * state.pageSize < state.totalFiltered) {
      state.page += 1;
      fetchRows();
    }
  });

  els.downloadBtn.addEventListener("click", () => {
    if (!state.jobId) return;
    window.location.href = `/api/download/${encodeURIComponent(state.jobId)}`;
  });
})();
