"""SnapSort - Smart File Organizer (MVP).

Flow: browser uploads files -> /api/analyze validates, stores them in a temporary
session folder and returns a classification report -> the user reviews it ->
/api/download builds an organized ZIP from the stored files.

Everything runs locally: no paid APIs, no external services.
"""

import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import unicodedata
import uuid
import zipfile
from datetime import date, datetime

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

try:  # Optional: enables "visually similar image" detection.
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = 50_000_000
    HAVE_PIL = True
except Exception:  # pragma: no cover
    HAVE_PIL = False

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
MB = 1024 * 1024
MAX_FILES = int(os.environ.get("SNAPSORT_MAX_FILES", 100))
MAX_FILE_MB = int(os.environ.get("SNAPSORT_MAX_FILE_MB", 50))
MAX_TOTAL_MB = int(os.environ.get("SNAPSORT_MAX_TOTAL_MB", 150))
SESSION_TTL_SECONDS = int(os.environ.get("SNAPSORT_SESSION_TTL", 3600))
SESSION_ROOT = os.path.join(tempfile.gettempdir(), "snapsort_sessions")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = (MAX_TOTAL_MB + 2) * MB
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("snapsort")
os.makedirs(SESSION_ROOT, exist_ok=True)

SESSION_RE = re.compile(r"^[a-f0-9]{32}$")
JUNK_FILES = {".ds_store", "thumbs.db", "desktop.ini"}
DUP_MODES = {"folder", "skip", "keep"}
DUP_FOLDER = "_Duplicates"

# --------------------------------------------------------------------------
# Categories
# --------------------------------------------------------------------------
EXT_CATEGORIES = {
    "Documents": (
        "pdf doc docx odt rtf txt md tex pages ppt pptx odp key xls xlsx ods "
        "csv tsv epub mobi pub"
    ),
    "Images": "jpg jpeg png gif webp bmp tif tiff svg heic heif ico raw cr2 nef psd ai",
    "Videos": "mp4 mov avi mkv wmv flv webm m4v mpg mpeg 3gp",
    "Audio": "mp3 wav flac aac ogg m4a wma opus aiff amr",
    "Archives": "zip rar 7z tar gz tgz bz2 xz iso",
    "Code": (
        "py js ts jsx tsx html css json xml yml yaml java c cpp h cs go rs php "
        "rb sh bat sql ipynb"
    ),
    "Apps & Installers": "exe msi dmg pkg apk deb rpm appimage jar",
}
CATEGORIES = list(EXT_CATEGORIES) + ["Other"]
EXT_TO_CATEGORY = {
    ext: cat for cat, exts in EXT_CATEGORIES.items() for ext in exts.split()
}

# Content sniffing (magic bytes): signature -> (kind, category, canonical ext)
MAGIC = [
    (b"%PDF", "pdf", "Documents", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "png", "Images", "png"),
    (b"\xff\xd8\xff", "jpeg", "Images", "jpg"),
    (b"GIF87a", "gif", "Images", "gif"),
    (b"GIF89a", "gif", "Images", "gif"),
    (b"BM", "bmp", "Images", "bmp"),
    (b"Rar!\x1a\x07", "rar", "Archives", "rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z", "Archives", "7z"),
    (b"\x1f\x8b", "gzip", "Archives", "gz"),
    (b"MZ", "exe", "Apps & Installers", "exe"),
    (b"ID3", "mp3", "Audio", "mp3"),
    (b"OggS", "ogg", "Audio", "ogg"),
    (b"fLaC", "flac", "Audio", "flac"),
    (b"\x1a\x45\xdf\xa3", "mkv", "Videos", "mkv"),
]
# ZIP containers are ambiguous (docx, xlsx, jar, apk ...), so they never trigger
# a mismatch on their own.
ZIP_BASED_EXTS = set("zip docx xlsx pptx odt ods odp epub jar apk pages key".split())

