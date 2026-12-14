"use strict";

const WINDOWS = { "1h": "1h", "24h": "24h", "7d": "7d", "30d": "30d" };
const REFRESH_MS = 30000;

let currentWindow = "24h";
let timer = null;

const els = {
  summary: document.getElementById("summary"),
  grid: document.getElementById("grid"),
  count: document.getElementById("count"),
  updated: document.getElementById("updated"),
};

/* ---- formatting helpers ---- */

function fmtLatency(ms) {
  if (ms == null) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.round(ms / 60000)} min`;
}

function fmtPct(p) {
  return p == null ? "—" : `${Number(p.toFixed(2))}%`;
}

function fmtTime(ts) {
  if (ts == null) return "—";
  return new Date(ts * 1000).toLocaleString();
}

function fmtBarTime(ts) {
  return new Date(ts * 1000).toLocaleString([], {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

/* weighted average latency across the window's filled bars */
function windowAvg(bars) {
  let num = 0, den = 0;
  for (const b of bars) {
    if (b && b.avg_ms != null) {
      num += b.avg_ms * b.checks;
      den += b.checks;
    }
  }
  return den ? num / den : null;
}

/* ---- rendering ---- */

const SPARK_W = 120;
const SPARK_H = 38;

function sparkline(bars) {
  const pts = bars.filter((b) => b && b.avg_ms != null);
  if (pts.length < 2) return null;
  const w = SPARK_W, h = SPARK_H;
  const vals = pts.map((b) => b.avg_ms);
  const min = Math.min(...vals), max = Math.max(...vals);
  const span = (max - min) || 1;
  const step = (w - 4) / (pts.length - 1);
  const coords = vals.map((v, i) => [
    2 + i * step,
    h - 3 - ((v - min) / span) * (h - 8),
  ]);
  const line = coords
    .map((c, i) => `${i ? "L" : "M"}${c[0].toFixed(1)} ${c[1].toFixed(1)}`)
    .join(" ");
  const area = `${line} L${coords[coords.length - 1][0].toFixed(1)} ${h}` +
               ` L${coords[0][0].toFixed(1)} ${h} Z`;
  /* invisible hit zones: one full-height column per point, carrying its data */
  const hits = pts.map((b, i) => {
    const x = Math.max(0, Math.min(2 + i * step - step / 2, w - step));
    return `<rect x="${x.toFixed(1)}" y="0" width="${step.toFixed(1)}" height="${h}"` +
           ` data-ts="${b.ts}" data-ms="${b.avg_ms}"` +
           ` data-x="${coords[i][0].toFixed(1)}" data-y="${coords[i][1].toFixed(1)}"/>`;
  }).join("");
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">` +
         `<path class="spark-fill" d="${area}"/>` +
         `<path class="spark-line" d="${line}"/>` +
         hits + `</svg>`;
}

function renderBars(container, bars) {
  for (const b of bars) {
    const bar = document.createElement("span");
    if (!b) {
      bar.className = "none";
      bar.title = "no data";
    } else {
      bar.className = b.down === 0 ? "ok" : b.down === b.checks ? "fail" : "warn";
      bar.title = `${fmtBarTime(b.ts)} · ${b.checks} check${b.checks > 1 ? "s" : ""}` +
                  ` · ${b.down} down · avg ${fmtLatency(b.avg_ms)}`;
    }
    container.append(bar);
  }
}

const STATUS_BADGE = {
  up: "Operational",
  down: "Down",
  pending: "Pending",
};

function renderService(s) {
  const card = document.createElement("article");
  card.className = `card ${s.status}`;
  card.title = s.url;

  const head = document.createElement("div");
  head.className = "card-head";

  const h = document.createElement("h3");
  h.textContent = s.name;
  head.append(h);

  const typeBadge = document.createElement("span");
  typeBadge.className = "type-badge";
  const kind = (s.type || "http").toUpperCase() + (s.probe ? "+PROBE" : "");
  typeBadge.textContent = kind;
  typeBadge.title = `check type: ${kind.toLowerCase()}`;
  head.append(typeBadge);

  card.append(head);

  const badge = document.createElement("span");
  badge.className = `badge ${s.status}`;
  badge.textContent = STATUS_BADGE[s.status] || s.status;
  card.append(badge);

  const latency = document.createElement("div");
  latency.className = "latency";
  const strong = document.createElement("strong");
  strong.textContent = fmtLatency(s.latency_ms);
  latency.append(strong);
  const unit = document.createElement("span");
  unit.textContent = "response time";
  latency.append(unit);
  card.append(latency);

  const sparkSvg = sparkline(s.bars);
  if (sparkSvg) {
    const spark = document.createElement("div");
    spark.className = "spark";
    /* numbers only in the svg markup, safe for innerHTML */
    spark.innerHTML = sparkSvg +
      '<div class="spark-vline"></div><div class="spark-dot"></div>';
    card.append(spark);
  }

  const bars = document.createElement("div");
  bars.className = "bars";
  renderBars(bars, s.bars);
  card.append(bars);

  const footer = document.createElement("div");
  footer.className = "card-footer";
  const left = document.createElement("span");
  left.textContent = WINDOWS[currentWindow];
  const right = document.createElement("span");
  right.textContent = `uptime ${fmtPct(s.uptime[currentWindow])} · avg ${fmtLatency(windowAvg(s.bars))}`;
  footer.append(left, right);
  card.append(footer);

  return card;
}

