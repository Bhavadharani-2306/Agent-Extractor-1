"""
Test suite & benchmark report generator for Parent Name Extractor.

Tests:
1. Unique_agent_names.xlsx (Column A -> expected Group Name in Column B).
   Reports exact-string match rate, normalized match rate, and every mismatch.
2. Agent_Group_Fuzzy_Match_Review.xlsx (sheet All_Matches, column 'Unmapped Agent Name')
   with master reference corpus (both 1-col group list and 2-col member->group corpus).
   Verifies Status values: 'Matched to master', 'Matched to auto-created group',
   'Standalone', 'Needs Review'.
3. Unit tests (blanks, numbers, UE/U, accents, special chars, suffix Auto mode, determinism,
   generic/geo 1st word -> Needs Review, ties -> Needs Review, 80-90 fuzzy -> Needs Review,
   distinctive singleton -> Standalone) and 50,000+ row performance benchmark.
4. Flask web API end-to-end tests (upload, multi-sheet switch, 2-col master corpus upload,
   default Needs Review filter, Accept all Standalone, inline edit, Excel download integrity).
5. Writes TEST_REPORT.md in the project root.
"""

from __future__ import annotations

import io
import sys
import tempfile
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module
from app import app as flask_app
from registry import MasterRegistry
from extractor import (
    STATUS_MATCHED_MASTER,
    STATUS_MATCHED_AUTO_CREATED,
    STATUS_NEEDS_REVIEW,
    STATUS_STANDALONE,
    ExtractorConfig,
    extract_unique_names,
    normalize_name,
    process_dataframe,
)


def _find_file(candidates: list[Path]) -> Path | None:
    for p in candidates:
        if p.exists():
            return p
    return None


def load_unique_agents_df() -> pd.DataFrame:
    xlsx_path = _find_file([
        ROOT / "Unique_agent_names.xlsx",
        ROOT / "Unique agent names.xlsx",
        ROOT.parent / "Unique_agent_names.xlsx",
        ROOT.parent / "Unique agent names.xlsx",
    ])
    raw = None
    if xlsx_path is not None:
        try:
            raw = pd.read_excel(xlsx_path, header=None)
        except PermissionError:
            raw = None
    if raw is None:
        scratch_csv = Path(
            r"C:\Users\R.BHAVADHARANI\.gemini\antigravity\brain\c5c67319-7a13-4abc-a7f5-613a030a0121\scratch\unique_agents.csv"
        )
        if not scratch_csv.exists():
            raise FileNotFoundError("Could not locate Unique_agent_names.xlsx or Unique agent names.xlsx")
        raw = pd.read_csv(scratch_csv, header=0)

    header_idx = 0
    for i in range(min(10, len(raw))):
        row_vals = [str(v).strip() for v in raw.iloc[i].tolist() if pd.notna(v)]
        if any("Group Name" in v for v in row_vals):
            header_idx = i
            break

    df = raw.iloc[header_idx + 1 :].copy()
    df.columns = [str(c).strip() for c in raw.iloc[header_idx].tolist()]
    df = df.dropna(subset=[df.columns[0]]).reset_index(drop=True)
    return df


def load_fuzzy_review_df() -> pd.DataFrame:
    xlsx_path = _find_file([
        ROOT / "Agent_Group_Fuzzy_Match_Review.xlsx",
        ROOT.parent / "Agent_Group_Fuzzy_Match_Review.xlsx",
    ])
    if xlsx_path is not None:
        try:
            return pd.read_excel(xlsx_path, sheet_name="All_Matches")
        except PermissionError:
            pass
    scratch_csv = Path(
        r"C:\Users\R.BHAVADHARANI\.gemini\antigravity\brain\c5c67319-7a13-4abc-a7f5-613a030a0121\scratch\fuzzy_review.csv"
    )
    if not scratch_csv.exists():
        raise FileNotFoundError("Could not locate Agent_Group_Fuzzy_Match_Review.xlsx")
    return pd.read_csv(scratch_csv)


def norm_cmp(s: str) -> str:
    _, disp, _ = normalize_name(s)
    return " ".join(disp)