# Smart labels: topic sub-folders found from filename/content keywords.
LABEL_KEYWORDS = {
    "Documents": {
        "Finance": [
            "invoice", "receipt", "bill", "payment", "statement", "payslip",
            "salary", "tax", "gst", "bank", "quotation", "expense",
        ],
        "Resumes & Letters": [
            "resume", "cv", "curriculum vitae", "cover letter", "letter",
            "recommendation",
        ],
        "Study & Notes": [
            "assignment", "notes", "lecture", "syllabus", "exam", "chapter",
            "unit", "lab", "thesis", "research", "paper", "semester",
            "homework", "question paper", "abstract", "references",
        ],
        "Travel & Tickets": [
            "ticket", "boarding", "pnr", "itinerary", "booking", "hotel",
            "flight", "visa", "reservation",
        ],
        "Certificates & IDs": [
            "certificate", "marksheet", "transcript", "admit card", "aadhaar",
            "passport", "license", "id card",
        ],
        "Contracts & Forms": [
            "agreement", "contract", "application", "form", "nda", "terms",
            "proposal",
        ],
    },
    "Images": {
        "Screenshots": ["screenshot", "screen shot", "screen-shot", "snip", "capture"],
        "Camera Photos": ["img", "dsc", "pxl", "photo", "whatsapp image", "camera", "selfie"],
    },
    "Videos": {
        "Screen Recordings": ["screen recording", "screenrecord", "screen record", "obs"],
        "Lectures & Tutorials": ["lecture", "tutorial", "course", "lesson", "class", "webinar"],
    },
    "Audio": {
        "Voice Notes": ["voice", "recording", "memo", "ptt", "whatsapp audio"],
    },
}
TEXT_EXTS = set("txt md csv tsv html json xml log tex yml yaml".split())

# --------------------------------------------------------------------------
# Helpers: filenames
# --------------------------------------------------------------------------
RESERVED_WIN = {
    "con", "prn", "aux", "nul",
    *{f"com{i}" for i in range(1, 10)},
    *{f"lpt{i}" for i in range(1, 10)},
}


def sanitize_name(name, fallback="file"):
    """Make a name safe for ZIP entries on every OS (keeps unicode letters)."""
    name = unicodedata.normalize("NFC", str(name or ""))
    name = name.replace("\\", "/").split("/")[-1]  # never keep a path
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "", name).strip(" .")
    if not name:
        name = fallback
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.lower() in RESERVED_WIN:
        stem = "_" + stem
    ext = ext[:12]
    stem = stem[: 120 - len(ext)] or fallback
    return f"{stem}.{ext}" if ext else stem


def split_ext(name):
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        return name, ""
    return stem, ext.lower()


DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
COPY_RES = [
    re.compile(r"\s*\(\d+\)\s*$"),
    re.compile(r"[\s_-]*copy(?:[\s_-]*\d+)?\s*$", re.I),
    re.compile(r"^\s*copy of[\s_-]*", re.I),
]


def strip_copy_markers(stem):
    changed = True
    while changed:
        changed = False
        for rx in COPY_RES:
            new = rx.sub("", stem)
            if new != stem:
                stem, changed = new, True
    return stem


def find_date(stem):
    m = DATE_RE.search(stem)
    if not m:
        return None, stem
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None, stem
    return d, stem[: m.start()] + " " + stem[m.end():]


def _keep_char(ch):
    """Letters, digits, underscore, hyphen and combining marks (needed for Hindi, Tamil, etc.)."""
    return ch.isalnum() or ch in "_-" or unicodedata.category(ch).startswith("M")


def kebab(text):
    text = re.sub(r"(\d{1,2})[.:](\d{2})(?:[.:](\d{2}))?", lambda m: "".join(g or "" for g in m.groups()), text)
    text = re.sub(r"\bat\s+(?=\d)", "", text, flags=re.I)
    text = re.sub(r"[\s_\-.]+", "-", text.strip())
    text = "".join(ch for ch in text if _keep_char(ch))
    return re.sub(r"-{2,}", "-", text).strip("-").lower()


def suggest_name(original, category, sniff_ext, modified_ms):
    stem, ext = split_ext(original)
    ext_fixed = False
    if sniff_ext and ext != sniff_ext and not (ext == "jpeg" and sniff_ext == "jpg"):
        ext, ext_fixed = sniff_ext, True
    stem = strip_copy_markers(stem)
    found, stem = find_date(stem)
    clean = kebab(stem) or "file"
    if category in ("Images", "Videos"):
        when = found
        if not when and modified_ms and modified_ms > 0:
            try:
                when = datetime.fromtimestamp(modified_ms / 1000).date()
            except (OverflowError, OSError, ValueError):
                when = None
        if when and when.year >= 1990:
            clean = f"{when.isoformat()}_{clean}"
    elif found:
        clean = f"{found.isoformat()}_{clean}"
    new = f"{clean}.{ext}" if ext else clean
    return sanitize_name(new), ext_fixed


# --------------------------------------------------------------------------
# Helpers: classification
# --------------------------------------------------------------------------
def sniff(path):
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return None
    for sig, kind, cat, ext in MAGIC:
        if head.startswith(sig):
            return kind, cat, ext
    if head[4:8] == b"ftyp":
        return "mp4", "Videos", "mp4"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp", "Images", "webp"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav", "Audio", "wav"
    if head.startswith(b"PK\x03\x04"):
        return "zip", None, None
    return None