function renderSummary(services, generatedAt) {
  const total = services.length;
  const down = services.filter((s) => s.status === "down").length;
  const pending = services.filter((s) => s.status === "pending").length;

  els.summary.hidden = total === 0;
  els.summary.className = "summary " + (down ? "bad" : pending ? "warn" : "good");

  const dot = document.createElement("span");
  dot.className = "dot";
  dot.textContent = down ? "⚠️" : pending ? "⏳" : "✅";

  const text = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = down
    ? `${down} of ${total} services is down`
    : pending
      ? `${pending} of ${total} services pending`
      : total === 1 ? "The service is operational" : `All ${total} services are operational`;
  text.append(title);

  const small = document.createElement("small");
  small.textContent = `Last checked at ${fmtTime(generatedAt)}`;
  text.append(small);

  els.summary.replaceChildren(dot, text);
}

/* page title, applied from the API payload */
function applyTitle(title) {
  document.title = title;
  const h1 = document.querySelector("header h1");
  const logo = document.createElement("span");
  logo.className = "logo";
  logo.textContent = "🐻";
  if (title === "uptime-koguma") {
    h1.replaceChildren(logo, " uptime-");
    const accent = document.createElement("span");
    accent.className = "accent";
    accent.textContent = "koguma";
    h1.append(accent);
  } else {
    h1.replaceChildren(logo, " ", title);
  }
}

function render(data) {
  applyTitle(data.title);
  renderSummary(data.services, data.generated_at);

  els.count.textContent = `(${data.services.length})`;
  els.grid.replaceChildren(...data.services.map(renderService));

  els.updated.textContent =
    `Window: ${WINDOWS[currentWindow]} · refreshes every ${REFRESH_MS / 1000} s`;
}

/* floating tooltip + cursor (dashed line and dot) for sparkline hover */
const sparkTip = document.createElement("div");
sparkTip.className = "spark-tip";
sparkTip.hidden = true;
document.body.append(sparkTip);

let sparkCursorBox = null;

function hideSparkFx() {
  sparkTip.hidden = true;
  if (sparkCursorBox) {
    sparkCursorBox.querySelector(".spark-vline").classList.remove("on");
    sparkCursorBox.querySelector(".spark-dot").classList.remove("on");
    sparkCursorBox = null;
  }
}

function showSparkCursor(sparkBox, fx, fy) {
  if (sparkBox !== sparkCursorBox) {
    hideSparkFx();
    sparkCursorBox = sparkBox;
  }
  const left = `${(fx / SPARK_W) * 100}%`;
  const vline = sparkBox.querySelector(".spark-vline");
  const dot = sparkBox.querySelector(".spark-dot");
  vline.style.left = left;
  dot.style.left = left;
  dot.style.top = `${(fy / SPARK_H) * 100}%`;
  vline.classList.add("on");
  dot.classList.add("on");
}

els.grid.addEventListener("mousemove", (e) => {
  const hit = e.target.closest("rect[data-ts]");
  if (!hit) {
    hideSparkFx();
    return;
  }
  showSparkCursor(hit.closest(".spark"), Number(hit.dataset.x), Number(hit.dataset.y));
  sparkTip.textContent =
    `${fmtBarTime(Number(hit.dataset.ts))} · ${fmtLatency(Number(hit.dataset.ms))}`;
  sparkTip.hidden = false;
  const x = Math.min(e.clientX + 12, window.innerWidth - sparkTip.offsetWidth - 8);
  sparkTip.style.left = `${x}px`;
  sparkTip.style.top = `${e.clientY - 30}px`;
});
els.grid.addEventListener("mouseleave", hideSparkFx);

/* ---- data loading ---- */

async function load() {
  try {
    const res = await fetch(`/api/status?window=${currentWindow}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    render(await res.json());
  } catch (err) {
    els.updated.textContent = `Failed to load status: ${err.message}`;
  }
}

function setWindow(w) {
  currentWindow = w;
  for (const btn of document.querySelectorAll("#windows button")) {
    btn.classList.toggle("active", btn.dataset.w === w);
  }
  load();
}

for (const btn of document.querySelectorAll("#windows button")) {
  btn.addEventListener("click", () => setWindow(btn.dataset.w));
}

/* refresh periodically, and immediately when the tab becomes visible again */
timer = setInterval(load, REFRESH_MS);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") load();
});

load();