def run_unique_agents_test(cfg: ExtractorConfig) -> tuple[int, float, float, list[dict]]:
    df = load_unique_agents_df()
    agent_col = df.columns[0]
    expected_col = df.columns[1]

    out = process_dataframe(df, agent_col, cfg)
    exact_matches = 0
    norm_matches = 0
    mismatches: list[dict] = []

    for idx, row in out.iterrows():
        agent = str(row[agent_col]).strip()
        expected = str(row[expected_col]).strip()
        got = str(row["Parent Name"]).strip()

        is_exact = got == expected
        is_norm = norm_cmp(got) == norm_cmp(expected)
        if is_exact:
            exact_matches += 1
        if is_norm:
            norm_matches += 1
        if not is_norm:
            mismatches.append({
                "row": idx + 1,
                "agent": agent,
                "expected": expected,
                "got": got,
                "group_size": row["Group Size"],
                "confidence": row["Confidence"],
                "status": row["Status"],
                "reason": row["Match Reason"],
            })

    total = len(out)
    return total, exact_matches / total * 100, norm_matches / total * 100, mismatches


def run_fuzzy_review_test(cfg: ExtractorConfig) -> dict:
    uniq_df = load_unique_agents_df()
    # Test with 2-column reference corpus (known members + official group names)
    master_corpus = [
        (str(r[uniq_df.columns[0]]).strip(), str(r[uniq_df.columns[1]]).strip())
        for _, r in uniq_df.iterrows()
    ]

    review_df = load_fuzzy_review_df()
    out = process_dataframe(review_df, "Unmapped Agent Name", cfg, master_names=master_corpus)

    counts = {
        STATUS_MATCHED_MASTER: int((out["Status"] == STATUS_MATCHED_MASTER).sum()),
        STATUS_MATCHED_AUTO_CREATED: int((out["Status"] == STATUS_MATCHED_AUTO_CREATED).sum()),
        STATUS_STANDALONE: int((out["Status"] == STATUS_STANDALONE).sum()),
        STATUS_NEEDS_REVIEW: int((out["Status"] == STATUS_NEEDS_REVIEW).sum()),
    }

    by_name = {row["Unmapped Agent Name"]: row for _, row in out.iterrows()}
    assertions = {
        "FALCON INTERNATIONAL matches FALCON FREIGHT via master corpus (NOT BEACON)": (
            by_name["FALCON INTERNATIONAL"]["Parent Name"] == "FALCON FREIGHT"
            and by_name["FALCON INTERNATIONAL"]["Status"] == STATUS_MATCHED_MASTER
        ),
        "HEPPNER GROUPE matches HEPPNER OVERSEAS via master brand prefix": (
            by_name["HEPPNER GROUPE"]["Parent Name"] == "HEPPNER OVERSEAS"
            and by_name["HEPPNER GROUPE"]["Status"] == STATUS_MATCHED_MASTER
        ),
        "PANDA LOGISTICS CO. LTD. hits tie (PANDA GLOBAL vs PANDA AIR EXPRESS) -> Needs Review": (
            by_name["PANDA LOGISTICS CO. LTD."]["Status"] == STATUS_NEEDS_REVIEW
        ),
        "TRANSVALASIA SDN BHD (87% vs TRANSVALAIR) -> Needs Review": (
            by_name["TRANSVALASIA SDN BHD"]["Status"] == STATUS_NEEDS_REVIEW
            and "87%" in by_name["TRANSVALASIA SDN BHD"]["Match Reason"]
        ),
        "SHANGHAI GLORY must NOT match SHANGHAI SMART & -> Needs Review": (
            "SMART" not in by_name["SHANGHAI GLORY INTERNATIONAL LOGISTICS CO., LTD"]["Parent Name"]
            and by_name["SHANGHAI GLORY INTERNATIONAL LOGISTICS CO., LTD"]["Status"] == STATUS_NEEDS_REVIEW
        ),
        "BEST GLOBAL must NOT match MN GLOBAL & -> Needs Review (generic 1st word)": (
            "MN GLOBAL" not in by_name["BEST GLOBAL LOGISTICS CO., LTD"]["Parent Name"]
            and by_name["BEST GLOBAL LOGISTICS CO., LTD"]["Status"] == STATUS_NEEDS_REVIEW
        ),
        "GEBRUEDER WEISS CHINA -> GEBRUDER WEISS (Matched to master)": (
            by_name["GEBRUEDER WEISS CHINA LIMITED NANJING"]["Parent Name"] == "GEBRUDER WEISS"
            and by_name["GEBRUEDER WEISS CHINA LIMITED NANJING"]["Status"] == STATUS_MATCHED_MASTER
        ),
        "RED-LINE SPEDITION -> REDLINE SPEDITION & LOGISTIK GMBH (Matched to master)": (
            by_name["RED-LINE SPEDITION UND LOGISTIK GMBH"]["Parent Name"] == "REDLINE SPEDITION & LOGISTIK GMBH"
            and by_name["RED-LINE SPEDITION UND LOGISTIK GMBH"]["Status"] == STATUS_MATCHED_MASTER
        ),
        "TRANSCAR PROJECT -> TRANSCAR PROJECTS LTD (Matched to master)": (
            by_name["TRANSCAR PROJECT LTD"]["Parent Name"] == "TRANSCAR PROJECTS LTD"
            and by_name["TRANSCAR PROJECT LTD"]["Status"] == STATUS_MATCHED_MASTER
        ),
        "BROEKMAN LOGISTICS B.V. -> BROEKMAN LOGISTICS GROUP (Matched to master)": (
            by_name["BROEKMAN LOGISTICS B.V."]["Parent Name"] == "BROEKMAN LOGISTICS GROUP"
            and by_name["BROEKMAN LOGISTICS B.V."]["Status"] == STATUS_MATCHED_MASTER
        ),
        "RL GLOBAL LOGISTICS -> R+L Global Logistics (Matched to master)": (
            by_name["RL GLOBAL LOGISTICS"]["Parent Name"] == "R+L Global Logistics"
            and by_name["RL GLOBAL LOGISTICS"]["Status"] == STATUS_MATCHED_MASTER
        ),
        "TROPI SEA & AIR variants -> auto-created group": (
            by_name["TROPI SEA & AIR CO. LTD."]["Parent Name"] == "TROPI SEA AIR"
            and by_name["TROPI SEA & AIR CO. LTD."]["Status"] == STATUS_MATCHED_AUTO_CREATED
            and by_name["TROPI SEA & AIR CO. LTD."]["Source"] == "Auto-created"
        ),
        "IMPERATIVE / MPERATIVE -> auto-created group": (
            by_name["IMPERATIVE LOGISTICS"]["Parent Name"] == "IMPERATIVE LOGISTICS"
            and by_name["IMPERATIVE LOGISTICS"]["Status"] == STATUS_MATCHED_AUTO_CREATED
            and by_name["IMPERATIVE LOGISTICS"]["Source"] == "Auto-created"
        ),
        "PETROBELL DMCC (distinctive singleton) -> Standalone": (
            by_name["PETROBELL DMCC"]["Parent Name"] == "PETROBELL DMCC"
            and by_name["PETROBELL DMCC"]["Status"] == STATUS_STANDALONE
        ),
        "MILAHA (distinctive singleton) -> Standalone": (
            by_name["MILAHA"]["Status"] == STATUS_STANDALONE
        ),
        "PT. MATS INTERNASIONAL INDONESIA (generic PT 1st word) -> Needs Review": (
            by_name["PT. MATS INTERNASIONAL INDONESIA"]["Status"] == STATUS_NEEDS_REVIEW
        ),
    }
    assert all(assertions.values()), f"Failed assertions: {[k for k, v in assertions.items() if not v]}"

    return {
        "total": len(out),
        "counts": counts,
        "assertions": assertions,
        "rows": out,
    }