def peek_text(path, ext):
    """Return up to ~4000 characters of readable text (txt-like files and docx)."""
    try:
        if ext in TEXT_EXTS:
            with open(path, "rb") as fh:
                return fh.read(4000).decode("utf-8", errors="ignore").lower()
        if ext == "docx":
            with zipfile.ZipFile(path) as zf:
                xml = zf.read("word/document.xml")[:60000].decode("utf-8", errors="ignore")
            return re.sub(r"<[^>]+>", " ", xml)[:4000].lower()
    except Exception:
        pass
    return ""


def score_label(category, name_text, content_text):
    """Keyword scoring: filename hits count 3x, content hits 1x. Returns (label, score, hits)."""
    best = (None, 0, [])
    for label, words in LABEL_KEYWORDS.get(category, {}).items():
        score, hits = 0, []
        for w in words:
            rx = re.compile(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])")
            if rx.search(name_text):
                score += 3
                hits.append(w)
            elif content_text and rx.search(content_text):
                score += 1
                hits.append(w)
        if score > best[1]:
            best = (label, score, hits)
    return best if best[1] >= 2 else (None, 0, [])


def classify(path, name):
    stem, ext = split_ext(name)
    ext_cat = EXT_TO_CATEGORY.get(ext)
    sn = sniff(path)
    category, reasons, confidence, sniff_ext = ext_cat, [], 0.9, None

    if sn and sn[1] and ext not in ZIP_BASED_EXTS:
        if ext_cat is None:
            category, confidence, sniff_ext = sn[1], 0.8, sn[2]
            reasons.append(f"Unknown extension; contents look like {sn[0].upper()}")
        elif sn[1] != ext_cat or (sn[2] != ext and not (sn[2] == "jpg" and ext == "jpeg")):
            if sn[1] != ext_cat:
                category, confidence = sn[1], 0.75
            sniff_ext = sn[2]
            reasons.append(f"Contents are {sn[0].upper()} but extension is .{ext or '(none)'}")
    if category is None:
        category, confidence = "Other", 0.4
        reasons.append("Unrecognized file type")
    elif not reasons:
        reasons.append(f"Extension .{ext}")

    label, lscore, hits = score_label(category, name.lower(), peek_text(path, ext))
    if label:
        reasons.append(f"Looks like {label} (matched: {', '.join(hits[:3])})")
        confidence = min(0.99, confidence + 0.05)
    return {
        "category": category,
        "label": label,
        "confidence": round(confidence, 2),
        "reason": "; ".join(reasons),
        "sniff_ext": sniff_ext,
    }


# --------------------------------------------------------------------------
# Helpers: duplicates and similarity
# --------------------------------------------------------------------------
def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def dhash(path):
    """64-bit difference hash for 'visually similar' images (needs Pillow)."""
    if not HAVE_PIL:
        return None
    try:
        with Image.open(path) as im:
            im.draft("L", (64, 64))
            im = im.convert("L").resize((9, 8))
            px = list(im.getdata())
        bits = 0
        for row in range(8):
            for col in range(8):
                bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
        return bits
    except Exception:
        return None


def name_key(name):
    stem, _ = split_ext(name)
    stem = strip_copy_markers(stem)
    stem = re.sub(r"[\s_\-]*(?:v|ver|version)[\s_\-]*\d+\s*$", "", stem, flags=re.I)
    stem = re.sub(r"[\s_\-]*(?:final|new|latest|old|edited)\s*$", "", stem, flags=re.I)
    return "".join(ch for ch in stem.lower() if _keep_char(ch) and ch != "-")


def names_similar(a, b):
    ka, kb = name_key(a), name_key(b)
    if len(ka) < 4 or len(kb) < 4:
        return False
    if ka == kb:
        return True
    # img_0001 vs img_0002 are numbered siblings, not versions of each other.
    if re.sub(r"\d+", "#", ka) == re.sub(r"\d+", "#", kb):
        return False
    return difflib.SequenceMatcher(None, ka, kb).ratio() >= 0.88


