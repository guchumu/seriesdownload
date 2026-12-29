// --- avisos breves (abajo a la derecha) -----------------------------------
function sdToast(text, kind) {
  let box = document.getElementById("sd-toasts");
  if (!box) {
    box = document.createElement("div");
    box.id = "sd-toasts";
    box.setAttribute("aria-live", "polite");
    document.body.appendChild(box);
  }
  const el = document.createElement("div");
  el.className = "sd-toast " + (kind || "ok");
  el.textContent = text;
  box.appendChild(el);
  setTimeout(() => el.classList.add("out"), 4200);
  setTimeout(() => el.remove(), 4700);
}

const sdEsc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// --- cola: panel (8 filas) y página /queue --------------------------------
(function () {
  const dashRows = document.getElementById("jobs-body");
  const pend = document.getElementById("q-pending");
  const runBox = document.getElementById("q-running");
  const errRows = document.getElementById("q-errors");
  const summary = document.getElementById("queue-summary");
  // Solo el panel y la cola muestran la cola: el resto de páginas no sondea.
  if (!dashRows && !pend && !summary) return;
  const full = !!pend;
  const url = full ? "/api/queue" : "/api/queue?limit=8";

  const STATUS = {
    pending: ["queued", "pendiente"], running: ["downloading", "descargando"],
    error: ["error", "error"], cancelled: ["skipped", "cancelado"], done: ["done", "hecho"],
  };
  const badge = (s) => { const [c, t] = STATUS[s] || [s, s]; return `<span class="sd-badge ${c}">${t}</span>`; };
  const code = (j) => `T${String(j.season).padStart(2, "0")}E${String(j.number).padStart(2, "0")}`;
  const MOVES = [["top", "⤒", "Primero"], ["up", "↑", "Subir"], ["down", "↓", "Bajar"], ["bottom", "⤓", "Último"]];

  function bar(p, post) {
    const v = Math.max(0, Math.min(100, Number(p) || 0));
    return `<div class="progress${post ? " is-post" : ""}"><span style="width:${v}%"></span></div>`;
  }

  // Fase del trabajo en curso: «Descargando vídeo (1/2)», «Mezclando audio y vídeo»…
  const phaseOf = (j) => j.phase || (Number(j.progress) > 0 ? "Descargando" : "Preparando");
  // Lo que no es bajar de la red (mezclar, codificar, mover…) se pinta en otro color.
  const isPost = (j) => !/^(Descargando|Conectando|Preparando|Bajando)/.test(phaseOf(j));

  // ETA «mm:ss» / «h:mm:ss» → hora aproximada de fin de la fase («~01:42»).
  function finishAt(eta) {
    const m = /^(?:(\d+):)?(\d{1,2}):(\d{2})$/.exec(String(eta || "").trim());
    if (!m) return "";
    const secs = Number(m[1] || 0) * 3600 + Number(m[2]) * 60 + Number(m[3]);
    if (secs < 1) return "";
    const d = new Date(Date.now() + secs * 1000);
    return "~" + d.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" });
  }

  function progMeta(j) {
    const fin = finishAt(j.eta);
    return [j.speed, j.eta && j.eta !== "Unknown" ? "quedan " + j.eta : "", fin ? "fin " + fin : ""]
      .filter(Boolean).map(sdEsc).join(" · ");
  }
  const cancelBtn = (j) => `<form class="d-inline" method="post" action="/jobs/${j.id}/cancel">` +
    `<button class="btn btn-sm btn-outline-danger py-0" title="Cancelar y borrar lo descargado a medias">✖<span class="d-none d-md-inline"> Cancelar</span></button></form>`;
  const retryBtn = (j) => `<form class="d-inline" method="post" action="/jobs/${j.id}/retry">` +
    `<button class="btn btn-sm btn-primary py-0">Reintentar</button></form>`;
  const deleteBtn = (j) => `<form class="d-inline" method="post" action="/jobs/${j.id}/delete" ` +
    `onsubmit="return confirm('¿Eliminar este trabajo de la cola?')">` +
    `<button class="btn btn-sm btn-outline-secondary py-0" title="Quitar de la cola">Borrar</button></form>`;
  const what = (j) => `<div class="sd-qtitle"><a href="/series/${j.series_id}">${sdEsc(j.series_title)}</a></div>` +
    `<div class="small text-secondary text-truncate">${code(j)} · ${sdEsc(j.episode_title)}</div>`;

  function runCard(j) {
    const p = Number(j.progress) || 0;
    const meta = progMeta(j);
    const post = isPost(j);
    return `<div class="sd-qrun">
      <div class="sd-qrun-main">${what(j)}</div>
      <div class="sd-qrun-prog">
        <div class="sd-qphase${post ? " is-post" : ""}">${sdEsc(phaseOf(j))}…</div>${bar(p, post)}
        <div class="d-flex justify-content-between small text-secondary mt-1">
          <span><b class="text-light">${p.toFixed(1)}%</b> ${meta ? "· " + meta : ""}</span>
          <span>${sdEsc(j.platform_name)}</span></div></div>
      <div class="sd-qrun-act">${cancelBtn(j)}</div></div>`;
  }

  function pendRow(j) {
    const moves = MOVES.map(([w, icon, t]) =>
      `<button type="button" class="btn btn-sm btn-outline-secondary py-0 px-2" data-job-move="${j.id}" data-where="${w}" title="${t}">${icon}</button>`).join("");
    return `<tr draggable="true" data-job="${j.id}">
      <td class="sd-drag" title="Arrastra para reordenar" aria-hidden="true">⋮⋮</td>
      <td class="sd-qpos">${j.rn}</td>
      <td class="sd-qwhat">${what(j)}</td>
      <td><span class="sd-pill">${sdEsc(j.platform_name)}</span></td>
      <td class="text-end text-nowrap"><div class="btn-group me-1" role="group" aria-label="Mover">${moves}</div>${cancelBtn(j)} ${deleteBtn(j)}</td></tr>`;
  }

  function errRow(j) {
    return `<tr><td class="sd-qwhat">${what(j)}</td>
      <td><div class="small text-danger sd-qerr" title="${sdEsc(j.error)}">${sdEsc((j.error || "").slice(0, 220))}</div></td>
      <td class="text-end text-nowrap">${retryBtn(j)} ${deleteBtn(j)}</td></tr>`;
  }

  function dashRow(j) {
    const prog = j.status === "running"
      ? `<small class="sd-qphase${isPost(j) ? " is-post" : ""}">${sdEsc(phaseOf(j))}…</small>${bar(j.progress, isPost(j))}` +
        `<small>${(Number(j.progress) || 0).toFixed(1)}% ${progMeta(j)}</small>`
      : (j.status === "error" ? `<small class="dim">${sdEsc((j.error || "").slice(0, 120))}</small>` : "");
    return `<tr><td>${badge(j.status)}</td>
      <td><a href="/series/${j.series_id}">${sdEsc(j.series_title)}</a><br><small class="dim">${sdEsc(j.platform_name)}</small></td>
      <td>${code(j)}<br><small class="dim">${sdEsc(j.episode_title)}</small></td>
      <td style="min-width:140px">${prog}</td>
      <td class="text-nowrap">${j.status === "pending" || j.status === "running" ? cancelBtn(j) : ""}
        ${j.status === "error" ? retryBtn(j) : ""}</td></tr>`;
  }

  // Solo se reescribe lo que cambia: sin parpadeo y sin romper un arrastre.
  function put(el, html) {
    if (el && el._sdHtml !== html) { el.innerHTML = html; el._sdHtml = html; }
  }

  let dragId = null;
  let moving = 0;

  function render(data) {
    const jobs = data.jobs || [];
    if (dashRows) {
      put(dashRows, jobs.map(dashRow).join("") ||
        `<tr><td colspan="5" class="empty">Cola vacía</td></tr>`);
    }
    if (full) {
      const by = (s) => jobs.filter((j) => j.status === s);
      put(runBox, by("running").map(runCard).join("") ||
        `<div class="empty py-3">${data.paused ? "Cola pausada: no empieza nada nuevo." : "Nada descargándose ahora mismo."}</div>`);
      if (!dragId && !moving) {
        put(pend, by("pending").map(pendRow).join("") ||
          `<tr><td colspan="5" class="empty">No hay pendientes.</td></tr>`);
      }
      put(errRows, by("error").map(errRow).join("") ||
        `<tr><td colspan="3" class="text-secondary small py-3 text-center">Sin errores.</td></tr>`);
      const s = data.stats || {};
      document.querySelectorAll("[data-q-stat]").forEach((el) => {
        const v = s[el.dataset.qStat];
        if (v !== undefined) el.textContent = v;
      });
    }
    if (summary) {
      const s = data.stats || {};
      summary.innerHTML =
        (data.paused ? `<b class="text-warning">⏸ Cola pausada</b> &nbsp; ` : "") +
        (full ? "" : `En cola: <b>${s.queued}</b> &nbsp; Descargando: <b>${s.running}</b> &nbsp; Errores: <b>${s.errors}</b>`);
    }
  }

  async function tick() {
    if (document.hidden) return;
    try {
      const r = await fetch(url);
      render(await r.json());
    } catch (e) { /* red caída: reintenta al siguiente ciclo */ }
  }

  async function move(id, where) {
    moving += 1;
    const fd = new FormData();
    fd.append("where", where);
    try {
      const r = await fetch(`/jobs/${id}/move`, {
        method: "POST", body: fd, headers: { "X-Requested-With": "fetch" },
      });
      const data = await r.json();
      if (!data.ok) sdToast("Solo se pueden mover trabajos pendientes", "err");
    } catch (e) {
      sdToast("No se pudo mover", "err");
    } finally {
      moving -= 1;
    }
    pend._sdHtml = null;
    tick();
  }

  if (full) {
    const init = document.getElementById("q-init");
    if (init) { try { render(JSON.parse(init.textContent)); } catch (e) { /* tick lo arregla */ } }

    pend.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-job-move]");
      if (!btn) return;
      ev.preventDefault();
      btn.disabled = true;
      move(btn.dataset.jobMove, btn.dataset.where);
    });

    const clearMarks = () => pend.querySelectorAll(".drop-before, .drop-after")
      .forEach((r) => r.classList.remove("drop-before", "drop-after"));

    pend.addEventListener("dragstart", (ev) => {
      const tr = ev.target.closest && ev.target.closest("tr[data-job]");
      if (!tr) return;
      dragId = tr.dataset.job;
      tr.classList.add("is-dragging");
      ev.dataTransfer.effectAllowed = "move";
      ev.dataTransfer.setData("text/plain", dragId);
    });
    pend.addEventListener("dragover", (ev) => {
      if (!dragId) return;
      const tr = ev.target.closest("tr[data-job]");
      ev.preventDefault();
      ev.dataTransfer.dropEffect = "move";
      clearMarks();
      if (!tr || tr.dataset.job === dragId) return;
      const r = tr.getBoundingClientRect();
      tr.classList.add(ev.clientY > r.top + r.height / 2 ? "drop-after" : "drop-before");
    });
    pend.addEventListener("drop", (ev) => {
      if (!dragId) return;
      ev.preventDefault();
      const tr = pend.querySelector(".drop-before, .drop-after");
      const dragged = pend.querySelector(`tr[data-job="${dragId}"]`);
      const id = dragId;
      if (tr && dragged) {
        const after = tr.classList.contains("drop-after");
        if (after) tr.after(dragged); else tr.before(dragged);
        pend.querySelectorAll("tr[data-job] .sd-qpos").forEach((c, i) => { c.textContent = i + 1; });
        dragged.classList.add("just-moved");
        move(id, `${after ? "after" : "before"}:${tr.dataset.job}`);
      }
      clearMarks();
    });
    pend.addEventListener("dragend", () => {
      clearMarks();
      pend.querySelectorAll(".is-dragging").forEach((r) => r.classList.remove("is-dragging"));
      dragId = null;
    });
  }

  tick();
  setInterval(tick, 2000);
  document.addEventListener("visibilitychange", tick);
})();