def run_unit_and_perf_tests(cfg: ExtractorConfig) -> float:
    df_edge = pd.DataFrame({
        "Agent": [
            None,
            "",
            12345,
            "GEBRÜDER WEISS GMBH",
            "GEBRUEDER WEISS EOOD",
            "ALL-LINK LOGISTICS (GUANGZHOU) CO.,LTD",
            "ALL LINK LOGISTICS LTD",
            "RED-LINE SPEDITION UND LOGISTIK GMBH",
            "REDLINE SPEDITION & LOGISTIK GMBH",
            "TRANSCAR PROJECT LTD",
            "TRANSCAR PROJECTS LTD",
            "SHANGHAI SUNRISE LOGISTICS CO LTD",
            "MILAHA SHIPPING AGENCY",
        ]
    })
    res1 = process_dataframe(df_edge, "Agent", cfg)
    res2 = process_dataframe(df_edge, "Agent", cfg)
    assert res1.equals(res2), "Output is not deterministic!"

    assert res1.loc[0, "Status"] == STATUS_NEEDS_REVIEW
    assert res1.loc[3, "Parent Name"] == "GEBRUDER WEISS"
    assert res1.loc[3, "Status"] == STATUS_MATCHED_AUTO_CREATED
    assert res1.loc[3, "Source"] == "Auto-created"
    assert res1.loc[7, "Parent Name"] == res1.loc[8, "Parent Name"]
    assert res1.loc[11, "Status"] == STATUS_NEEDS_REVIEW  # SHANGHAI geo 1st word
    assert res1.loc[12, "Status"] == STATUS_STANDALONE    # distinctive singleton

    # Single-sibling reference corpus check: standalone in uploaded file matches master member
    res_single_master = extract_unique_names(
        ["BROEKMAN SHIPPING BV"],
        cfg,
        master_names=[("BROEKMAN INTERNATIONAL FREIGHT FORWARDING (SHANGHAI) CO., LTD.", "BROEKMAN LOGISTICS GROUP")],
    )
    assert res_single_master["BROEKMAN SHIPPING BV"].parent_name == "BROEKMAN LOGISTICS GROUP"
    assert res_single_master["BROEKMAN SHIPPING BV"].status == STATUS_MATCHED_MASTER
    assert res_single_master["BROEKMAN SHIPPING BV"].source == "Master"

    # Suffix Auto mode
    cfg_auto = ExtractorConfig.from_dir(suffix_mode="Auto")
    res_auto = extract_unique_names(
        ["ALL LINK LOGISTICS LTD", "ALL-LINK LOGISTICS (GUANGZHOU) CO.,LTD", "ALL-LINK LOGISTICS (JIANGSU)CO.,LTD"],
        cfg_auto,
    )
    assert res_auto["ALL LINK LOGISTICS LTD"].parent_name == "ALL LINK LOGISTICS LTD"

    # 50,000+ row benchmark
    base_names = load_unique_agents_df().iloc[:, 0].tolist()
    big_names = (base_names * 250)[:51250]
    df_big = pd.DataFrame({"Agent": big_names, "ID": range(len(big_names))})
    t0 = time.perf_counter()
    out_big = process_dataframe(df_big, "Agent", cfg)
    dt = time.perf_counter() - t0
    assert len(out_big) == 51250
    return dt


