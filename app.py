"""
Parent Name Extractor — Local Flask Web Application.

All processing runs 100% locally on the host machine (no external APIs or CDNs)
to protect confidential customer/agent data.
"""

from __future__ import annotations

import io
import time
import uuid
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import pandas as pd
from flask import Flask, jsonify, render_template, request, send_file

from extractor import (
    DEFAULT_CONFIG_DIR,
    STATUS_FAMILY_FOUND,
    STATUS_MATCHED_AUTO_CREATED,
    STATUS_MATCHED_MASTER,
    STATUS_NEEDS_REVIEW,
    STATUS_STANDALONE,
    SOURCE_AUTO_CREATED,
    SOURCE_MASTER,
    ExtractorConfig,
    _cell_to_str,
    detect_agent_column,
    process_dataframe_with_registry,
    read_config_texts,
)
from registry import MasterRegistry

BASE_DIR = Path(__file__).resolve().parent
CONFIG_DIR = DEFAULT_CONFIG_DIR

app = Flask(__name__, template_folder=str(BASE_DIR / "templates"), static_folder=str(BASE_DIR / "static"))
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 MB max upload

# In-memory session stores keyed by UUID (bounded & cleaned by TTL)
UPLOAD_STORE: dict[str, dict[str, Any]] = {}
JOB_STORE: dict[str, dict[str, Any]] = {}
STORE_TTL_SECONDS = 4 * 3600
MAX_STORED_ITEMS = 20
REGISTRY = MasterRegistry()


def _cleanup_stores() -> None:
    now = time.time()
    for store in (UPLOAD_STORE, JOB_STORE):
        expired = [k for k, v in store.items() if now - v.get("created_at", now) > STORE_TTL_SECONDS]
        for k in expired:
            store.pop(k, None)
        while len(store) > MAX_STORED_ITEMS:
            oldest_key = min(store.keys(), key=lambda k: store[k].get("created_at", 0))
            store.pop(oldest_key, None)


def _get_sheet_names(raw_bytes: bytes, filename: str) -> list[str]:
    ext = Path(filename).suffix.lower()
    if ext == ".csv":
        return ["CSV"]
    if ext in {".xlsx", ".xlsm"}:
        xl = pd.ExcelFile(io.BytesIO(raw_bytes), engine="openpyxl")
        return list(xl.sheet_names)
    if ext == ".xls":
        xl = pd.ExcelFile(io.BytesIO(raw_bytes), engine="xlrd")
        return list(xl.sheet_names)
    raise ValueError(f"Unsupported file type '{ext}'. Please upload a .xlsx, .xls, or .csv file.")


def _read_tabular(raw_bytes: bytes, filename: str, sheet_name: str | None = None) -> pd.DataFrame:
    if not raw_bytes or len(raw_bytes.strip()) == 0:
        raise ValueError("The uploaded file is empty.")

    ext = Path(filename).suffix.lower()
    if ext == ".csv":
        df_preview = None
        decoded_text = None
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                decoded_text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if decoded_text is None:
            raise ValueError("Could not decode the CSV file text encoding.")
        if not decoded_text.strip():
            raise ValueError("The uploaded CSV file is empty.")
        try:
            df_preview = pd.read_csv(io.StringIO(decoded_text), header=None, nrows=15, dtype=object)
        except pd.errors.EmptyDataError as exc:
            raise ValueError("The uploaded CSV file has no data.") from exc

        header_idx = _find_header_row(df_preview)
        df = pd.read_csv(io.StringIO(decoded_text), header=header_idx, dtype=object, keep_default_na=False)
        return _clean_column_names(df)

    if ext in {".xlsx", ".xlsm", ".xls"}:
        engine = "xlrd" if ext == ".xls" else "openpyxl"
        xl = pd.ExcelFile(io.BytesIO(raw_bytes), engine=engine)
        if not xl.sheet_names:
            raise ValueError("The Excel workbook contains no sheets.")
        target_sheet = sheet_name if (sheet_name and sheet_name in xl.sheet_names) else xl.sheet_names[0]
        df_preview = pd.read_excel(xl, sheet_name=target_sheet, header=None, nrows=15, dtype=object)
        if df_preview.empty or df_preview.dropna(how="all").empty:
            raise ValueError(f"Sheet '{target_sheet}' is empty.")
        header_idx = _find_header_row(df_preview)
        df = pd.read_excel(xl, sheet_name=target_sheet, header=header_idx, dtype=object)
        if df.empty:
            raise ValueError(f"Sheet '{target_sheet}' has headers but no data rows.")
        return _clean_column_names(df)

    raise ValueError(f"Unsupported file type '{ext}'. Please upload .xlsx, .xls, or .csv.")