document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-copy]");
  if (!btn) return;
  const text = btn.getAttribute("data-copy") || "";
  const old = btn.textContent;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    btn.textContent = "Copiado";
  } catch (e) {
    btn.textContent = "No copiado";
  }
  setTimeout(() => { btn.textContent = old; }, 1200);
});

// --- marcar como descargado sin recargar ni saltar arriba -----------------
async function postForm(url, data) {
  const r = await fetch(url, {
    method: "POST",
    body: data,
    headers: { "X-Requested-With": "fetch" },
  });
  const tipo = r.headers.get("content-type") || "";
  if (tipo.includes("application/json")) {
    const json = await r.json();
    if (!r.ok && json.ok === undefined) json.ok = false;
    return json;
  }
  // Respuesta HTML (redirección seguida): la acción se hizo aunque no haya JSON.
  if (!r.ok) throw new Error("Error " + r.status);
  return { ok: true, ids: [] };
}

function gotCell(id, got, next) {
  if (got) {
    return '<span class="badge done">sí</span> <form class="inline" data-ajax-got method="post" action="/episodes/' +
      id + '/got"><input type="hidden" name="got" value="0"><input type="hidden" name="next" value="' + next +
      '"><button class="small">Quitar</button></form>';
  }
  return '<form class="inline" data-ajax-got method="post" action="/episodes/' + id +
    '/got"><input type="hidden" name="got" value="1"><input type="hidden" name="next" value="' + next +
    '"><button class="small">Marcar</button></form>';
}