def run_web_app_tests() -> None:
    original_registry = app_module.REGISTRY
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            app_module.REGISTRY = MasterRegistry(Path(temp_dir) / "master_registry.sqlite3")
            app_module.REGISTRY.merge_master(["GEBRUDER WEISS"])
            _run_web_app_test_cases()
    finally:
        app_module.REGISTRY = original_registry


def _run_web_app_test_cases() -> None:
    client = flask_app.test_client()

    r = client.get("/")
    assert r.status_code == 200 and b"Matched to auto-created group" in r.data
    assert b'id="registrySection" class="card registry-card hidden"' in r.data
    assert b'id="registryStatus"' in r.data

    # Empty file error
    r_empty = client.post("/api/inspect", data={"file": (io.BytesIO(b""), "empty.csv")}, content_type="multipart/form-data")
    assert r_empty.status_code == 400

    # Multi-sheet upload + extract (default review_only=True) + Accept all Standalone + edit + download
    xlsx_buf = io.BytesIO()
    with pd.ExcelWriter(xlsx_buf, engine="openpyxl") as writer:
        pd.DataFrame({"Note": ["info"]}).to_excel(writer, sheet_name="Summary", index=False)
        pd.DataFrame({
            "RowID": [101, 102, 103, 104, 105, 106],
            "Company Name": [
                "GEBRUDER WEISS AG",
                "GEBRUEDER WEISS EOOD",
                "PETROBELL DMCC",
                "TROPI SEA & AIR CO. LTD.",
                "TROPI SEA & AIR LLC",
                "SHANGHAI SUNRISE CO LTD",
            ],
            "Amount": [500, 750, 200, 300, 350, 400],
        }).to_excel(writer, sheet_name="Agents", index=False)
    xlsx_buf.seek(0)

    r_up = client.post("/api/inspect", data={"file": (xlsx_buf, "test_book.xlsx")}, content_type="multipart/form-data")
    assert r_up.status_code == 200
    file_id = r_up.get_json()["file_id"]

    master_buf = io.BytesIO(b"Group Name\nGEBRUDER WEISS\n")
    r_master = client.post(
        "/api/inspect_master",
        data={"file": (master_buf, "master.csv")},
        content_type="multipart/form-data",
    )
    assert r_master.status_code == 200
    master_id = r_master.get_json()["master_id"]

    # Extract with default review_only=True
    r_ext = client.post("/api/extract", json={
        "file_id": file_id,
        "master_id": master_id,
        "sheet_name": "Agents",
        "agent_column": "Company Name",
        "fuzzy_threshold": 90,
        "min_family_size": 2,
        "suffix_mode": "Never",
    })
    assert r_ext.status_code == 200
    ext_json = r_ext.get_json()
    job_id = ext_json["job_id"]
    assert ext_json["summary"]["matched_to_master"] == 2
    assert ext_json["summary"]["matched_to_auto_created_group"] == 2
    assert ext_json["summary"]["standalone"] == 1
    assert ext_json["summary"]["needs_review"] == 1
    assert [group["group_name"] for group in ext_json["relevant_groups"]] == [
        "GEBRUDER WEISS",
        "TROPI SEA AIR",
        "SHANGHAI SUNRISE CO LTD",
    ]
    # Default filter returns only Needs Review row ("SHANGHAI SUNRISE CO LTD")
    assert ext_json["total_filtered"] == 1
    assert ext_json["rows"][0]["Status"] == STATUS_NEEDS_REVIEW

    r_auto_rows = client.get("/api/rows", query_string={
        "job_id": job_id,
        "status": STATUS_MATCHED_AUTO_CREATED,
        "review_only": "false",
    })
    auto_rows = r_auto_rows.get_json()["rows"]
    assert r_auto_rows.status_code == 200 and len(auto_rows) == 2
    assert all(row["Source"] == "Auto-created" for row in auto_rows)

    r_master_rows = client.get("/api/rows", query_string={
        "job_id": job_id,
        "status": STATUS_MATCHED_MASTER,
        "review_only": "false",
    })
    master_rows = r_master_rows.get_json()["rows"]
    assert r_master_rows.status_code == 200 and len(master_rows) == 2
    assert all(row["Source"] == "Master" for row in master_rows)

    # Accept all Standalone
    r_acc = client.post("/api/accept_standalone", json={"job_id": job_id})
    assert r_acc.status_code == 200 and r_acc.get_json()["accepted_count"] == 1

    # Inline edit on Needs Review row (row 5)
    r_edit = client.post("/api/edit_cell", json={"job_id": job_id, "row_idx": 5, "parent_name": "SHANGHAI SUNRISE"})
    assert r_edit.status_code == 200
    assert r_edit.get_json()["summary"]["needs_review"] == 0

    # Download Excel and verify original data intact + Status column present
    r_dl = client.get(f"/api/download/{job_id}")
    assert r_dl.status_code == 200
    dl_df = pd.read_excel(io.BytesIO(r_dl.data))
    assert list(dl_df.columns) == ["RowID", "Company Name", "Amount", "Parent Name", "Group Size", "Confidence", "Status", "Source", "Match Reason"]
    assert dl_df.loc[0, "Status"] == STATUS_MATCHED_MASTER
    assert dl_df.loc[0, "Source"] == "Master"
    assert pd.isna(dl_df.loc[2, "Source"])
    assert dl_df.loc[3, "Status"] == STATUS_MATCHED_AUTO_CREATED
    assert dl_df.loc[3, "Source"] == "Auto-created"
    assert dl_df["RowID"].tolist() == [101, 102, 103, 104, 105, 106]
    assert dl_df["Parent Name"].tolist() == [
        "GEBRUDER WEISS", "GEBRUDER WEISS", "PETROBELL DMCC",
        "TROPI SEA AIR", "TROPI SEA AIR", "SHANGHAI SUNRISE",
    ]

    app_module.REGISTRY.save_run([
        ("TEMP AUTO ONE", "Auto-created", "TEMP MEMBER ONE"),
        ("TEMP AUTO TWO", "Auto-created", "TEMP MEMBER TWO"),
        ("TEMP AUTO REMOVE", "Auto-created", "TEMP MEMBER REMOVE"),
    ])
    r_rename = client.post("/api/registry/rename", json={
        "old_name": "TEMP AUTO ONE",
        "new_name": "TEMP AUTO RENAMED",
    })
    assert r_rename.status_code == 200
    r_merge = client.post("/api/registry/merge", json={
        "source_name": "TEMP AUTO TWO",
        "survivor_name": "TEMP AUTO RENAMED",
    })
    assert r_merge.status_code == 200
    merged_group = next(
        group for group in r_merge.get_json()["groups"]
        if group["group_name"] == "TEMP AUTO RENAMED"
    )
    assert {"TEMP MEMBER ONE", "TEMP MEMBER TWO"}.issubset(set(merged_group["members"]))
    r_remove = client.post("/api/registry/remove", json={"group_name": "TEMP AUTO REMOVE"})
    assert r_remove.status_code == 200
    r_remove_master = client.post("/api/registry/remove", json={"group_name": "GEBRUDER WEISS"})
    assert r_remove_master.status_code == 400