def _find_header_row(df_head: pd.DataFrame) -> int:
    """Find first non-empty row to handle leading blank rows (like Unique_agent_names.xlsx)."""
    for i in range(len(df_head)):
        row_vals = [v for v in df_head.iloc[i].tolist() if pd.notna(v) and str(v).strip() != ""]
        if row_vals:
            return i
    return 0


def _clean_column_names(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure every column has a unique non-empty string name without altering data."""
    new_cols: list[str] = []
    seen: dict[str, int] = {}
    for idx, col in enumerate(df.columns):
        name = "" if pd.isna(col) else str(col).strip()
        if not name or name.startswith("Unnamed:"):
            name = f"Column {idx + 1}"
        base = name
        if base in seen:
            seen[base] += 1
            name = f"{base} ({seen[base]})"
        else:
            seen[base] = 1
        new_cols.append(name)
    out = df.copy()
    out.columns = new_cols
    return out


def _read_master_list(
    raw_bytes: bytes,
    filename: str,
    sheet_name: str | None = None,
    column_name: str | None = None,
    member_column: str | None = None,
) -> list[str | tuple[str, str]]:
    ext = Path(filename).suffix.lower()
    if ext == ".txt":
        text = raw_bytes.decode("utf-8-sig", errors="replace")
        names = [line.strip() for line in text.splitlines() if line.strip()]
        if not names:
            raise ValueError("The uploaded master .txt file is empty.")
        return names

    df_m = _read_tabular(raw_bytes, filename, sheet_name=sheet_name)
    if df_m.empty:
        raise ValueError("The uploaded master list contains no rows.")
    target_col = column_name if (column_name and column_name in df_m.columns) else None
    if target_col is None:
        for col in df_m.columns:
            low = col.lower()
            if any(k in low for k in ("group", "parent", "master", "name")):
                target_col = col
                break
        if target_col is None:
            target_col = df_m.columns[0]

    grp_vals = [_cell_to_str(v) for v in df_m[target_col].tolist()]
    if member_column and member_column in df_m.columns and member_column != target_col:
        mem_vals = [_cell_to_str(v) for v in df_m[member_column].tolist()]
        pairs: list[str | tuple[str, str]] = [
            (m, g) if m else g
            for m, g in zip(mem_vals, grp_vals)
            if g
        ]
        if not pairs:
            raise ValueError("The selected master columns contain no values.")
        return pairs

    names: list[str | tuple[str, str]] = [v for v in grp_vals if v]
    if not names:
        raise ValueError("The selected master column contains no values.")
    return names


def _compute_summary(df: pd.DataFrame, agent_column: str) -> dict[str, int]:
    total_rows = len(df)
    non_blank_agents = {_cell_to_str(v) for v in df[agent_column].tolist() if _cell_to_str(v)}
    parents_found = {str(v).strip() for v in df["Parent Name"].tolist() if str(v).strip()}
    status_series = df["Status"]
    return {
        "total_rows": total_rows,
        "unique_names": len(non_blank_agents),
        "parents_found": len(parents_found),
        "matched_to_master": int((status_series == STATUS_MATCHED_MASTER).sum()),
        "matched_to_auto_created_group": int((status_series == STATUS_MATCHED_AUTO_CREATED).sum()),
        # Keep the former summary key for clients that have not yet updated.
        "family_found": int((status_series == STATUS_MATCHED_AUTO_CREATED).sum()),
        "standalone": int((status_series == STATUS_STANDALONE).sum()),
        "needs_review": int((status_series == STATUS_NEEDS_REVIEW).sum()),
    }


def _serialize_rows(df: pd.DataFrame, indices: list[int]) -> list[dict[str, Any]]:
    cols = list(df.columns)
    rows: list[dict[str, Any]] = []
    for idx in indices:
        rec: dict[str, Any] = {"_row_idx": int(idx)}
        row_vals = df.iloc[idx].tolist()
        for col, val in zip(cols, row_vals):
            rec[col] = "" if (val is None or (isinstance(val, float) and pd.isna(val)) or pd.isna(val)) else str(val)
        rows.append(rec)
    return rows


def _relevant_registry_groups(
    df: pd.DataFrame,
    agent_column: str,
) -> list[dict[str, Any]]:
    registry_groups = REGISTRY.get_groups()
    registry_by_name = {
        str(group["group_name"]).casefold(): group
        for group in registry_groups
    }
    relevant: dict[str, dict[str, Any]] = {}
    relevant_statuses = {
        STATUS_MATCHED_MASTER,
        STATUS_MATCHED_AUTO_CREATED,
        STATUS_NEEDS_REVIEW,
    }

    for _, row in df.iterrows():
        status = str(row["Status"])
        group_name = _cell_to_str(row["Parent Name"])
        if status not in relevant_statuses or not group_name:
            continue
        key = group_name.casefold()
        if key in relevant:
            member = _cell_to_str(row[agent_column])
            if member and member not in relevant[key]["members"]:
                relevant[key]["members"].append(member)
            continue

        registered_group = registry_by_name.get(key)
        if registered_group is not None:
            relevant[key] = registered_group
            continue

        run_source = _cell_to_str(row["Source"])
        if not run_source:
            run_source = "Needs Review" if status == STATUS_NEEDS_REVIEW else SOURCE_AUTO_CREATED
        member = _cell_to_str(row[agent_column])
        relevant[key] = {
            "group_name": group_name,
            "source": run_source,
            "times_used": 0,
            "members": [member] if member else [],
        }

    return list(relevant.values())


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/config", methods=["GET"])
def get_config():
    return jsonify({
        "defaults": {
            "fuzzy_threshold": 90,
            "min_family_size": 2,
            "suffix_mode": "Never",
        },
        "lists": read_config_texts(CONFIG_DIR),
    })


@app.route("/api/registry/status", methods=["GET"])
def registry_status():
    return jsonify(REGISTRY.status())


@app.route("/api/registry/groups", methods=["GET"])
def registry_groups():
    return jsonify({"groups": REGISTRY.get_groups()})


@app.route("/api/registry/rename", methods=["POST"])
def rename_registry_group():
    data = request.get_json(silent=True) or {}
    try:
        REGISTRY.rename_group(str(data.get("old_name", "")), str(data.get("new_name", "")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Could not rename registry group: {exc}"}), 500
    return jsonify({"status": REGISTRY.status(), "groups": REGISTRY.get_groups()})


@app.route("/api/registry/merge", methods=["POST"])
def merge_registry_groups():
    data = request.get_json(silent=True) or {}
    try:
        REGISTRY.merge_groups(
            str(data.get("source_name", "")),
            str(data.get("survivor_name", "")),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Could not merge registry groups: {exc}"}), 500
    return jsonify({"status": REGISTRY.status(), "groups": REGISTRY.get_groups()})


@app.route("/api/registry/remove", methods=["POST"])
def remove_registry_group():
    data = request.get_json(silent=True) or {}
    try:
        REGISTRY.remove_group(str(data.get("group_name", "")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Could not remove registry group: {exc}"}), 500
    return jsonify({"status": REGISTRY.status(), "groups": REGISTRY.get_groups()})


@app.route("/api/config/save", methods=["POST"])
def save_config():
    data = request.get_json(silent=True) or {}
    lists = data.get("lists") or {}
    file_map = {
        "legal_suffixes": "legal_suffixes.txt",
        "branch_words": "branch_words.txt",
        "geography": "geography.txt",
        "generic_words": "generic_words.txt",
    }
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    for key, fname in file_map.items():
        if key in lists and isinstance(lists[key], str):
            (CONFIG_DIR / fname).write_text(lists[key], encoding="utf-8")
    return jsonify({"status": "saved", "lists": read_config_texts(CONFIG_DIR)})


@app.route("/api/inspect", methods=["POST"])
def inspect_upload():
    _cleanup_stores()
    if "file" not in request.files:
        return jsonify({"error": "No file was uploaded."}), 400
    uploaded = request.files["file"]
    filename = uploaded.filename or "upload.xlsx"
    raw_bytes = uploaded.read()
    try:
        sheets = _get_sheet_names(raw_bytes, filename)
        selected_sheet = sheets[0]
        df = _read_tabular(raw_bytes, filename, sheet_name=selected_sheet)
        detected_col = detect_agent_column(df)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400

    file_id = str(uuid.uuid4())
    UPLOAD_STORE[file_id] = {
        "created_at": time.time(),
        "filename": filename,
        "raw_bytes": raw_bytes,
        "sheets": sheets,
    }
    return jsonify({
        "file_id": file_id,
        "filename": filename,
        "sheets": sheets,
        "selected_sheet": selected_sheet,
        "columns": list(df.columns),
        "detected_column": detected_col,
        "row_count": len(df),
    })


@app.route("/api/inspect_sheet", methods=["POST"])
def inspect_sheet():
    data = request.get_json(silent=True) or {}
    file_id = data.get("file_id")
    sheet_name = data.get("sheet_name")
    item = UPLOAD_STORE.get(file_id)
    if not item:
        return jsonify({"error": "Uploaded file session expired. Please re-upload the file."}), 404
    try:
        df = _read_tabular(item["raw_bytes"], item["filename"], sheet_name=sheet_name)
        detected_col = detect_agent_column(df)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({
        "file_id": file_id,
        "selected_sheet": sheet_name,
        "columns": list(df.columns),
        "detected_column": detected_col,
        "row_count": len(df),
    })


@app.route("/api/inspect_master", methods=["POST"])
def inspect_master():
    _cleanup_stores()
    if "file" not in request.files:
        return jsonify({"error": "No master file uploaded."}), 400
    uploaded = request.files["file"]
    filename = uploaded.filename or "master.xlsx"
    raw_bytes = uploaded.read()
    try:
        ext = Path(filename).suffix.lower()
        member_col = None
        if ext == ".txt":
            names = _read_master_list(raw_bytes, filename)
            sheets = ["TXT"]
            cols = ["Group Name"]
            selected_col = "Group Name"
            count = len(names)
        else:
            sheets = _get_sheet_names(raw_bytes, filename)
            df_m = _read_tabular(raw_bytes, filename, sheet_name=sheets[0])
            cols = list(df_m.columns)
            selected_col = cols[0]
            for c in cols:
                if any(k in c.lower() for k in ("group", "parent", "master")):
                    selected_col = c
                    break
            else:
                for c in cols:
                    if "name" in c.lower():
                        selected_col = c
                        break
            # Detect optional known-member column if multi-column master file (e.g. Col A Agent, Col B Group)
            if len(cols) >= 2:
                other_cols = [c for c in cols if c != selected_col]
                for c in other_cols:
                    if any(k in c.lower() for k in ("agent", "member", "customer", "company", "variation")):
                        member_col = c
                        break
            names = _read_master_list(raw_bytes, filename, sheet_name=sheets[0], column_name=selected_col, member_column=member_col)
            count = len({g[1] if isinstance(g, tuple) else g for g in names})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400

    master_id = str(uuid.uuid4())
    UPLOAD_STORE[master_id] = {
        "created_at": time.time(),
        "filename": filename,
        "raw_bytes": raw_bytes,
        "sheets": sheets,
    }
    return jsonify({
        "master_id": master_id,
        "filename": filename,
        "sheets": sheets,
        "columns": cols,
        "selected_column": selected_col,
        "member_column": member_col,
        "unique_count": count,
    })


@app.route("/api/extract", methods=["POST"])
def run_extraction():
    _cleanup_stores()
    data = request.get_json(silent=True) or {}
    file_id = data.get("file_id")
    sheet_name = data.get("sheet_name")
    agent_column = data.get("agent_column")

    upload_item = UPLOAD_STORE.get(file_id)
    if not upload_item:
        return jsonify({"error": "Uploaded file session expired. Please re-upload the file."}), 404

    try:
        df = _read_tabular(upload_item["raw_bytes"], upload_item["filename"], sheet_name=sheet_name)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400

    if not agent_column or agent_column not in df.columns:
        return jsonify({"error": f"Selected column '{agent_column}' was not found in this sheet."}), 400

    master_names: list[str | tuple[str, str]] | None = None
    master_id = data.get("master_id")
    if master_id:
        master_item = UPLOAD_STORE.get(master_id)
        if not master_item:
            return jsonify({"error": "Master file session expired. Please re-upload the master list."}), 404
        try:
            master_names = _read_master_list(
                master_item["raw_bytes"],
                master_item["filename"],
                sheet_name=data.get("master_sheet"),
                column_name=data.get("master_column"),
                member_column=data.get("master_member_column"),
            )
        except Exception as exc:
            return jsonify({"error": f"Master list error: {exc}"}), 400

    save_new_groups = bool(data.get("save_new_groups", True))
    preview_only = bool(data.get("preview_only", False))
    if master_names and not preview_only:
        try:
            REGISTRY.merge_master(master_names)
        except Exception as exc:
            return jsonify({"error": f"Could not merge the master list into the registry: {exc}"}), 500

    overrides = data.get("config_lists")
    cfg = ExtractorConfig.from_dir(
        CONFIG_DIR,
        fuzzy_threshold=int(data.get("fuzzy_threshold", 90)),
        min_family_size=int(data.get("min_family_size", 2)),
        suffix_mode=str(data.get("suffix_mode", "Never")),
        overrides=overrides if isinstance(overrides, dict) else None,
    )

    t0 = time.perf_counter()
    try:
        registry_groups = REGISTRY.get_groups()
        registry_items = REGISTRY.get_master_items()
        if master_names:
            registry_items.extend(master_names)
        registry_sources = {
            str(group["group_name"]).casefold(): str(group["source"])
            for group in registry_groups
        }
        result_df, new_groups, registry_updates = process_dataframe_with_registry(
            df, agent_column, cfg, registry_items, registry_sources
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    if not preview_only:
        existing_groups = {str(group["group_name"]) for group in REGISTRY.get_groups()}
        updates_to_save = (
            registry_updates
            if save_new_groups
            else [update for update in registry_updates if update[0] in existing_groups]
        )
        try:
            REGISTRY.save_run(updates_to_save)
        except Exception as exc:
            return jsonify({"error": f"Could not save registry updates: {exc}"}), 500
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    job_id = str(uuid.uuid4())
    JOB_STORE[job_id] = {
        "created_at": time.time(),
        "filename": upload_item["filename"],
        "sheet_name": sheet_name,
        "agent_column": agent_column,
        "df": result_df,
        "new_groups": new_groups,
    }

    summary = _compute_summary(result_df, agent_column)
    relevant_groups = _relevant_registry_groups(result_df, agent_column)
    page_size = 100
    review_only = bool(data.get("review_only", True))
    if review_only:
        filtered_indices = result_df.index[result_df["Status"] == STATUS_NEEDS_REVIEW].tolist()
    else:
        filtered_indices = list(range(len(result_df)))
    first_indices = filtered_indices[:page_size]
    return jsonify({
        "job_id": job_id,
        "elapsed_ms": elapsed_ms,
        "columns": list(result_df.columns),
        "agent_column": agent_column,
        "summary": summary,
        "registry": REGISTRY.status(),
        "relevant_groups": relevant_groups,
        "rows": _serialize_rows(result_df, first_indices),
        "total_filtered": len(filtered_indices),
        "page": 1,
        "page_size": page_size,
    })


@app.route("/api/rows", methods=["GET"])
def get_rows():
    job_id = request.args.get("job_id", "")
    job = JOB_STORE.get(job_id)
    if not job:
        return jsonify({"error": "Processing session expired. Please run extraction again."}), 404

    df: pd.DataFrame = job["df"]
    agent_col: str = job["agent_column"]
    page = max(1, int(request.args.get("page", 1)))
    page_size = max(10, min(500, int(request.args.get("page_size", 100))))
    review_only = request.args.get("review_only", "false").lower() == "true"
    status_filter = request.args.get("status", "All")
    confidence = request.args.get("confidence", "All")
    search = request.args.get("search", "").strip().lower()

    mask = pd.Series(True, index=df.index)
    if review_only:
        mask &= df["Status"] == STATUS_NEEDS_REVIEW
    elif status_filter in {STATUS_MATCHED_MASTER, STATUS_MATCHED_AUTO_CREATED, STATUS_FAMILY_FOUND, STATUS_STANDALONE, STATUS_NEEDS_REVIEW}:
        normalized_status = STATUS_MATCHED_AUTO_CREATED if status_filter == STATUS_FAMILY_FOUND else status_filter
        mask &= df["Status"] == normalized_status
    if confidence in {"High", "Medium", "Low"}:
        mask &= df["Confidence"] == confidence
    if search:
        s_agent = df[agent_col].astype(str).str.lower().str.contains(search, regex=False, na=False)
        s_parent = df["Parent Name"].astype(str).str.lower().str.contains(search, regex=False, na=False)
        s_reason = df["Match Reason"].astype(str).str.lower().str.contains(search, regex=False, na=False)
        mask &= s_agent | s_parent | s_reason

    matching_indices = df.index[mask].tolist()
    total_filtered = len(matching_indices)
    start = (page - 1) * page_size
    end = start + page_size
    page_indices = matching_indices[start:end]

    return jsonify({
        "rows": _serialize_rows(df, page_indices),
        "total_filtered": total_filtered,
        "page": page,
        "page_size": page_size,
    })


@app.route("/api/edit_cell", methods=["POST"])
def edit_cell():
    data = request.get_json(silent=True) or {}
    job_id = data.get("job_id", "")
    job = JOB_STORE.get(job_id)
    if not job:
        return jsonify({"error": "Processing session expired."}), 404

    df: pd.DataFrame = job["df"]
    agent_col: str = job["agent_column"]
    row_idx = int(data.get("row_idx", -1))
    new_parent = str(data.get("parent_name", "")).strip()
    apply_same = bool(data.get("apply_to_same_agent", True))

    if row_idx < 0 or row_idx >= len(df):
        return jsonify({"error": "Invalid row index."}), 400

    target_agent = _cell_to_str(df.at[row_idx, agent_col])
    canonical_source = SOURCE_AUTO_CREATED
    if new_parent:
        registry_groups = REGISTRY.get_groups()
        canonical_parent = next(
            (
                str(group["group_name"])
                for group in registry_groups
                if str(group["group_name"]).casefold() == new_parent.casefold()
            ),
            new_parent,
        )
        matching_group = next(
            (
                group
                for group in registry_groups
                if str(group["group_name"]).casefold() == canonical_parent.casefold()
            ),
            None,
        )
        if matching_group is not None:
            canonical_source = str(matching_group["source"])
        if target_agent:
            try:
                REGISTRY.save_run([(canonical_parent, SOURCE_AUTO_CREATED, target_agent)])
            except Exception as exc:
                return jsonify({"error": f"Could not save the edited group to the registry: {exc}"}), 500
            new_groups = job.setdefault("new_groups", [])
            group_entry = next(
                (group for group in new_groups if group["group_name"] == canonical_parent),
                None,
            )
            if group_entry is None and matching_group is None:
                new_groups.append({
                    "group_name": canonical_parent,
                    "source": SOURCE_AUTO_CREATED,
                    "members": [target_agent],
                })
            elif group_entry is not None and target_agent not in group_entry["members"]:
                group_entry["members"].append(target_agent)
        new_parent = canonical_parent

    if apply_same and target_agent:
        same_mask = df[agent_col].apply(_cell_to_str) == target_agent
        is_group = int(df.loc[same_mask, "Group Size"].max()) >= 2
        new_status = (
            STATUS_MATCHED_MASTER if canonical_source == SOURCE_MASTER else STATUS_MATCHED_AUTO_CREATED
        ) if is_group else STATUS_STANDALONE
        df.loc[same_mask, "Parent Name"] = new_parent
        df.loc[same_mask, "Status"] = new_status
        df.loc[same_mask, "Source"] = canonical_source if is_group else ""
        df.loc[same_mask, "Confidence"] = "High"
        df.loc[same_mask, "Match Reason"] = "manual edit"
        updated_count = int(same_mask.sum())
    else:
        is_group = int(df.at[row_idx, "Group Size"]) >= 2
        new_status = (
            STATUS_MATCHED_MASTER if canonical_source == SOURCE_MASTER else STATUS_MATCHED_AUTO_CREATED
        ) if is_group else STATUS_STANDALONE
        df.at[row_idx, "Parent Name"] = new_parent
        df.at[row_idx, "Status"] = new_status
        df.at[row_idx, "Source"] = canonical_source if is_group else ""
        df.at[row_idx, "Confidence"] = "High"
        df.at[row_idx, "Match Reason"] = "manual edit"
        updated_count = 1

    return jsonify({
        "updated_count": updated_count,
        "summary": _compute_summary(df, agent_col),
        "relevant_groups": _relevant_registry_groups(df, agent_col),
    })


@app.route("/api/accept_standalone", methods=["POST"])
def accept_standalone():
    data = request.get_json(silent=True) or {}
    job_id = data.get("job_id", "")
    job = JOB_STORE.get(job_id)
    if not job:
        return jsonify({"error": "Processing session expired."}), 404

    df: pd.DataFrame = job["df"]
    agent_col: str = job["agent_column"]
    mask = df["Status"] == STATUS_STANDALONE
    count = int(mask.sum())
    if count > 0:
        df.loc[mask, "Confidence"] = "High"
        df.loc[mask, "Match Reason"] = "standalone (accepted)"

    return jsonify({
        "accepted_count": count,
        "summary": _compute_summary(df, agent_col),
    })


@app.route("/api/download/<job_id>", methods=["GET"])
def download_excel(job_id: str):
    job = JOB_STORE.get(job_id)
    if not job:
        return jsonify({"error": "Processing session expired. Please run extraction again."}), 404

    df: pd.DataFrame = job["df"]
    orig_stem = Path(job["filename"]).stem

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Extracted Parents"

    headers = list(df.columns)
    ws.append(headers)

    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    new_col_fill = PatternFill(start_color="0F4C81", end_color="0F4C81", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    review_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")

    new_col_set = {"Parent Name", "Group Size", "Confidence", "Status", "Source", "Match Reason"}
    status_col_idx = headers.index("Status") + 1

    for col_idx, col_name in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = new_col_fill if col_name in new_col_set else header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="center")

    ws.freeze_panes = "A2"

    # Stream rows into openpyxl preserving original values verbatim
    col_lists = [df[c].tolist() for c in headers]
    full_row_highlight = len(df) <= 10000
    parent_col_idx = headers.index("Parent Name") + 1

    for r_idx, row_vals in enumerate(zip(*col_lists), start=2):
        cleaned_row = [
            None if (v is None or (isinstance(v, float) and pd.isna(v)) or pd.isna(v)) else v
            for v in row_vals
        ]
        ws.append(cleaned_row)
        if cleaned_row[status_col_idx - 1] == STATUS_NEEDS_REVIEW:
            if full_row_highlight:
                for c_idx in range(1, len(headers) + 1):
                    ws.cell(row=r_idx, column=c_idx).fill = review_fill
            else:
                ws.cell(row=r_idx, column=parent_col_idx).fill = review_fill
                ws.cell(row=r_idx, column=status_col_idx).fill = review_fill

    # Auto-fit column widths (capped for readability)
    for col_idx, col_name in enumerate(headers, start=1):
        max_len = len(str(col_name))
        sample_limit = min(len(df) + 1, 500)
        for r_idx in range(2, sample_limit + 1):
            val = ws.cell(row=r_idx, column=col_idx).value
            if val is not None:
                max_len = max(max_len, len(str(val)))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 4, 12), 52)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    return send_file(
        buf,
        as_attachment=True,
        download_name=f"{orig_stem}_parent_names.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