document.addEventListener("submit", async (ev) => {
  const form = ev.target.closest("form[data-ajax-got]");
  if (!form) return;
  ev.preventDefault();
  const btn = form.querySelector("button");
  if (btn) btn.disabled = true;
  try {
    const data = await postForm(form.action, new FormData(form));
    if (!data.ok) throw new Error(data.error || "Error");
    const row = form.closest("tr");
    if (form.dataset.removeRow === "1" && row) {
      row.remove();
      const total = document.getElementById("pend-total");
      if (total) total.textContent = document.querySelectorAll("tr[data-ep]").length;
    } else if (row) {
      const cell = row.querySelector("[data-got-cell]");
      if (cell) cell.innerHTML = gotCell(data.id, data.got, window.location.pathname);
    }
  } catch (e) {
    if (btn) btn.disabled = false;
    alert(e.message || "No se pudo marcar");
  }
});

document.addEventListener("change", (ev) => {
  const all = ev.target.closest("[data-check-all]");
  if (!all) return;
  const box = document.querySelector(all.getAttribute("data-check-all"));
  if (!box) return;
  box.querySelectorAll('input[name="ep"]').forEach((c) => { c.checked = all.checked; });
});

document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-bulk-mark]");
  if (!btn) return;
  ev.preventDefault();
  const sel = btn.getAttribute("data-bulk-source");
  const source = sel ? document.querySelector(sel) : btn.closest("form");
  if (!source) return;
  const ids = [...source.querySelectorAll('input[name="ep"]:checked')].map((c) => c.value);
  if (!ids.length) { alert("Selecciona algún capítulo"); return; }
  btn.disabled = true;
  const fd = new FormData();
  ids.forEach((id) => fd.append("ep", id));
  try {
    const data = await postForm(btn.getAttribute("data-bulk-mark"), fd);
    if (btn.dataset.removeRows === "1") {
      data.ids.forEach((id) => {
        const row = document.querySelector('tr[data-ep="' + id + '"]');
        if (row) row.remove();
      });
      const total = document.getElementById("pend-total");
      if (total) total.textContent = document.querySelectorAll("tr[data-ep]").length;
    } else {
      data.ids.forEach((id) => {
        const row = document.querySelector('tr[data-ep="' + id + '"]');
        const cell = row && row.querySelector("[data-got-cell]");
        if (cell) cell.innerHTML = gotCell(id, 1, window.location.pathname);
      });
    }
  } catch (e) {
    alert("No se pudo marcar");
  } finally {
    btn.disabled = false;
  }
});