def find_duplicates_and_similar(items):
    by_hash = {}
    for it in items:
        by_hash.setdefault(it["_sha"], []).append(it)
    for group in by_hash.values():
        # Keep the cleanly named file as the "original" ("report.pdf" over "report (1).pdf").
        group.sort(key=lambda it: (strip_copy_markers(split_ext(it["name"])[0]) != split_ext(it["name"])[0], it["index"]))
        first = group[0]
        first["dup_of"] = None
        first["dup_count"] = len(group) - 1
        for other in group[1:]:
            other["dup_of"] = first["id"]
            other["dup_name"] = first["name"]
            other["dup_count"] = 0

    reps = [g[0] for g in by_hash.values()]  # unique contents only
    for it in items:
        it["similar"] = []
    for i, a in enumerate(reps):
        for b in reps[i + 1:]:
            reason = None
            if a["category"] == b["category"] and names_similar(a["name"], b["name"]):
                reason = "Similar name"
            elif a["_dhash"] is not None and b["_dhash"] is not None:
                if bin(a["_dhash"] ^ b["_dhash"]).count("1") <= 5:
                    reason = "Looks visually similar"
            if reason:
                a["similar"].append({"id": b["id"], "name": b["name"], "reason": reason})
                b["similar"].append({"id": a["id"], "name": a["name"], "reason": reason})


# --------------------------------------------------------------------------
# Helpers: sessions
# --------------------------------------------------------------------------
def session_dir(sid):
    if not isinstance(sid, str) or not SESSION_RE.match(sid):
        return None
    return os.path.join(SESSION_ROOT, sid)


def cleanup_old_sessions():
    now = time.time()
    try:
        for entry in os.scandir(SESSION_ROOT):
            if entry.is_dir() and now - entry.stat().st_mtime > SESSION_TTL_SECONDS:
                shutil.rmtree(entry.path, ignore_errors=True)
    except OSError:
        pass
    # Safety net: remove any ZIP left behind by an interrupted download.
    try:
        for entry in os.scandir(tempfile.gettempdir()):
            if (
                entry.is_file()
                and entry.name.startswith("snapsort_")
                and entry.name.endswith(".zip")
                and now - entry.stat().st_mtime > 600
            ):
                os.remove(entry.path)
    except OSError:
        pass