def write_report(
    perf_sec: float,
    total_uniq: int,
    exact_pct: float,
    norm_pct: float,
    mismatches: list[dict],
    fuzzy_res: dict,
) -> None:
    counts = fuzzy_res["counts"]
    lines = [
        "# Parent Name Extractor — Test Report",
        "",
        "## 1. Unit, Determinism, Web API & Performance Tests",
        "- **Normalization, Master Reference Corpus & Status Rules**: **PASS**",
        "- **Determinism**: **PASS**",
        f"- **51,250-Row Benchmark**: **PASS** in **{perf_sec:.3f}s**",
        "- **Flask Web App End-to-End Tests** (default Needs Review filter, Accept all Standalone, inline edit, Excel download): **PASS**",
        "",
        "## 2. Test 1 — `Unique_agent_names.xlsx` (Discovery Mode, No Master List)",
        f"- **Total rows:** {total_uniq}",
        f"- **Exact string match rate (vs Column B raw strings):** {exact_pct:.2f}%",
        f"- **Normalized match rate (ignoring punctuation/case differences):** {norm_pct:.2f}% ({total_uniq - len(mismatches)}/{total_uniq})",
        "",
        "### Remaining Mismatches (" + str(len(mismatches)) + " rows)",
        "",
        "| Row | Agent Name | Extracted Parent Name | Expected Group Name (Col B) | Status | Match Reason |",
        "|---:|---|---|---|---|---|",
    ]
    for m in mismatches:
        lines.append(
            f"| {m['row']} | `{m['agent']}` | `{m['got']}` | `{m['expected']}` | {m['status']} | {m['reason']} |"
        )

    lines.extend([
        "",
        "## 3. Test 2 — `Agent_Group_Fuzzy_Match_Review.xlsx` (`All_Matches` with Master Reference Corpus)",
        f"- **Total unmapped agent variants:** {fuzzy_res['total']}",
        f"- **Matched to master:** {counts[STATUS_MATCHED_MASTER]}",
        f"- **Matched to auto-created group:** {counts[STATUS_MATCHED_AUTO_CREATED]}",
        f"- **Standalone:** {counts[STATUS_STANDALONE]}",
        f"- **Needs Review:** {counts[STATUS_NEEDS_REVIEW]}",
        "",
        "### Key Validation Checks",
        "",
    ])
    for label, ok in fuzzy_res["assertions"].items():
        lines.append(f"- [{'PASS' if ok else 'FAIL'}] {label}")

    (ROOT / "TEST_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    cfg = ExtractorConfig.from_dir()
    perf_sec = run_unit_and_perf_tests(cfg)
    print(f"[PASS] Unit tests, determinism & 51,250-row benchmark ({perf_sec:.3f}s)")

    run_web_app_tests()
    print("[PASS] Flask web API end-to-end tests")

    total_uniq, exact_pct, norm_pct, mismatches = run_unique_agents_test(cfg)
    print(f"\n=== TEST 1: Unique_agent_names.xlsx ({total_uniq} rows) ===")
    print(f"Exact match rate:      {exact_pct:.2f}%")
    print(f"Normalized match rate: {norm_pct:.2f}% ({total_uniq - len(mismatches)}/{total_uniq})")
    print(f"Remaining mismatches:  {len(mismatches)}")

    fuzzy_res = run_fuzzy_review_test(cfg)
    c = fuzzy_res["counts"]
    print(f"\n=== TEST 2: Agent_Group_Fuzzy_Match_Review.xlsx ({fuzzy_res['total']} rows) ===")
    print(f"Matched to master: {c[STATUS_MATCHED_MASTER]} | Matched to auto-created group: {c[STATUS_MATCHED_AUTO_CREATED]} | Standalone: {c[STATUS_STANDALONE]} | Needs Review: {c[STATUS_NEEDS_REVIEW]}")
    print(f"All {len(fuzzy_res['assertions'])} assertion checks PASSED.")

    write_report(perf_sec, total_uniq, exact_pct, norm_pct, mismatches, fuzzy_res)
    print(f"\nWrote test report to {ROOT / 'TEST_REPORT.md'}")


if __name__ == "__main__":
    main()