document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-download-selected]");
  if (!btn) return;
  ev.preventDefault();
  const sel = btn.getAttribute("data-bulk-source");
  const src = sel ? document.querySelector(sel) : btn.closest("table");
  if (!src) return;
  const boxes = [...src.querySelectorAll('input[name="ep"]:checked')];
  if (!boxes.length) { alert("Selecciona algún capítulo"); return; }
  const fd = new FormData();
  boxes.forEach((b) => fd.append("ep", b.value));
  btn.disabled = true;
  try {
    const data = await postForm(btn.getAttribute("data-download-selected"), fd);
    if (data.ok === false) throw new Error(data.error || "No se pudo encolar");
    markQueued(data);
    boxes.forEach((b) => { b.checked = false; });
    const all = src.querySelector("thead input[type=checkbox]");
    if (all) all.checked = false;
    sdToast(data.msg || "Enviado a la cola", (data.ids || []).length || (data.scheduled || []).length ? "ok" : "warn");
  } catch (e) {
    sdToast(e.message || "No se pudo encolar", "err");
  } finally {
    btn.disabled = false;
  }
});

function markQueued(data) {
  (data.ids || []).forEach((id) => {
    const row = document.querySelector('tr[data-ep="' + id + '"]');
    const st = row && row.querySelector("[data-status-cell]");
    if (st) st.innerHTML = '<span class="sd-badge queued">en cola</span>';
  });
  (data.scheduled || []).forEach((id) => {
    const row = document.querySelector('tr[data-ep="' + id + '"]');
    const st = row && row.querySelector("[data-status-cell]");
    if (st && !st.querySelector("[data-want-badge]")) {
      st.insertAdjacentHTML("beforeend", ' <span class="sd-badge queued" data-want-badge>programado</span>');
    }
  });
}

