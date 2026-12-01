(() => {
  "use strict";

  const CFG = window.SNAPSORT;
  const MB = 1024 * 1024;
  const DUP_FOLDER = "_Duplicates";
  const TAB_COLORS = {
    "Documents": "var(--c-documents)",
    "Images": "var(--c-images)",
    "Videos": "var(--c-videos)",
    "Audio": "var(--c-audio)",
    "Archives": "var(--c-archives)",
    "Code": "var(--c-code)",
    "Apps & Installers": "var(--c-apps)",
    "Other": "var(--c-other)",
    [DUP_FOLDER]: "var(--c-dups)",
  };
  const THUMB_TYPES = ["image/jpeg", "image/png", "image/gif", "image/webp", "image/svg+xml", "image/bmp"];

  const $ = (id) => document.getElementById(id);
  const el = {
    intake: $("intake"), review: $("review"), success: $("success"),
    dropzone: $("dropzone"), input: $("fileInput"), errorBox: $("errorBox"),
    tree: $("tree"), summaryText: $("summaryText"), rejectedBox: $("rejectedBox"),
    optRename: $("optRename"), optSub: $("optSub"), optDup: $("optDup"),
    actionInfo: $("actionInfo"), downloadBtn: $("downloadBtn"),
    successText: $("successText"),
    loader: $("loader"), loaderText: $("loaderText"), loaderBar: $("loaderBar"), loaderBarWrap: $("loaderBarWrap"),
  };

  const state = { files: [], session: null, items: [], objectUrls: [] };

  // ---------- helpers ----------
  const fmtSize = (n) => (n < 1024 ? `${n} B` : n < MB ? `${(n / 1024).toFixed(0)} KB` : `${(n / MB).toFixed(1)} MB`);
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const extOf = (name) => { const i = name.lastIndexOf("."); return i > 0 ? name.slice(i + 1).toUpperCase().slice(0, 4) : "FILE"; };

  function show(section) {
    for (const s of [el.intake, el.review, el.success]) s.hidden = s !== section;
    window.scrollTo({ top: 0 });
  }
  function showError(msg) { el.errorBox.textContent = msg; el.errorBox.hidden = false; }
  function clearError() { el.errorBox.hidden = true; el.errorBox.textContent = ""; }
  function setLoader(text, progress) {
    el.loader.hidden = text === null;
    if (text !== null) el.loaderText.textContent = text;
    el.loaderBarWrap.hidden = progress == null;
    if (progress != null) el.loaderBar.style.width = `${Math.round(progress * 100)}%`;
  }
  function revokeUrls() { state.objectUrls.forEach(URL.revokeObjectURL); state.objectUrls = []; }

  // ---------- intake ----------
  el.dropzone.addEventListener("click", () => el.input.click());
  el.dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); el.input.click(); }
  });
  el.input.addEventListener("change", () => { handleFiles([...el.input.files]); el.input.value = ""; });
  ["dragenter", "dragover"].forEach((t) => el.dropzone.addEventListener(t, (e) => {
    e.preventDefault(); el.dropzone.classList.add("drag");
  }));
  ["dragleave", "drop"].forEach((t) => el.dropzone.addEventListener(t, (e) => {
    e.preventDefault(); el.dropzone.classList.remove("drag");
  }));
  el.dropzone.addEventListener("drop", (e) => handleFiles([...e.dataTransfer.files]));
  // Stop the browser from opening a file dropped outside the zone.
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());

  function handleFiles(files) {
    clearError();
    files = files.filter((f) => f.name);
    if (!files.length) return showError("No files found. If you dropped a folder, open it and select the files inside.");
    if (files.length > CFG.limits.files) return showError(`Too many files (${files.length}). The limit is ${CFG.limits.files} per batch.`);
    const tooBig = files.filter((f) => f.size > CFG.limits.file_mb * MB);
    const total = files.reduce((s, f) => s + f.size, 0);
    if (total > CFG.limits.total_mb * MB) return showError(`These files add up to ${fmtSize(total)}. The batch limit is ${CFG.limits.total_mb} MB.`);
    const usable = files.filter((f) => f.size <= CFG.limits.file_mb * MB);
    if (!usable.length) return showError(`Every file is larger than ${CFG.limits.file_mb} MB.`);
    state.preSkipped = tooBig.map((f) => ({ name: f.name, reason: `Larger than ${CFG.limits.file_mb} MB.` }));
    upload(usable);
  }

  function upload(files) {
    const fd = new FormData();
    files.forEach((f) => { fd.append("files", f, f.name); fd.append("modified", String(f.lastModified || 0)); });
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/analyze");
    xhr.responseType = "json";
    setLoader(`Uploading ${plural(files.length, "file")}…`, 0);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) {
        setLoader(`Uploading ${plural(files.length, "file")}… ${Math.round((e.loaded / e.total) * 100)}%`, e.loaded / e.total);
      }
    };
    xhr.upload.onload = () => setLoader("Sorting and checking for duplicates…", null);
    xhr.onerror = () => { setLoader(null); showError("Could not reach the server. Check your connection and try again."); };
    xhr.ontimeout = xhr.onerror;
    xhr.onload = () => {
      setLoader(null);
      const body = xhr.response;
      if (xhr.status !== 200 || !body || body.error) {
        const msg = (body && body.error) || `Upload failed (error ${xhr.status}). Please try again.`;
        return showError(msg);
      }
      state.files = files;
      state.session = body.session;
      state.visualSimilarity = body.visual_similarity;
      state.items = body.items.map((it) => ({
        ...it,
        include: true,
        edited: false,
        file: files[it.index],
        finalName: it.suggested_name,
      }));
      applyRename();
      renderReview(body.rejected.concat(state.preSkipped || []));
    };
    xhr.send(fd);
  }

  // ---------- review ----------
  function folderOf(it) {
    if (it.dup_of && el.optDup.value === "folder") return DUP_FOLDER;
    const sub = el.optSub.checked && it.label && (CFG.labels[it.category] || []).includes(it.label) ? it.label : null;
    return sub ? `${it.category}/${sub}` : it.category;
  }
  function isExcluded(it) { return !it.include || (it.dup_of && el.optDup.value === "skip"); }

  function applyRename() {
    for (const it of state.items) {
      if (!it.edited) it.finalName = el.optRename.checked ? it.suggested_name : it.name;
    }
  }

  function renderReview(rejected) {
    show(el.review);
    revokeUrls();
    const dups = state.items.filter((i) => i.dup_of).length;
    const similar = state.items.filter((i) => i.similar.length).length;
    const parts = [plural(state.items.length, "file")];
    if (dups) parts.push(`${plural(dups, "exact duplicate")}`);
    if (similar) parts.push(`${plural(similar, "similar file")}`);
    el.summaryText.textContent = parts.join(" · ") + ". Rename files or change a category below if needed.";

    el.rejectedBox.className = "banner banner-warn";
    el.rejectedBox.removeAttribute("role");
    if (rejected.length) {
      el.rejectedBox.innerHTML = "";
      const head = document.createElement("strong");
      head.textContent = `${plural(rejected.length, "file")} skipped:`;
      const ul = document.createElement("ul");
      rejected.slice(0, 8).forEach((r) => { const li = document.createElement("li"); li.textContent = `${r.name} – ${r.reason}`; ul.append(li); });
      if (rejected.length > 8) { const li = document.createElement("li"); li.textContent = `…and ${rejected.length - 8} more`; ul.append(li); }
      el.rejectedBox.append(head, ul);
      el.rejectedBox.hidden = false;
    } else {
      el.rejectedBox.hidden = true;
    }
    renderTree();
  }

  function renderTree() {
    const groups = new Map();
    for (const it of state.items) {
      const f = folderOf(it);
      if (!groups.has(f)) groups.set(f, []);
      groups.get(f).push(it);
    }
    const order = [...CFG.categories, DUP_FOLDER];
    const keys = [...groups.keys()].sort((a, b) => {
      const ia = order.indexOf(a.split("/")[0]), ib = order.indexOf(b.split("/")[0]);
      return ia - ib || a.localeCompare(b);
    });

    el.tree.innerHTML = "";
    keys.forEach((key, i) => {
      const list = groups.get(key);
      const card = document.createElement("section");
      card.className = "folder";
      card.style.setProperty("--i", i);
      card.style.setProperty("--tab", TAB_COLORS[key.split("/")[0]] || "var(--c-other)");

      const tab = document.createElement("div");
      tab.className = "folder-tab";
      const nm = document.createElement("span"); nm.textContent = key;
      const ct = document.createElement("span"); ct.className = "count"; ct.textContent = list.length;
      tab.append(nm, ct);

      const body = document.createElement("div");
      body.className = "folder-body";
      list.forEach((it) => body.append(renderFile(it)));
      card.append(tab, body);
      el.tree.append(card);
    });
    updateAction();
  }

  function renderFile(it) {
    const row = document.createElement("div");
    row.className = "file" + (isExcluded(it) ? " excluded" : "");

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = !isExcluded(it);
    cb.disabled = !!(it.dup_of && el.optDup.value === "skip");
    cb.setAttribute("aria-label", `Include ${it.name}`);
    cb.addEventListener("change", () => { it.include = cb.checked; row.classList.toggle("excluded", !cb.checked); updateAction(); });

    const thumb = document.createElement("div");
    thumb.className = "thumb";
    if (it.file && THUMB_TYPES.includes(it.file.type) && it.size < 15 * MB) {
      const img = document.createElement("img");
      const url = URL.createObjectURL(it.file);
      state.objectUrls.push(url);
      img.src = url; img.alt = ""; img.loading = "lazy";
      thumb.append(img);
    } else {
      thumb.textContent = extOf(it.name);
    }

    const main = document.createElement("div");
    main.className = "file-main";
    const input = document.createElement("input");
    input.className = "name-input";
    input.value = it.finalName;
    input.maxLength = 150;
    input.setAttribute("aria-label", `File name for ${it.name}`);
    input.addEventListener("input", () => { it.finalName = input.value; it.edited = true; });
    input.addEventListener("blur", () => { if (!input.value.trim()) { input.value = it.finalName = it.name; } });

    const meta = document.createElement("div");
    meta.className = "meta";
    const add = (text, cls, title) => {
      const s = document.createElement("span");
      s.textContent = text; if (cls) s.className = cls; if (title) s.title = title;
      meta.append(s); return s;
    };
    add(fmtSize(it.size));
    if (it.finalName !== it.name) add(it.name, "was", "Original name");
    if (it.dup_of) add(`Duplicate of ${it.dup_name}`, "badge badge-dup", "Identical contents");
    if (it.similar.length) {
      const first = it.similar[0];
      add(`${first.reason}: ${first.name}` + (it.similar.length > 1 ? ` +${it.similar.length - 1}` : ""),
        "badge badge-sim", it.similar.map((s) => `${s.reason}: ${s.name}`).join("\n"));
    }
    if (it.ext_fixed && el.optRename.checked) add("Extension fixed", "badge badge-fix", it.reason);
    main.append(input, meta);

    const sel = document.createElement("select");
    sel.className = "cat-select";
    sel.setAttribute("aria-label", `Category for ${it.name}`);
    sel.title = it.reason;
    CFG.categories.forEach((c) => { const o = new Option(c, c, false, c === it.category); sel.add(o); });
    sel.addEventListener("change", () => {
      it.category = sel.value;
      if (!(CFG.labels[it.category] || []).includes(it.label)) it.label = null;
      renderTree();
    });

    row.append(cb, thumb, main, sel);
    return row;
  }

  function updateAction() {
    const active = state.items.filter((i) => !isExcluded(i));
    const folders = new Set(active.map(folderOf));
    el.actionInfo.innerHTML = "";
    const strong = document.createElement("strong");
    strong.textContent = plural(active.length, "file");
    el.actionInfo.append(strong, ` in ${plural(folders.size, "folder")}`);
    el.downloadBtn.disabled = active.length === 0;
  }

  [el.optRename, el.optSub, el.optDup].forEach((o) => o.addEventListener("change", () => {
    applyRename();
    renderTree();
  }));

  // ---------- download ----------
  async function download() {
    clearError();
    const files = state.items.map((it) => ({
      id: it.id, include: it.include, name: (it.finalName || it.name).trim() || it.name,
      category: it.category, label: it.label,
    }));
    setLoader("Building your ZIP…", null);
    try {
      const res = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session: state.session, files, dup_mode: el.optDup.value, subfolders: el.optSub.checked }),
      });
      if (!res.ok) {
        let msg = `Could not build the ZIP (error ${res.status}).`;
        try { msg = (await res.json()).error || msg; } catch (_) { /* keep default */ }
        throw new Error(msg);
      }
      const blob = await res.blob();
      state.lastBlob = blob;
      saveBlob(blob);
      const active = state.items.filter((i) => !isExcluded(i));
      const dupMoved = active.filter((i) => i.dup_of && el.optDup.value === "folder").length;
      let text = `${plural(active.length, "file")} organized into ${plural(new Set(active.map(folderOf)).size, "folder")} (${fmtSize(blob.size)}).`;
      if (dupMoved) text += ` ${plural(dupMoved, "duplicate")} moved to ${DUP_FOLDER}.`;
      el.successText.textContent = text;
      show(el.success);
    } catch (err) {
      showReviewError(err.message || "Download failed. Please try again.");
    } finally {
      setLoader(null);
    }
  }

  function showReviewError(msg) {
    el.rejectedBox.className = "banner banner-error";
    el.rejectedBox.textContent = msg;
    el.rejectedBox.hidden = false;
    el.rejectedBox.setAttribute("role", "alert");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function saveBlob(blob) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = "SnapSort-organized.zip";
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }

  el.downloadBtn.addEventListener("click", download);
  $("againBtn").addEventListener("click", () => state.lastBlob && saveBlob(state.lastBlob));
  $("backBtn").addEventListener("click", () => { el.rejectedBox.className = "banner banner-warn"; renderReview([]); });

  function reset() {
    if (state.session) fetch(`/api/session/${state.session}`, { method: "DELETE" }).catch(() => {});
    revokeUrls();
    Object.assign(state, { files: [], session: null, items: [], lastBlob: null, preSkipped: [] });
    clearError();
    el.rejectedBox.className = "banner banner-warn";
    show(el.intake);
  }
  $("resetBtn").addEventListener("click", reset);
  $("newBtn").addEventListener("click", reset);
})();
