# SnapSort – Smart File Organizer

Upload a pile of messy files, preview how they will be sorted, and download one organized ZIP.
Python + Flask + plain HTML/CSS/JS. No paid APIs, no database, no external services.

## What it does

1. **Upload** many files at once (drag and drop or file picker).
2. **Smart categorization** into `Documents`, `Images`, `Videos`, `Audio`, `Archives`, `Code`, `Apps & Installers`, `Other`.
3. **Duplicate and similar file detection**.
4. **Smart renaming** (editable before download).
5. **Preview** the folder tree, change any name or category, untick files you don't want.
6. **Download** the organized ZIP.

### How the "smart" parts work (all local, no LLM)

| Feature | Method |
|---|---|
| Categorization | File extension → category, then **magic-byte sniffing** to catch wrong or missing extensions (a PNG named `.jpg`, a PDF with no extension). Keyword scoring on the filename (and the first ~4 KB of `.txt`/`.csv`/`.md`/`.docx` text) assigns topic subfolders such as `Documents/Finance`, `Documents/Study & Notes`, `Images/Screenshots`. This is rule-based scoring, not a machine-learning model. |
| Exact duplicates | SHA-256 of file contents. The cleanly named file is kept as the original; copies go to `_Duplicates` (or are left out / kept, your choice). |
| Similar files | Similar names after stripping `(1)`, `copy`, `v2`, `final` (numbered series like `IMG_0001`/`IMG_0002` are not flagged), plus visually similar images via a 64-bit difference hash (Pillow). Similar files are only flagged, never removed. |
| Smart rename | Removes copy markers, converts to `kebab-case`, moves dates found in names (e.g. `20240315`) to a `YYYY-MM-DD_` prefix, adds the file's modified date to photos and videos, and fixes wrong extensions. |

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000

## Project structure

| File | Purpose |
|---|---|
| `app.py` | Flask routes, validation, classification, duplicate/similar detection, renaming, ZIP builder |
| `templates/index.html` | The single page (intake, review, success, loading states) |
| `static/style.css` | Responsive styles (works from phone width up) |
| `static/script.js` | Upload with progress, folder preview, inline editing, ZIP download |
| `requirements.txt` | Flask, gunicorn (production server), Pillow (image similarity) |
| `.gitignore` | Keeps virtualenvs, caches and secrets out of Git |

## API

| Route | Description |
|---|---|
| `GET /` | The app |
| `GET /health` | Health check (`{"status":"ok"}`) |
| `POST /api/analyze` | Multipart upload (`files`, `modified`). Returns the session id and a report per file |
| `POST /api/download` | JSON with the session id and the final names/categories. Returns the ZIP |
| `DELETE /api/session/<id>` | Deletes an uploaded session early |

## Limits and safety

Defaults (override with environment variables):

| Variable | Default |
|---|---|
| `SNAPSORT_MAX_FILES` | 100 |
| `SNAPSORT_MAX_FILE_MB` | 50 |
| `SNAPSORT_MAX_TOTAL_MB` | 150 |
| `SNAPSORT_SESSION_TTL` | 3600 (seconds) |

- File names are sanitized (path separators, control characters, Windows reserved names) and ZIP paths are built by the server from a fixed list of folder names, so a crafted name cannot escape its folder.
- Session ids must be 32 hex characters; unknown or expired sessions return a clear error.
- Empty files, oversized files and system files (`.DS_Store`, `Thumbs.db`) are skipped and listed in the UI.
- Uploaded files are stored in the OS temp folder and deleted after the TTL or when the user clicks **Start over**.
- Uploaded files are never executed or opened beyond reading header bytes, text and images.

## Deploy: GitHub

```bash
git init
git add .
git commit -m "SnapSort MVP"
git branch -M main
git remote add origin https://github.com/<your-username>/snapsort.git
git push -u origin main
```

## Deploy: Render (free web service)

1. On https://render.com choose **New → Web Service** and connect the GitHub repo.
2. Settings:
   - **Runtime:** Python 3
   - **Build command:** `pip install -r requirements.txt`
   - **Start command:** `gunicorn app:app --workers 2 --timeout 120`
   - **Health check path:** `/health`
   - **Environment variable:** `PYTHON_VERSION` = `3.12.3`
3. Deploy, then open the `*.onrender.com` URL and test an upload before sharing the link.

Notes for the free tier: the service sleeps after inactivity (first request is slow), and the disk is temporary. That is fine here, because SnapSort only keeps files for the short time between upload and download. Memory is limited, so keep the default size limits.

## Known limitations (MVP)

- Folder uploads (drag a whole directory) are not supported; select the files inside it.
- Categorization is heuristic. Use the category dropdown to correct any file.
- Visual similarity covers common image formats Pillow can open (not HEIC/RAW).
- No accounts and no history: each batch lives in a temporary session.