document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-season-download]");
  if (!btn) return;
  ev.preventDefault();
  btn.disabled = true;
  try {
    const data = await postForm(btn.getAttribute("data-season-download"), new FormData());
    if (data.ok === false) throw new Error(data.error || "No se pudo encolar");
    markQueued(data);
    sdToast("Temporada " + btn.dataset.season + ": " + (data.msg || "enviada a la cola"),
      (data.ids || []).length || (data.scheduled || []).length ? "ok" : "warn");
  } catch (e) {
    sdToast(e.message || "No se pudo encolar la temporada", "err");
  } finally {
    btn.disabled = false;
  }
});

document.addEventListener("submit", async (ev) => {
  const form = ev.target.closest("form[data-ajax-want]");
  if (!form) return;
  ev.preventDefault();
  const btn = form.querySelector("button");
  if (btn) btn.disabled = true;
  try {
    const data = await postForm(form.action, new FormData(form));
    if (data.ok === false) throw new Error(data.error || "Error");
    const want = Number(data.want) === 1;
    form.querySelector('input[name="want"]').value = want ? "0" : "1";
    if (btn) {
      btn.textContent = want ? "Desprogramar" : "Programar";
      btn.className = "btn btn-sm py-0 " + (want ? "btn-outline-secondary" : "btn-outline-light");
    }
    const st = form.closest("tr") && form.closest("tr").querySelector("[data-status-cell]");
    if (st) {
      st.querySelectorAll("[data-want-badge]").forEach((b) => b.remove());
      if (want) st.insertAdjacentHTML("beforeend", ' <span class="sd-badge queued" data-want-badge>programado</span>');
    }
    sdToast(data.msg || "Hecho", "ok");
  } catch (e) {
    sdToast(e.message || "No se pudo programar", "err");
  } finally {
    if (btn) btn.disabled = false;
  }
});

document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-mark-season]");
  if (!btn) return;
  ev.preventDefault();
  if (!confirm("¿Marcar como descargada toda la temporada " + btn.dataset.season + "?")) return;
  btn.disabled = true;
  try {
    const data = await postForm(btn.getAttribute("data-mark-season"), new FormData());
    if (!data.ok) throw new Error(data.error || "Error");
    const block = btn.closest("details");
    data.ids.forEach((id) => {
      const row = document.querySelector('tr[data-ep="' + id + '"]');
      if (!row) return;
      const cell = row.querySelector("[data-got-cell]");
      if (cell) cell.innerHTML = gotCell(id, 1, window.location.pathname);
      const st = row.querySelector("[data-status-cell]");
      if (st) st.innerHTML = '<span class="sd-badge done">descargado</span>';
      const cb = row.querySelector('input[name="ep"]');
      if (cb) cb.remove();
    });
    if (block) {
      const rows = [...block.querySelectorAll("tr[data-ep]")];
      const hechos = rows.filter((r) => r.querySelector("[data-got-cell] .done, [data-status-cell] .done")).length;
      const count = block.querySelector("[data-season-count]");
      if (count) count.textContent = hechos + "/" + rows.length;
      if (hechos === rows.length) btn.remove();
    }
  } catch (e) {
    alert(e.message || "No se pudo marcar");
  } finally {
    btn.disabled = false;
  }
});