def load_meta(sid):
    d = session_dir(sid)
    if not d or not os.path.isdir(d):
        return None
    try:
        with open(os.path.join(d, "meta.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def error(message, status=400):
    return jsonify({"error": message}), status


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template(
        "index.html",
        limits={"files": MAX_FILES, "file_mb": MAX_FILE_MB, "total_mb": MAX_TOTAL_MB},
        categories=CATEGORIES,
        labels={c: list(v) for c, v in LABEL_KEYWORDS.items()},
        ttl_minutes=SESSION_TTL_SECONDS // 60,
    )


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


@app.post("/api/analyze")
def analyze():
    cleanup_old_sessions()
    uploads = request.files.getlist("files")
    modified = request.form.getlist("modified")
    if not uploads or all(not u.filename for u in uploads):
        return error("No files received. Choose at least one file to organize.")
    if len(uploads) > MAX_FILES:
        return error(f"Too many files: {len(uploads)}. The limit is {MAX_FILES} per batch.")

    sid = uuid.uuid4().hex
    folder = session_dir(sid)
    os.makedirs(folder)
    items, rejected, total = [], [], 0

    try:
        for idx, up in enumerate(uploads):
            raw_name = up.filename or ""
            name = sanitize_name(raw_name, fallback="")
            if not name:
                rejected.append({"name": raw_name or "(unnamed)", "reason": "File has no usable name."})
                continue
            if name.lower() in JUNK_FILES:
                rejected.append({"name": name, "reason": "System file, ignored."})
                continue
            fid = f"f{idx:03d}"
            path = os.path.join(folder, fid + ".bin")
            up.save(path)
            size = os.path.getsize(path)
            if size == 0:
                os.remove(path)
                rejected.append({"name": name, "reason": "File is empty."})
                continue
            if size > MAX_FILE_MB * MB:
                os.remove(path)
                rejected.append({"name": name, "reason": f"Larger than {MAX_FILE_MB} MB."})
                continue
            total += size
            try:
                mod = int(modified[idx]) if idx < len(modified) else 0
            except ValueError:
                mod = 0
            info = classify(path, name)
            suggested, ext_fixed = suggest_name(name, info["category"], info["sniff_ext"], mod)
            items.append(
                {
                    "id": fid,
                    "index": idx,
                    "name": name,
                    "size": size,
                    "modified": mod,
                    "category": info["category"],
                    "label": info["label"],
                    "confidence": info["confidence"],
                    "reason": info["reason"],
                    "suggested_name": suggested,
                    "ext_fixed": ext_fixed,
                    "_sha": sha256_of(path),
                    "_dhash": dhash(path) if info["category"] == "Images" else None,
                }
            )

        if not items:
            shutil.rmtree(folder, ignore_errors=True)
            return error("None of the files could be used. " + (rejected[0]["reason"] if rejected else ""))

        find_duplicates_and_similar(items)
        public = [{k: v for k, v in it.items() if not k.startswith("_")} for it in items]
        with open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as fh:
            json.dump({"created": time.time(), "items": public}, fh)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise

    return jsonify(
        {
            "session": sid,
            "items": public,
            "rejected": rejected,
            "total_size": total,
            "visual_similarity": HAVE_PIL,
        }
    )


def unique_path(used, folder, filename):
    stem, ext = split_ext(filename)
    candidate, n = filename, 1
    while (folder + "/" + candidate).lower() in used:
        n += 1
        candidate = f"{stem}-{n}" + (f".{ext}" if ext else "")
    used.add((folder + "/" + candidate).lower())
    return candidate


@app.post("/api/download")
def download():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error("Invalid request.")
    meta = load_meta(data.get("session"))
    if meta is None:
        return error("This session expired. Upload your files again.", 410)
    dup_mode = data.get("dup_mode", "folder")
    if dup_mode not in DUP_MODES:
        return error("Invalid duplicate option.")
    use_labels = bool(data.get("subfolders", True))
    requested = data.get("files")
    if not isinstance(requested, list) or not requested:
        return error("No files selected.")
    if len(requested) > MAX_FILES:
        return error("Too many files in request.")

    known = {it["id"]: it for it in meta["items"]}
    sid = data["session"]
    base = session_dir(sid)
    plan, used = [], set()
    for req in requested:
        if not isinstance(req, dict) or req.get("id") not in known or not req.get("include", True):
            continue
        it = known[req["id"]]
        is_dup = bool(it.get("dup_of"))
        if is_dup and dup_mode == "skip":
            continue
        category = req.get("category")
        if category not in CATEGORIES:
            category = it["category"]
        if is_dup and dup_mode == "folder":
            folder = DUP_FOLDER
        else:
            folder = category
            label = req.get("label")
            if use_labels and label in LABEL_KEYWORDS.get(category, {}):
                folder = f"{category}/{label}"
        name = sanitize_name(req.get("name"), fallback=it["name"])
        plan.append((it, folder, unique_path(used, folder, name), base))

    if not plan:
        return error("Nothing to download. Select at least one file.")

    tmp = tempfile.NamedTemporaryFile(prefix="snapsort_", suffix=".zip", delete=False)
    tmp.close()
    try:
        with zipfile.ZipFile(tmp.name, "w") as zf:
            for it, folder, name, base in plan:
                src = os.path.join(base, it["id"] + ".bin")
                if not os.path.exists(src):
                    continue
                ts = time.localtime(it["modified"] / 1000) if it.get("modified", 0) > 0 else time.localtime()
                stamp = ts[:6] if ts.tm_year >= 1980 else (1980, 1, 1, 0, 0, 0)
                info = zipfile.ZipInfo(f"{folder}/{name}", date_time=stamp)
                already_compressed = split_ext(name)[1] in (
                    "jpg jpeg png gif webp mp4 mov mkv mp3 m4a zip rar 7z gz docx xlsx pptx pdf".split()
                )
                info.compress_type = zipfile.ZIP_STORED if already_compressed else zipfile.ZIP_DEFLATED
                with open(src, "rb") as fin, zf.open(info, "w") as fout:
                    shutil.copyfileobj(fin, fout, 1024 * 1024)
    except Exception:
        os.remove(tmp.name)
        raise

    zip_path, zip_size = tmp.name, os.path.getsize(tmp.name)

    def stream_and_delete():
        # A generator's finally block runs even if the client disconnects,
        # so the temporary ZIP never lingers on disk.
        try:
            with open(zip_path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    yield chunk
        finally:
            try:
                os.remove(zip_path)
            except OSError:
                pass

    return Response(
        stream_and_delete(),
        mimetype="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="SnapSort-organized.zip"',
            "Content-Length": str(zip_size),
            "Cache-Control": "no-store",
        },
    )


@app.delete("/api/session/<sid>")
def delete_session(sid):
    d = session_dir(sid)
    if d and os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)
    return jsonify({"status": "deleted"})


# --------------------------------------------------------------------------
# Error handling (JSON for the API, plain text otherwise)
# --------------------------------------------------------------------------
@app.errorhandler(RequestEntityTooLarge)
def too_large(_):
    return error(f"Upload too large. The total limit is {MAX_TOTAL_MB} MB per batch.", 413)


@app.errorhandler(HTTPException)
def http_error(exc):
    if request.path.startswith("/api/"):
        return error(exc.description or exc.name, exc.code)
    return exc


@app.errorhandler(Exception)
def unexpected(exc):
    log.exception("Unhandled error: %s", exc)
    return error("Something went wrong on the server. Please try again.", 500)


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", 5000)),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )
