# Parent Name Extractor

An internal, 100% local web application for extracting canonical **Parent Company Names** from freight forwarder and logistics agent spreadsheets. All processing stays on the host machine—no external APIs, cloud services, or external CDNs are used.

---

## Quick Start (One-Command Launch)

### Prerequisites
- Python **3.10+** (tested on Python 3.13)
- Required packages:
  ```bash
  pip install -r requirements.txt
  ```

### Start the App
- **Windows:** Double-click `start.bat` or run:
  ```powershell
  .\start.bat
  ```
- **Linux / macOS:**
  ```bash
  chmod +x start.sh
  ./start.sh
  ```
- **Direct Python command:**
  ```bash
  python app.py
  ```

Once running, open a browser on the host machine to:
`http://127.0.0.1:5000`

---

## Hosting on an Internal Office Machine (IT Setup Guide)

The app binds to `0.0.0.0:5000` by default so other staff on the office LAN can access it via the server's internal IP address (e.g., `http://192.168.1.50:5000`).

### 1. Recommended Production Server
For concurrent office users, run behind a production WSGI server rather than Flask's dev runner:

- **Windows (Waitress):**
  ```powershell
  pip install waitress
  waitress-serve --host=0.0.0.0 --port=5000 --threads=8 app:app
  ```
- **Linux (Gunicorn):**
  ```bash
  pip install gunicorn
  gunicorn -w 4 -b 0.0.0.0:5000 app:app
  ```
  *(Note: If running multiple Gunicorn workers, use `--workers=1 --threads=8` because uploaded file sessions are stored in local process memory for zero-disk-persistence confidentiality. With `--threads=8` on a single worker process, all staff share the fast multi-threaded server without cross-worker session misses.)*

### 2. Firewall Rule
Allow inbound TCP port `5000` (or place behind an internal Nginx/IIS reverse proxy on port `80`/`443` with HTTPS) on the internal subnet only. Do **not** expose the port to the public internet.

### 3. Data Privacy & Memory Handling
- Uploaded files and extracted results are kept strictly in server RAM and expire automatically after 4 hours (capped at 20 recent sessions).
- Nothing from uploaded customer spreadsheets is written to disk or sent outside the server.

---

## Editable Configuration (`/config`)

Staff or IT can customize matching rules by editing the plain-text files in `/config` (or directly in the UI's **Settings & Editable Word Lists** panel):

- `config/generic_words.txt` — Generic logistics/prefix words (`AIR`, `GLOBAL`, `INTERNATIONAL`, `LOGISTICS`, `SHANGHAI`, etc.). A family cannot form on a 1-word generic prefix alone.
- `config/geography.txt` — Country, region, city, and port/airport codes (`CHINA`, `USA`, `SHANGHAI`, `ROTTERDAM`, `LAX`, etc.). Stripped when trailing/parenthetical and treated as non-distinctive when leading.
- `config/legal_suffixes.txt` — Company entity suffixes (`LTD`, `LIMITED`, `GMBH`, `LLC`, `SRL`, `SP Z OO`, `SDN BHD`, `CO LTD`, etc.).
- `config/branch_words.txt` — Branch/division qualifiers (`BRANCH`, `DIVISION`, `DEP`, `DEPARTMENT`, `OFFICE`, etc.).

Lines starting with `#` are treated as comments.

---

## Output Columns Added

Every downloaded `.xlsx` file preserves **all original rows and columns untouched** and appends six columns to the right:

1. **Parent Name** — Extracted canonical parent brand (uppercase, no special characters), or the official Master Group Name if matched.
2. **Group Size** — Number of unique agent names in the discovered/matched family (`1` for singletons).
3. **Confidence** — `High` (exact/prefix master match or family of 3+ sharing prefix), `Medium` (family of 2 or fuzzy-merged variant), `Low` (singleton, generic-first-word small group, or ambiguous match).
4. **Status** — Includes `Matched to master`, `Matched to auto-created group`, `Standalone`, and `Needs Review`.
5. **Source** — `Master` for master-list matches and `Auto-created` for groups discovered from the uploaded agent rows; blank when no group has been matched.
6. **Match Reason** — Explanation such as `shared prefix: GEBRUDER WEISS`, `master exact match: ...`, `fuzzy 97% variant merge`, or `no siblings (singleton)`.

---

## Running Tests & Generating the Test Report

```bash
python tests/test_extractor.py
```

Place `Unique_agent_names.xlsx` (or `Unique agent names.xlsx`) and `Agent_Group_Fuzzy_Match_Review.xlsx` in the project folder (or parent folder) to run the full benchmark suite.