// --- Novedades: programar sin recargar ------------------------------------
document.addEventListener("submit", async (ev) => {
  const form = ev.target.closest("form[data-ajax-programar]");
  if (!form) return;
  ev.preventDefault();
  const btn = form.querySelector("button");
  if (btn) btn.disabled = true;
  try {
    const data = await postForm(form.action, new FormData(form));
    if (data.ok === false) throw new Error(data.msg || data.error || "No se pudo programar");
    const fecha = (form.querySelector('input[name="air_date"]') || {}).value || "";
    form.outerHTML = `<span class="sd-badge queued" title="Se encolará cuando se emita">programado ${sdEsc(fecha.slice(5))}</span>`;
    sdToast(data.msg || "Programado", "ok");
  } catch (e) {
    if (btn) btn.disabled = false;
    sdToast(e.message || "No se pudo programar", "err");
  }
});

// --- Novedades: año y nota de películas (sin bloquear la carga) -----------
(function () {
  const pend = [...document.querySelectorAll("[data-rating-pending]")];
  if (!pend.length) return;
  const titles = [...new Set(pend.map((el) => el.dataset.movieMeta))];

  function paint(title, info) {
    const sel = (attr) => [...document.querySelectorAll(`[${attr}]`)].filter((el) => el.getAttribute(attr) === title);
    sel("data-movie-meta").forEach((el) => {
      el.removeAttribute("data-rating-pending");
      if (!info || !info.found) { el.innerHTML = '<span class="text-secondary">Sin nota</span>'; return; }
      const votos = info.votes ? ` <small>(${Number(info.votes).toLocaleString("es-ES")})</small>` : "";
      el.innerHTML = (info.year ? `<span>${sdEsc(info.year)}</span>` : "") +
        (info.rating != null ? `<span class="nov-rate">${sdEsc(info.source)} <b>${Number(info.rating).toFixed(1)}</b>${votos}</span>` : "");
    });
    sel("data-score-for").forEach((el) => {
      if (!info || info.rating == null) return;
      el.textContent = "★ " + Number(info.rating).toFixed(1);
      if (info.url) el.href = info.url;
      el.title = "Nota " + (info.source || "");
      el.classList.remove("d-none");
    });
  }

  async function lote(chunk) {
    try {
      const r = await fetch("/api/ratings", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ titles: chunk }),
      });
      const data = await r.json();
      chunk.forEach((t) => paint(t, (data.ratings || {})[t]));
    } catch (e) {
      chunk.forEach((t) => paint(t, null));
    }
  }

  (async () => {
    for (let i = 0; i < titles.length; i += 12) {
      await lote(titles.slice(i, i + 12));
    }
  })();
})();

/* Torrents: copiar enlaces eD2k / magnet al portapapeles. */
(() => {
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-copy]");
    if (!btn) return;
    const text = btn.getAttribute("data-copy") || "";
    if (!text) return;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); } catch (err) { /* sin permiso */ }
        ta.remove();
      }
      const old = btn.textContent;
      btn.textContent = "Copiado";
      btn.classList.add("btn-success");
      setTimeout(() => { btn.textContent = old; btn.classList.remove("btn-success"); }, 1400);
    } catch (err) {
      btn.textContent = "No se pudo copiar";
      setTimeout(() => { btn.textContent = "Copiar"; }, 1600);
    }
  });
})();

