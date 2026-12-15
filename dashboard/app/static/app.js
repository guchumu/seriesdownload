(function () {
  const rows = document.getElementById("jobs-body");
  const summary = document.getElementById("queue-summary");
  // Solo el panel y la cola muestran la cola: el resto de páginas no sondea.
  if (!rows && !summary) return;
  const url = location.pathname === "/" ? "/api/queue?limit=8" : "/api/queue";

  const badge = (s) => `<span class="sd-badge ${s}">${s}</span>`;

  function bar(p) {
    const v = Math.max(0, Math.min(100, Number(p) || 0));
    return `<div class="progress"><span style="width:${v}%"></span></div>`;
  }

  const reorder = !!(rows && rows.dataset.reorder);
  const MOVES = [["top", "⤒", "Primero"], ["up", "↑", "Subir"], ["down", "↓", "Bajar"], ["bottom", "⤓", "Último"]];

  function fmt(j) {
    const title = `T${String(j.season).padStart(2, "0")}E${String(j.number).padStart(2, "0")}`;
    const name = (j.episode_title || "").replace(/</g, "&lt;");
    const prog = j.status === "running"
      ? `${bar(j.progress)}<small>${(j.progress || 0).toFixed(1)}% ${j.speed || ""} ${j.eta ? "ETA " + j.eta : ""}</small>`
      : (j.status === "error" ? `<small class="dim">${(j.error || "").slice(0, 120)}</small>` : "");
    const moves = reorder && j.status === "pending"
      ? MOVES.map(([w, icon, t]) =>
        `<button class="small" data-job-move="${j.id}" data-where="${w}" title="${t}">${icon}</button>`).join(" ")
      : "";
    return `${reorder ? `<td class="dim">${j.status === "pending" ? j.rn : ""}</td>` : ""}
      <td>${badge(j.status)}</td>
      <td><a href="/series/${j.series_id}">${j.series_title}</a><br><small class="dim">${j.platform_name}</small></td>
      <td>${title}<br><small class="dim">${name}</small></td>
      <td style="min-width:140px">${prog}</td>
      <td class="text-nowrap">${moves}
        ${j.status === 'pending' || j.status === 'running'
        ? `<form class="inline" method="post" action="/jobs/${j.id}/cancel"><button class="small danger">✖ Cancelar</button></form>` : ''}
        ${j.status === 'error' || j.status === 'cancelled'
        ? `<form class="inline" method="post" action="/jobs/${j.id}/retry"><button class="small primary">Reintentar</button></form>` : ''}
        <form class="inline" method="post" action="/jobs/${j.id}/delete"><button class="small">Borrar</button></form></td>`;
  }

  async function tick() {
    if (document.hidden) return;
    try {
      const r = await fetch(url);
      const data = await r.json();
      if (rows) {
        rows.innerHTML = data.jobs.map((j) => `<tr>${fmt(j)}</tr>`).join("") ||
          `<tr><td colspan="${reorder ? 6 : 5}" class="empty">Cola vacia</td></tr>`;
      }
      if (summary) {
        const s = data.stats;
        summary.innerHTML =
          (data.paused ? `<b class="text-warning">⏸ Cola pausada</b> &nbsp; ` : "") +
          `En cola: <b>${s.queued}</b> &nbsp; Descargando: <b>${s.running}</b> &nbsp; Errores: <b>${s.errors}</b>`;
      }
    } catch (e) { /* red caida: reintenta al siguiente ciclo */ }
  }

  if (reorder) {
    rows.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-job-move]");
      if (!btn) return;
      ev.preventDefault();
      btn.disabled = true;
      const fd = new FormData();
      fd.append("where", btn.dataset.where);
      try {
        await fetch(`/jobs/${btn.dataset.jobMove}/move`, {
          method: "POST", body: fd, headers: { "X-Requested-With": "fetch" },
        });
      } catch (e) { /* se ve en el siguiente refresco */ }
      tick();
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
  return r.json();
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
    data.ids.forEach((id) => {
      const row = document.querySelector('tr[data-ep="' + id + '"]');
      if (!row) return;
      const st = row.querySelector("[data-status-cell]");
      if (st) st.innerHTML = '<span class="badge queued">en cola</span>';
      const cb = row.querySelector('input[name="ep"]');
      if (cb) cb.checked = false;
    });
  } catch (e) {
    alert("No se pudo encolar");
  } finally {
    btn.disabled = false;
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