/* Torrents: cola — selección múltiple, copiar en bloque y marcar como bajando. */
(() => {
  const checks = () => Array.from(document.querySelectorAll(".q-check"));
  const sel = () => checks().filter((c) => c.checked);
  const selWithLink = () => sel().filter((c) => c.getAttribute("data-has-link") === "1");

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (err) { /* sin permiso */ }
    ta.remove();
  }

  function markCopied(ids) {
    if (!ids.length) return;
    fetch("/torrents/cola/copiado", {
      method: "POST",
      body: new URLSearchParams({ ids: ids.join(",") }),
      headers: { "X-Requested-With": "fetch" },
    }).then((r) => r.json().catch(() => null)).then((j) => {
      if (j && j.ids) {
        j.ids.forEach((id) => {
          const cb = document.querySelector('.q-check[value="' + id + '"]');
          if (cb) cb.setAttribute("data-copied", "1");
        });
      }
      refresh();
    }).catch(() => {});
  }

  async function copyFrom(filterFn, btn, label) {
    const links = sel().filter(filterFn)
      .map((c) => c.getAttribute("data-link") || "")
      .filter(Boolean);
    if (!links.length) return;
    const old = btn.textContent;
    try {
      await copyText(links.join("\n"));
      btn.textContent = label || ("Copiados " + links.length);
      btn.classList.add("btn-success");
      setTimeout(() => { btn.textContent = old; btn.classList.remove("btn-success"); }, 1500);
      markCopied(selWithLink().map((c) => c.value));
    } catch (err) {
      btn.textContent = "No se pudo copiar";
      setTimeout(() => { btn.textContent = old; }, 1600);
    }
  }

  // Copiar una fila suelta también deja constancia de «copiado».
  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".t-actions [data-copy]");
    if (!btn) return;
    const tr = btn.closest("tr[data-qid]");
    if (tr) markCopied([tr.getAttribute("data-qid")]);
  });

  const bar = document.getElementById("qBulkBar");
  if (!bar) return;
  const all = document.getElementById("qSelAll");
  const btnAll = document.getElementById("qCopySel");
  const btnEd2k = document.getElementById("qCopyEd2kSel");
  const mark = document.getElementById("qMarkStarted");
  const startForm = document.getElementById("qStartForm");
  const startIds = document.getElementById("qStartIds");
  const cAll = document.getElementById("qSelCount");
  const cEd2k = document.getElementById("qSelEd2k");

  function refresh() {
    const s = sel();
    const wl = selWithLink();
    const ed = wl.filter((c) => c.getAttribute("data-link-type") === "ed2k");
    if (cAll) cAll.textContent = String(wl.length);
    if (cEd2k) cEd2k.textContent = String(ed.length);
    if (btnAll) btnAll.disabled = wl.length === 0;
    if (btnEd2k) btnEd2k.disabled = ed.length === 0;
    if (mark) mark.disabled = s.length === 0;
    if (startIds) {
      startIds.innerHTML = "";
      s.forEach((c) => {
        const inp = document.createElement("input");
        inp.type = "hidden";
        inp.name = "ids";
        inp.value = c.value;
        startIds.appendChild(inp);
      });
    }
    if (all) {
      all.checked = s.length > 0 && s.length === checks().length;
      all.indeterminate = s.length > 0 && s.length < checks().length;
    }
    document.querySelectorAll(".q-check").forEach((c) => {
      const tr = c.closest("tr");
      if (tr) tr.classList.toggle("is-selected", c.checked);
    });
    const ready = wl.length > 0 && wl.every((c) => c.getAttribute("data-copied") === "1");
    bar.classList.toggle("is-copied", ready);
    if (mark) {
      mark.classList.toggle("btn-success", ready);
      mark.classList.toggle("btn-outline-success", !ready);
      mark.title = ready
        ? "Marcar como bajando: salen de pendientes y no volverán a la cola"
        : "Copia primero los enlaces y pégalos en eMule; luego márcalas como bajando";
    }
  }

  document.addEventListener("change", (e) => {
    if (e.target === all) checks().forEach((c) => { c.checked = all.checked; });
    if (e.target === all || (e.target.classList && e.target.classList.contains("q-check"))) refresh();
  });

  if (btnAll) {
    btnAll.addEventListener("click", () =>
      copyFrom((c) => c.getAttribute("data-has-link") === "1" && !!c.getAttribute("data-link"),
               btnAll, null));
  }
  if (btnEd2k) {
    btnEd2k.addEventListener("click", () =>
      copyFrom((c) => c.getAttribute("data-link-type") === "ed2k" && !!c.getAttribute("data-link"),
               btnEd2k, null));
  }
  if (startForm) {
    startForm.addEventListener("submit", (e) => {
      if (!sel().length) e.preventDefault();
    });
  }
  refresh();
})();

/* Torrents: CRUD de seguimientos — desplegar/ocultar el formulario de edición. */
(() => {
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-edit-toggle]");
    if (!btn) return;
    const id = btn.getAttribute("data-edit-toggle");
    const row = document.getElementById(id);
    if (!row) return;
    const open = row.hasAttribute("hidden");
    if (open) row.removeAttribute("hidden"); else row.setAttribute("hidden", "");
    btn.textContent = open ? "✎ Cerrar" : "✎ Editar";
  });
})();
