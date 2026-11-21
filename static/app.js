// FalconAway front end. No secrets here: every AI and data call goes through the backend.
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => "$" + Math.round(n).toLocaleString("en-US");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const state = { meta: null, plan: null, rec: null, request: null, settings: null, planKey: null, stale: false,
                visited: new Set(["request"]), chosen: null, map: null };

const PHRASES = {
  choose: ["Locking in your choice…", "Building the itinerary…", "Assigning rooms…", "Drawing the map…", "Drafting the quote request…"],
  parse: ["Reading your request…", "Finding the opponent and venue…", "Counting players, coaches and staff…",
          "Checking departure constraints…", "Noting meal preferences…"],
  plan: ["Searching hotels near the stadium…", "Comparing nightly rates…", "Checking bus capacity for the whole team…",
         "Calculating driver hours…", "Counting rooms for every traveler…", "Looking for team-friendly restaurants…",
         "Timing meals around kickoff…", "Checking BGSU travel policies…", "Comparing prices across packages…",
         "Verifying the stay dates…", "Estimating drive times…", "Balancing rest against cost…"],
  rec: ["Weighing rest against cost…", "Reading policy flags…", "Comparing arrival times…", "Checking the budget…",
        "Writing pros and cons for each package…"],
};
const EXAMPLES = [
  "Away game at Bradley on Saturday, Dec 5 at 7 PM. 26 players, 3 coaches and 2 staff. We can't leave before 2 PM on Friday.",
  "We won the conference! NCAA game at Marshall on Sunday, Nov 29 at 1 PM. 26 players, 3 coaches and 2 staff. We can't leave before 10 AM on Saturday, keep hotels under $150 a night.",
];
const STEP_LABELS = { validate: "Trip date", route: "Route to the stadium", hotels: "Hotel prices",
                      restaurants: "Restaurants nearby", times: "Drive times", pricing: "Packages and BGSU rules" };

// ---------- utilities ----------
async function api(path, body) {
  let method = body ? "POST" : "GET";
  if (body && body._method) { method = body._method; body = { ...body }; delete body._method; }
  const send = body && Object.keys(body).length ? JSON.stringify(body) : undefined;
  const res = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: send });
  const data = await res.json().catch(() => ({ error: "Unexpected server response." }));
  if (!res.ok) throw new Error(data.error || `Error ${res.status}`);
  return data;
}
function msg(el, kind, text) { el.insertAdjacentHTML("beforeend", `<div class="msg ${kind}">${esc(text)}</div>`); }
function shuffle(a) { a = [...a]; for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; } return a; }
function rotate(el, list, every = 1600) {
  let items = shuffle(list), i = 0;
  el.textContent = items[0];
  const id = setInterval(() => {
    el.classList.add("fade");
    setTimeout(() => { i = (i + 1) % items.length; if (i === 0) items = shuffle(list); el.textContent = items[i]; el.classList.remove("fade"); }, 250);
  }, every);
  return () => clearInterval(id);
}
async function withLoader(loaderEl, phrases, minMs, fn) {
  loaderEl.classList.remove("hidden");
  const stop = rotate(loaderEl.querySelector(".phrase"), phrases);
  const t0 = Date.now();
  try { return await fn(); } finally { await sleep(Math.max(0, minMs - (Date.now() - t0))); stop(); loaderEl.classList.add("hidden"); }
}
const fmtDate = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric" });
const fmtTime = (iso) => new Date(iso).toLocaleString("en-US", { weekday: "short", hour: "numeric", minute: "2-digit" });
function addDays(d, n) { const x = new Date(d + "T12:00:00"); x.setDate(x.getDate() + n); return x; }

// ---------- navigation (stepper + browser back) ----------
const ORDER = ["request", "review", "planning", "compare", "approved"];
function go(step, push = true) {
  state.visited.add(step);
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${step}`));
  const idx = ORDER.indexOf(step);
  $$(".st").forEach((s) => {
    const name = s.dataset.step, i = ORDER.indexOf(name);
    s.classList.toggle("active", i === idx);
    s.classList.toggle("done", state.visited.has(name) && i !== idx);
    s.classList.toggle("clickable", state.visited.has(name) && name !== "planning" && i !== idx);
  });
  if (step === "compare") $("#stale-box").classList.toggle("hidden", !state.stale);
  document.body.classList.toggle("wide", step === "compare");
  if (step === "approved" && state.mapArgs) setTimeout(() => drawMap(...state.mapArgs), 80);  // needs a visible container
  if (push && step !== "planning") history.pushState({ step }, "", `#${step}`);
  window.scrollTo({ top: 0, behavior: "smooth" });
}
$$(".st").forEach((s) => s.addEventListener("click", () => { if (s.classList.contains("clickable")) go(s.dataset.step); }));
window.addEventListener("popstate", (e) => { const st = e.state?.step; if (st && state.visited.has(st)) go(st, false); });
$$("[data-go]").forEach((b) => b.addEventListener("click", () => go(b.dataset.go)));

// ---------- setup ----------
async function init() {
  const meta = await api("/api/meta");
  state.meta = meta;
  const pills = [["AI (Aivana)", meta.ai_configured, "on", "no key"], ["Hotel prices", meta.live.enabled && meta.live.serpapi, "live", "estimates"],
                 ["Routes", meta.live.enabled && meta.live.ors, "live", "estimates"], ["Restaurants", meta.live.enabled && (meta.live.serpapi || meta.live.osm), meta.live.serpapi ? "Google Maps" : "OpenStreetMap", "data pack"]];
  $("#status").innerHTML = pills.map(([n, on, y, no]) => `<span class="pill ${on ? "on" : "off"}">${n}: ${on ? y : no}</span>`).join("");
  $("#examples").innerHTML = EXAMPLES.map((e, i) => `<button class="chip" data-ex="${i}">Try: “${esc(e.slice(0, 50))}…”</button>`).join("");
  $$("[data-ex]").forEach((b) => b.addEventListener("click", () => { $("#free-text").value = EXAMPLES[b.dataset.ex]; }));
  const sel = $("#opponent");
  $("#venue-list").innerHTML = meta.venues.map((v) => `<option value="${esc(v.opponent)}">${esc(v.venue)} (${esc(v.city)}, ${esc(v.state)})</option>`).join("");
  sel.value = meta.venues[0]?.opponent || "";
  $("#game-date").min = meta.today;
  $("#game-date").value = addDays(meta.today, meta.min_lead_days).toISOString().slice(0, 10);
  $("#kickoff").value = meta.venues[0]?.default_kickoff || "19:00";
  sel.addEventListener("input", () => { const v = selectedVenue(); if (v) $("#kickoff").value = v.default_kickoff; checkDestination(); });
  $("#game-date").addEventListener("change", updateSimulateBox);
  renderSettings(meta.settings);
  updateSimulateBox();
  // any change after planning marks the packages as stale
  $("#view-review").addEventListener("input", () => { if (state.plan) state.stale = requestKey() !== state.planKey; validateForm(); });
  $("#view-review").addEventListener("change", () => { if (state.plan) state.stale = requestKey() !== state.planKey; validateForm(); });
  checkDestination();
  history.replaceState({ step: "request" }, "", "#request");
  go("request", false);
}

function renderSettings(settings) {
  const labels = { players_per_room: "Players per room", staff_per_room: "Coaches/staff per room", seat_buffer_per_bus: "Seats kept free per bus",
    seats_per_bus_override: "Seats per bus (override)", meal_gap_before_game: "Hours between last meal and kickoff",
    arrive_city_hours_before_game: "Arrive in city (hours before game)", max_hotel_travel_min: "Max hotel to stadium (minutes)",
    charter_rate_factor: "Bus rate multiplier" };
  let html = "";
  for (const [key, s] of Object.entries(settings)) {
    if (key === "meal_per_diem_usd") {
      for (const m of ["breakfast", "lunch", "dinner"]) html += `<label>Meal allowance: ${m} (USD)<input data-setting="meal_per_diem_usd" data-meal="${m}" type="number" min="0" max="200" value="${s.value[m]}"><div class="origin">${esc(s.origin)}</div></label>`;
      continue;
    }
    const [lo, hi] = s.range || [];
    html += `<label>${esc(labels[key] || key)}<input data-setting="${key}" type="number" step="any" ${lo != null ? `min="${lo}" max="${hi}"` : ""} value="${s.value ?? ""}" placeholder="${s.value == null ? "auto" : ""}"><div class="origin">${esc(s.origin)}</div></label>`;
  }
  $("#settings").innerHTML = html;
}

// ---------- date rule + form validation ----------
function selectedVenue() { const o = $("#opponent").value.trim().toLowerCase(); return state.meta.venues.find((v) => v.opponent.toLowerCase() === o); }
function updateSimulateBox() {
  const d = $("#game-date").value; if (!d) { $("#simulate-box").classList.add("hidden"); return; }
  const minDate = addDays(state.meta.today, state.meta.min_lead_days), gameDate = new Date(d + "T12:00:00");
  const past = gameDate < minDate;
  $("#simulate-box").classList.toggle("hidden", !past);
  if (past) {
    const eq = new Date(minDate); eq.setDate(eq.getDate() + ((gameDate.getDay() - minDate.getDay() + 7) % 7));
    const f = (x) => x.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric" });
    const when = gameDate < new Date(state.meta.today + "T00:00:00") ? "is in the past" : `is less than ${state.meta.min_lead_days} days away`;
    $("#simulate-text").textContent = `${f(gameDate)} ${when}. FalconAway only plans future trips, so it can price the same trip on ${f(eq)} (next equivalent ${gameDate.toLocaleDateString("en-US", { weekday: "long" })}) with current prices.`;
  }
}
function validateForm() {
  const r = readRequest(), errs = [];
  if (!r.opponent || !r.opponent.trim()) errs.push("Enter the opponent.");
  const destBad = state.destOk === false;
  if (!r.date) errs.push("Enter the game date.");
  if (!r.players) errs.push("Enter the number of players.");
  if (r.date && r.earliest_departure) {
    const kick = `${r.date}T${r.kickoff_local || "23:59"}`;
    if (r.earliest_departure >= kick) errs.push("The earliest departure must be before the game. The team cannot leave after kickoff.");
  }
  // Required fields that are still empty get a red outline, so it is obvious what is left to fill.
  const empty = { opponent: !r.opponent?.trim(), date: !r.date, players: !r.players };
  for (const [name, isEmpty] of Object.entries(empty)) $(`#req-form [name=${name}]`).classList.toggle("need", isEmpty);
  const warns = r.players && (r.coaches || 0) + (r.staff || 0) === 0
    ? ["No coach or staff listed. BGSU student travel needs at least one university employee travelling with the team."] : [];
  $("#form-errors").innerHTML = errs.map((e) => `<div class="msg error">${esc(e)}</div>`).join("")
    + warns.map((w) => `<div class="msg warn">${esc(w)}</div>`).join("");
  $("#btn-plan").disabled = errs.length > 0 || destBad;
  return errs.length === 0 && !destBad;
}

// ---------- destination check (before planning) ----------
let destTimer = null;
function checkDestination() {
  clearTimeout(destTimer);
  const opp = $("#opponent").value.trim();
  const box = $("#dest-check");
  if (!opp) { state.destOk = null; box.innerHTML = ""; validateForm(); return; }
  box.innerHTML = `<span class="muted">Locating ${esc(opp)}…</span>`;
  destTimer = setTimeout(async () => {
    try {
      const d = await api(`/api/destination?opponent=${encodeURIComponent(opp)}`);
      if ($("#opponent").value.trim() !== opp) return;  // user kept typing
      state.destOk = d.ok;
      box.innerHTML = d.ok ? `<div class="msg ok">📍 ${esc(d.message)}</div>` : `<div class="msg error">✕ ${esc(d.message)}</div>`;
    } catch (e) { state.destOk = null; box.innerHTML = ""; }
    validateForm();
  }, 500);
}

// ---------- form ----------
function readRequest() {
  const f = new FormData($("#req-form"));
  const num = (k) => (f.get(k) === "" || f.get(k) == null ? null : Number(f.get(k)));
  return {
    opponent: f.get("opponent"), date: f.get("date") || null, kickoff_local: f.get("kickoff_local") || null,
    players: num("players"), coaches: num("coaches") ?? 0, staff: num("staff") ?? 0,
    earliest_departure: f.get("earliest_departure") || null,
    budget_cap_usd: num("budget_cap_usd") || null, lodging_cap_per_night_usd: num("lodging_cap_per_night_usd") || null,
    preferred_hotel: (f.get("preferred_hotel") || "").trim() || null,
    simulate_future: !$("#simulate-box").classList.contains("hidden") && $("#simulate").checked,
    preferences: { breakfast_included: f.get("breakfast_included") === "on",
                   preferred_cuisines: (f.get("preferred_cuisines") || "").split(",").map((s) => s.trim()).filter(Boolean) },
  };
}
function readSettings() {
  const out = {};
  $$("[data-setting]").forEach((inp) => {
    const key = inp.dataset.setting;
    if (key === "meal_per_diem_usd") {
      out.meal_per_diem_usd = out.meal_per_diem_usd || { ...state.meta.settings.meal_per_diem_usd.value };
      out.meal_per_diem_usd[inp.dataset.meal] = Number(inp.value); return;
    }
    if (inp.value === "") { if (key === "seats_per_bus_override") out[key] = null; return; }
    out[key] = Number(inp.value);
  });
  return out;
}
const requestKey = () => JSON.stringify([readRequest(), readSettings()]);
function fillForm(req) {
  const form = $("#req-form");
  form.opponent.value = req.opponent || "";
  form.date.value = req.date || "";  // never keep an old or default date the text did not state
  form.kickoff_local.value = req.kickoff_local || selectedVenue()?.default_kickoff || "";
  for (const k of ["players", "coaches", "staff", "budget_cap_usd", "lodging_cap_per_night_usd"]) form[k].value = req[k] ?? "";
  form.earliest_departure.value = req.earliest_departure || "";
  form.preferred_hotel.value = req.preferred_hotel || "";
  form.breakfast_included.checked = !!req.preferences?.breakfast_included;
  form.preferred_cuisines.value = (req.preferences?.preferred_cuisines || []).join(", ");
  updateSimulateBox(); validateForm(); checkDestination();
}

// ---------- 1 → 2: read the request ----------
$("#btn-parse").addEventListener("click", async (e) => {
  const out = $("#request-msgs"); out.innerHTML = "";
  e.target.disabled = true;
  try {
    const r = await withLoader($("#parse-loader"), PHRASES.parse, 2200, () => api("/api/parse", { text: $("#free-text").value }));
    fillForm(r.request);
    const rm = $("#review-msgs"); rm.innerHTML = "";
    msg(rm, "ok", "Filled from your text by the AI. Please check every field.");
    $("#review-sub").textContent = "Nothing is calculated until you confirm. Fix anything the AI got wrong.";
    (r.errors || []).forEach((m) => msg(rm, "error", m));
    if (r.missing.length) msg(rm, "warn", `Not stated in your text: ${r.missing.join(", ")}. These fields are marked in red below.`);
    $$("#req-form .missing").forEach((el) => el.classList.remove("missing"));
    r.missing.forEach((m) => $(`#req-form [name=${m}]`)?.classList.add("missing"));
    r.warnings.forEach((w) => msg(rm, "warn", w));
    go("review");
  } catch (err) {
    msg(out, "error", err.message);
    msg(out, "warn", "You can still plan this trip without the AI: use \"Open the form →\". Pricing and the BGSU checks never need the AI.");
  } finally { e.target.disabled = false; }
});
$("#req-form").addEventListener("input", (e) => e.target.classList?.remove("missing"));  // edited = checked by a person
$("#btn-manual").addEventListener("click", () => {
  $("#review-msgs").innerHTML = ""; $$("#req-form .missing").forEach((el) => el.classList.remove("missing"));
  $("#review-sub").textContent = "Fill in the trip. Fields in red are required. Nothing is calculated until you confirm.";
  validateForm(); go("review");
});

// ---------- 2 → 3 → 4: plan with live progress ----------
async function* streamEvents(path, body) {
  const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok || !res.body) { const d = await res.json().catch(() => ({})); throw new Error(d.error || d.detail?.[0]?.msg || `Error ${res.status}`); }
  const reader = res.body.getReader(), dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read(); if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n")) >= 0) { const line = buf.slice(0, i).trim(); buf = buf.slice(i + 1); if (line) yield JSON.parse(line); }
  }
}
$("#btn-plan").addEventListener("click", async () => {
  if (!validateForm()) return;
  if (state.plan && !state.stale && requestKey() === state.planKey) { go("compare"); return; } // nothing changed
  await runPlanning();
});
$("#btn-recalc").addEventListener("click", () => runPlanning());

async function runPlanning() {
  state.request = readRequest(); state.settings = readSettings();
  const key = requestKey();
  go("planning", false);
  $("#planning-msgs").innerHTML = "";
  $("#planning-title").textContent = "Planning your trip…";
  const ids = state.meta.live.enabled ? ["validate", "route", "hotels", "restaurants", "times", "pricing"] : ["validate", "pricing"];
  $("#plan-steps").innerHTML = ids.map((id) => `<li class="pending" id="step-${id}" style="opacity:.45"><span class="ic"></span><span class="txt"><b>${STEP_LABELS[id]}</b><small>Waiting…</small></span></li>`).join("");
  const bar = $("#plan-bar"); bar.classList.remove("failed"); bar.style.width = "4%";
  const stop = rotate($("#plan-phrase"), PHRASES.plan, 1500);
  const finished = new Set();
  let result = null;
  try {
    for await (const ev of streamEvents("/api/plan/stream", { request: state.request, settings: state.settings })) {
      await sleep(650);
      if (ev.type === "error") throw new Error(ev.error);
      if (ev.type === "result") { result = ev.data; continue; }
      const li = $(`#step-${ev.id}`); if (!li) continue;
      li.className = ev.status; li.style.opacity = 1;
      li.querySelector(".ic").textContent = ev.status === "done" ? "✓" : ev.status === "fallback" ? "!" : "";
      li.querySelector("small").textContent = ev.message;
      if (ev.status !== "running") finished.add(ev.id);
      bar.style.width = `${Math.max(4, (finished.size / ids.length) * 100)}%`;
    }
    if (!result) throw new Error("Planning did not finish. Please try again.");
    bar.style.width = "100%"; $("#planning-title").textContent = "Done! Here are your options.";
    await sleep(700);
    Object.assign(state, { plan: result, rec: null, planKey: key, stale: false });
    state.whatif = { history: [], undo: [] };
    state.visited.delete("approved");
    renderPlan(); agentGreeting(); updateUsage(); go("compare");
  } catch (err) {
    stop();
    $("#planning-title").textContent = "We couldn't plan this trip";
    $("#plan-phrase").textContent = "";
    bar.classList.add("failed"); bar.style.width = "100%";
    $$("#plan-steps li.pending, #plan-steps li.running").forEach((li) => { li.className = "skipped"; li.querySelector("small").textContent = "Stopped"; });
    msg($("#planning-msgs"), "error", err.message);
    $("#planning-msgs").insertAdjacentHTML("beforeend", `<div class="row"><button class="link" id="back-review">← Back to the details</button></div>`);
    $("#back-review").addEventListener("click", () => go("review"));
  } finally { stop(); }
}

// ---------- 4: compare ----------
function flagList(flags) {
  if (!flags.length) return "";
  return `<ul class="flags">${flags.map((f) => `<li class="${f.level}">${esc(f.message)}${f.source ? ` <a href="${esc(f.source)}" target="_blank" rel="noopener">source</a>` : ""}</li>`).join("")}</ul>`;
}
function bars(k, feasible) {
  const metrics = [
    ["Total cost", (p) => p.costs_usd.total, (v) => money(v), "low"],
    ["Rest before the game", (p) => p.metrics.rest_hours_before_game, (v) => `${v} h`, "high"],
    ["Hotel to stadium", (p) => p.metrics.hotel_minutes, (v) => (v == null ? "no hotel" : `${Math.round(v)} min`), "low"],
    ["Home by", (p) => Date.parse(p.metrics.home_iso), () => fmtTime(k.metrics.home_iso), "low"],
  ];
  return `<div class="bars">${metrics.map(([label, get, show, better]) => {
    const vals = feasible.map(get).filter((v) => v != null);
    const v = get(k);
    let pct = 0, best = false;
    if (v != null && vals.length) {
      const lo = Math.min(...vals, v), hi = Math.max(...vals, v);
      const score = hi === lo ? 1 : better === "low" ? (hi - v) / (hi - lo) : (v - lo) / (hi - lo);
      pct = 25 + score * 75; best = score === 1 && vals.length > 1;
    }
    return `<div class="m"><span>${label}</span><div class="track"><i class="${best ? "best" : ""}" style="width:${pct}%"></i></div><b>${show(v)}</b></div>`;
  }).join("")}<small class="muted">Longer bar = better for that measure.</small></div>`;
}

// Where the total comes from: bus, hotel, meals, visible without opening Details.
function costLines(k) {
  const t = k.transport, L = k.lodging, c = k.costs_usd;
  const group = k.meals.some((m) => m.type === "group");
  return `<ul class="costlines">
    <li><span>🚌 <b>${t.count} × ${esc(t.vehicle_type)}</b> · ${esc(t.vendor)} <small>(BGSU-approved)</small>${t.relief_driver_usd ? " <small>+ relief driver</small>" : ""}</span><b>${money(c.transport)}</b></li>
    <li><span>🏨 ${L ? `<b>${L.rooms.total} rooms × ${money(L.price_per_night_usd)} × ${L.nights} night${L.nights > 1 ? "s" : ""}</b> · ${esc(L.name)}` : "No hotel (same-day)"}</span><b>${money(c.lodging)}</b></li>
    <li><span>🍽 Meals · ${group ? "team dinner + per diem" : "per diem"}</span><b>${money(c.meals)}</b></li>
  </ul>`;
}
function renderPlan() {
  const p = state.plan, g = p.game;
  $("#trip-summary").innerHTML = `<b>at ${esc(g.opponent)}</b><span>${esc(g.venue)}, ${esc(g.city)} ${esc(g.state)}</span>
    <span class="tag">${fmtDate(g.date)} · kickoff ${esc(g.kickoff_local)} local</span><span class="tag">${p.travelers.total} travelers</span>
    <span class="tag">${Math.round(p.route.distance_mi)} mi · ${(p.route.drive_min / 60).toFixed(1)} h each way</span>
    <span class="tag">↩ return right after the game</span>
    ${g.simulated ? `<span class="tag sim">Simulated date (entered: ${fmtDate(g.original_date)})</span>` : ""}
    ${g.kickoff_assumed ? `<span class="tag sim">Kickoff time assumed</span>` : ""}`;
  const srcFlags = p.trip_flags.filter((f) => f.code === "DATA-SOURCE");
  $("#sources").innerHTML = srcFlags.length ? srcFlags.map((f) => `<span class="src ${f.level === "info" ? "live" : "est"}">${esc(f.message.split(":")[0])}</span>`).join("")
    : `<span class="src est">Data pack (live data off)</span>`;

  const recId = state.rec?.recommendation.recommended_option_id;
  const opts = Object.fromEntries((state.rec?.recommendation.options || []).map((o) => [o.id, o]));
  const feasible = p.packages.filter((k) => k.feasible);
  const ref = feasible.find((k) => k.id === recId) || feasible.reduce((a, b) => (a.costs_usd.total <= b.costs_usd.total ? a : b));
  const ordered = [...p.packages].sort((a, b) => (b.feasible - a.feasible) || ((b.id === recId) - (a.id === recId)) || a.id.localeCompare(b.id));

  $("#packages").innerHTML = ordered.map((k) => {
    const o = opts[k.id], L = k.lodging, isRec = recId === k.id;
    const delta = k.feasible && k.id !== ref.id ? k.costs_usd.total - ref.costs_usd.total : null;
    const head = k.feasible
      ? `<div class="badges">${isRec ? `<span class="badge rec-inline">★ AI recommends</span>` : ""}${k.badges.map((b) => `<span class="badge good">${esc(b)}</span>`).join("")}</div>`
      : `<div class="badges"><span class="badge bad">Not feasible as planned</span></div>`;
    const costOnly = !k.feasible && (k.fixes || []).length > 0 && k.fixes.every((f) => f.kind === "cost");
    const fix = !k.feasible ? `<div class="fixbox"><b>How to make it work</b><ul>${k.fixes.map((f, i) => `<li>${esc(f.label)}${f.extra_cost_usd ? ` · about +${money(f.extra_cost_usd)}` : ""}${f.note ? ` <small>(${esc(f.note)})</small>` : ""}
          ${f.change ? `<button class="mini" data-fix="${esc(k.id)}" data-i="${i}">Apply this change</button>` : ""}</li>`).join("")}</ul>
        ${k.total_with_fix_usd !== k.costs_usd.total ? `<div>Estimated total with the fix: <b>${money(k.total_with_fix_usd)}</b></div>` : ""}
        ${costOnly ? `<button class="primary withfix" data-choose="${esc(k.id)}" data-accept="1">Choose with the fix · ${money(k.total_with_fix_usd)}</button>
          <small class="muted">The rule is still met: the fix and its cost are added to this plan.</small>` : ""}</div>` : "";
    const hotel = L ? `<div class="kv"><b>Hotel:</b> ${L.url ? `<a href="${esc(L.url)}" target="_blank" rel="noopener">${esc(L.name)}</a>` : esc(L.name)} · ${Math.round(L.travel_min_to_venue)} min to the stadium · ${L.rooms.total} rooms (${L.rooms.players} players, ${L.rooms.coaches_staff} coaches/staff, ${L.rooms.drivers} driver) · ${money(L.price_per_night_usd)}/night <small>(${L.price_source === "serpapi_google_hotels" ? "live price" : esc(L.price_source)})</small></div>`
      : `<div class="kv"><b>Hotel:</b> none</div>`;
    const meals = k.meals.map((m) => `${m.meal}${m.post_game ? " (after game)" : ""}${m.type === "group" ? ` · team dinner at ${esc(m.group.name)} (${esc(m.group.cuisine)})` : ""}`).join(", ");
    const otherFlags = k.flags.filter((f) => f.level !== "block" && (f.level !== "info" || f.code.startsWith("PREF") || f.code.startsWith("CONFIRM")));
    return `<article class="pkg ${k.feasible ? "" : "infeasible"} ${isRec ? "recommended" : ""}">
      ${head}
      <h3>${esc(k.id)} · ${esc(k.name)}</h3>
      <div class="idea">${esc(k.idea)}</div>
      <div class="total"><span class="amt">${money(k.costs_usd.total)}</span> <small>estimated</small>${delta != null ? `<span class="delta ${delta > 0 ? "up" : "down"}">${delta > 0 ? "+" : "−"}${money(Math.abs(delta))} vs ${esc(ref.id)}</span>` : ""}</div>
      ${costLines(k)}
      ${!k.feasible ? `<p class="why">${esc(k.flags.filter((f) => f.level === "block").map((f) => f.message).join(" "))}</p>${fix}` : bars(k, feasible)}
      ${o ? `<div class="proscons"><div class="pros"><h4>AI · pros</h4><ul>${o.pros.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div><div class="cons"><h4>AI · cons</h4><ul>${o.cons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div></div>` : ""}
      <details class="more"><summary>Details</summary>
        <div class="breakdown"><span>Transport</span><span>${money(k.costs_usd.transport)}</span><span>Lodging</span><span>${money(k.costs_usd.lodging)}</span><span>Meals</span><span>${money(k.costs_usd.meals)}</span></div>
        <div class="kv"><b>Leave:</b> ${esc(k.timeline.depart_home)}</div>
        <div class="kv"><b>Arrive:</b> ${esc(k.timeline.arrive_city)} · <b>Home:</b> ${esc(k.timeline.return_home)}</div>
        <div class="kv"><b>Bus:</b> ${k.transport.count} × ${esc(k.transport.vendor)} ${esc(k.transport.vehicle_type)} (${k.transport.seats_per_bus} usable seats${k.transport.restroom ? ", restroom" : ", no restroom"})</div>
        ${hotel}<div class="kv"><b>Meals:</b> ${meals || "none"}</div>${flagList(otherFlags)}
      </details>
      ${k.feasible ? `<button class="${isRec ? "primary" : ""}" data-choose="${esc(k.id)}">Choose this plan</button>` : ""}
    </article>`;
  }).join("");
  $("#ruled-out").innerHTML = p.ruled_out.length ? `<p class="muted">Ruled out: ${p.ruled_out.map((r) => `<b>${esc(r.name)}</b> (${esc(r.reasons.join(" "))})`).join("; ")}</p>` : "";
  renderCompared(p.compared);
  $$("[data-hotel]").forEach((b) => b.addEventListener("click", () =>
    applyChanges(`Use ${b.dataset.hotel} for the overnight packages`, [{ field: "preferred_hotel", op: "set", value: b.dataset.hotel }])));
  $("#hotel-auto")?.addEventListener("click", () =>
    applyChanges("Go back to the automatic hotel choice", [{ field: "preferred_hotel", op: "clear", value: "" }]));
  $("#trip-flags").innerHTML = flagList(p.trip_flags) + `<p class="muted">${esc(p.disclaimer)}</p>`;
  $$("[data-choose]").forEach((b) => b.addEventListener("click", () => choose(b.dataset.choose, b, !!b.dataset.accept)));
  $$("[data-fix]").forEach((b) => b.addEventListener("click", () => {
    const f = state.plan.packages.find((x) => x.id === b.dataset.fix).fixes[+b.dataset.i];
    applyChanges(f.label, [f.change]);
  }));
}

function renderCompared(c) {
  const overnight = state.plan.packages.some((p) => p.lodging);
  const picked = (state.request?.preferred_hotel || "").toLowerCase();
  const live = (s) => (s === "serpapi_google_hotels" ? `<span class="src live mini">live</span>` : `<span class="src est mini">estimate</span>`);
  const hotels = c.hotels.map((h) => `<tr class="${h.within_limit ? "" : "dim"}"><td>${h.url ? `<a href="${esc(h.url)}" target="_blank" rel="noopener">${esc(h.name)}</a>` : esc(h.name)}</td>
    <td>${money(h.price_per_night_usd)}</td><td>${h.travel_min_to_venue != null ? Math.round(h.travel_min_to_venue) + " min" : "–"}</td>
    <td>${h.breakfast ? "yes" : "–"}</td><td>${live(h.source)}</td><td>${h.chosen_by.length ? `<b>${h.chosen_by.join(", ")}</b>` : h.within_limit ? "" : "too far / over cap"}</td>
    <td>${overnight ? (picked && picked === h.name.toLowerCase() ? `<span class="badge good">your pick</span>` : `<button class="mini" data-hotel="${esc(h.name)}">Use this hotel</button>`) : ""}</td></tr>`).join("");
  const rests = c.restaurants.map((r) => `<tr class="${r.excluded ? "dim" : ""}"><td>${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.name)}</a>` : esc(r.name)}</td>
    <td>${esc(r.cuisine)}</td><td>~${money(r.price_per_person_usd)}</td><td>${r.travel_min != null ? Math.round(r.travel_min) + " min" : "–"}</td>
    <td>${r.chosen_by.length ? `<b>team dinner (${r.chosen_by.join(", ")})</b>` : esc(r.excluded)}</td></tr>`).join("");
  $("#compared").innerHTML = `<h4>Hotels (${c.hotels.length})</h4><table class="cmp"><tr><th>Hotel</th><th>Per night</th><th>To stadium</th><th>Breakfast</th><th>Price</th><th>Used by</th><th></th></tr>${hotels}</table>
    ${picked ? `<p class="muted">Packages B and C use your hotel pick. <button class="link" id="hotel-auto">Back to the automatic choice</button></p>` : ""}
    <h4>Restaurants (${c.restaurants.length})</h4><table class="cmp"><tr><th>Restaurant</th><th>Cuisine</th><th>Per person</th><th>Drive</th><th>Use</th></tr>${rests}</table>
    <p class="muted">Restaurant prices per person come from Google's price range when it shows one, otherwise an estimate by type. Hotel prices marked live are public Google Hotels rates for the night before the game, not group quotes.</p>`;
}

function recBubble(r) {
  const rec = r.recommendation;
  const b = bubble("ai", `<div class="headline">★ ${esc(rec.headline)}</div>
    ${rec.watch_outs.length ? `<div class="muted">Check before booking:</div><ul>${rec.watch_outs.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
    <div class="muted">The cards now show my pros and cons. You decide: choose any feasible package.</div>`);
  (r.warnings || []).forEach((w) => b.insertAdjacentHTML("beforeend", `<div class="msg warn">${esc(w)}</div>`));
}
async function askRecommend(label, priorities = "") {
  await agentTurn(label, PHRASES.rec, async () => {
    const r = await api("/api/recommend", { request: state.request, settings: state.settings, priorities });
    state.plan = r.plan; state.rec = r;
    renderPlan(); recBubble(r);
    state.whatif.history.push({ role: "user", text: label }, { role: "assistant", text: r.recommendation.headline });
  });
}
function agentGreeting() {
  $("#whatif-log").innerHTML = "";
  bubble("ai", `Hi! I've read the ${state.plan.packages.length} packages. Ask me to <b>recommend one</b>, ask a question, or try a change like <i>"what if 3 players stay home?"</i>. I never set prices: the planner recalculates every number.`);
}

// ---------- 4b: what-if chat (Level 2) ----------
const WHATIF_CHIPS = ["What if 3 players stay home?", "What if we put 4 players per room?",
  "What if we can't leave before 6 PM?", "Which option gives the team the most rest?"];
state.whatif = { history: [], undo: [] };
$("#whatif-chips").innerHTML = `<button type="button" class="chip star" data-rec>★ Recommend a package</button>`
  + WHATIF_CHIPS.map((c) => `<button type="button" class="chip" data-ask="${esc(c)}">${esc(c)}</button>`).join("");
$("[data-rec]").addEventListener("click", () => askRecommend("Which package do you recommend?"));
$$("[data-ask]").forEach((b) => b.addEventListener("click", () => askWhatIf(b.dataset.ask)));
$("#agent-fab").addEventListener("click", () => { $("#agent").classList.add("open"); $("#whatif-input").focus(); });
$("#agent-close").addEventListener("click", () => $("#agent").classList.remove("open"));
$("#whatif-form").addEventListener("submit", (e) => { e.preventDefault(); const v = $("#whatif-input").value.trim(); if (v) askWhatIf(v); });

function bubble(who, html, cls = "") {
  const log = $("#whatif-log");
  log.insertAdjacentHTML("beforeend", `<div class="bubble ${who} ${cls}">${html}</div>`);
  const el = log.lastElementChild; log.scrollTo({ top: log.scrollHeight, behavior: "smooth" });
  return el;
}
function setSettingsInputs(settings) {
  const defaults = state.meta.settings;
  $$("[data-setting]").forEach((inp) => {
    const key = inp.dataset.setting;
    if (key === "meal_per_diem_usd") { inp.value = (settings.meal_per_diem_usd || defaults.meal_per_diem_usd.value)[inp.dataset.meal]; return; }
    const v = key in settings ? settings[key] : defaults[key]?.value;
    inp.value = v ?? "";
  });
}
function adoptPlan(req, settings, plan, rec) {
  Object.assign(state, { request: req, settings, plan, rec });
  fillForm(req); setSettingsInputs(settings);
  state.planKey = requestKey(); state.stale = false;
  state.visited.delete("approved");
  renderPlan();
}
function diffTable(rows) {
  const cell = (v, st) => (st === "ok" ? money(v) : `<span class="stx">${esc(st)}</span>`);
  return `<table class="cmp diff"><tr><th>Package</th><th>Before</th><th>After</th><th>Change</th></tr>${rows.map((r) => {
    const ch = r.status_before === r.status_after && r.status_after !== "ok" ? ""
      : r.delta != null && r.status_before === r.status_after ? (r.delta === 0 ? "same" : `${r.delta > 0 ? "+" : "−"}${money(Math.abs(r.delta))}`)
      : r.status_before !== r.status_after ? `now ${esc(r.status_after)}` : "";
    const cls = r.delta < 0 ? "down" : r.delta > 0 ? "up" : "";
    return `<tr><td><b>${esc(r.id)}</b> · ${esc(r.name)}</td><td>${cell(r.before, r.status_before)}</td><td>${cell(r.after, r.status_after)}</td><td class="${cls}">${ch}</td></tr>`;
  }).join("")}</table>`;
}
async function updateUsage() {
  try {
    const u = await api("/api/usage"), t = u.total;
    if (!t.calls) { $("#usage").textContent = ""; return; }
    const parts = Object.entries(u.by_feature).map(([f, x]) => `${f}: ${x.calls} call${x.calls > 1 ? "s" : ""}, ${(x.input_tokens + x.output_tokens).toLocaleString()} tokens`);
    $("#usage").innerHTML = `AI use since start: <b>${(t.input_tokens + t.output_tokens).toLocaleString()} tokens</b> in ${t.calls} calls`;
    $("#usage").title = parts.join("\n");
  } catch (e) { /* usage is informative only */ }
}
async function agentTurn(text, phrases, work) {
  const input = $("#whatif-input"), send = $("#whatif-send"), chips = $$("#whatif-chips .chip");
  input.value = ""; input.disabled = send.disabled = true; chips.forEach((b) => (b.disabled = true));
  bubble("me", esc(text));
  const wait = bubble("ai", `<span class="typing"><i></i><i></i><i></i></span> <span class="muted" id="whatif-phrase"></span>`);
  const stop = rotate($("#whatif-phrase"), phrases, 1400);
  try { await work(() => { stop(); wait.remove(); }); }
  catch (err) { bubble("ai", esc(err.message), "err"); }
  finally { stop(); wait.remove(); input.disabled = send.disabled = false; chips.forEach((b) => (b.disabled = false)); input.focus(); updateUsage(); }
}
const WHATIF_PHRASES = ["Reading your message…", "Checking it against the rules…", "Recalculating the packages…", "Comparing before and after…"];
async function askWhatIf(text) {
  const prevRecId = state.rec?.recommendation.recommended_option_id || null;
  await agentTurn(text, WHATIF_PHRASES, async (done) => {
    const r = await api("/api/whatif", { request: state.request, settings: state.settings, message: text,
                                         history: state.whatif.history, recommend: !!state.rec });
    done();
    state.whatif.history.push({ role: "user", text }, { role: "assistant", text: r.reply });
    state.whatif.history = state.whatif.history.slice(-12);
    if (r.intent === "recommend" && r.recommendation) {
      state.rec = r.recommendation; renderPlan(); recBubble(r.recommendation); return;
    }
    if (!r.changed) {
      const b = bubble("ai", esc(r.reply), r.error ? "err" : "");
      (r.warnings || []).forEach((w) => b.insertAdjacentHTML("beforeend", `<div class="msg warn">${esc(w)}</div>`));
      if (r.intent === "new_trip") {
        b.insertAdjacentHTML("beforeend", `<div><button class="link" data-go="review">← Change the request</button></div>`);
        b.querySelector("[data-go]").addEventListener("click", () => go("review"));
      }
      return;
    }
    showChange(r, prevRecId);
  });
}
// One-click changes from the page (fix buttons, "Use this hotel"): code applies them, the agent shows the diff.
async function applyChanges(label, changes) {
  $("#agent").classList.add("open");
  const prevRecId = state.rec?.recommendation.recommended_option_id || null;
  await agentTurn(label, WHATIF_PHRASES, async (done) => {
    const r = await api("/api/whatif/apply", { request: state.request, settings: state.settings, changes, recommend: !!state.rec });
    done();
    state.whatif.history.push({ role: "user", text: label }, { role: "assistant", text: r.reply });
    if (!r.changed) { bubble("ai", esc(r.reply), r.error ? "err" : ""); return; }
    showChange(r, prevRecId);
  });
}
function showChange(r, prevRecId) {
    state.whatif.undo.push({ request: state.request, settings: state.settings, plan: state.plan, rec: state.rec });
    $$("#whatif-log [data-undo]").forEach((x) => x.remove());  // only the newest change shows Undo
    adoptPlan(r.request, r.settings, r.plan, r.recommendation);
    const newRecId = r.recommendation?.recommendation.recommended_option_id || null;
    const recNote = prevRecId && newRecId ? (prevRecId === newRecId ? `<div class="muted">My pick is still <b>${esc(newRecId)}</b>.</div>`
      : `<div class="pickchange">My pick changed: <b>${esc(prevRecId)}</b> → <b>${esc(newRecId)}</b></div>`) : "";
    const b = bubble("ai", `${esc(r.reply)}${diffTable(r.diff)}${recNote}
      <div class="row tight"><button class="link" data-undo>↶ Undo</button><small class="muted">Review form updated too.</small></div>`);
    (r.warnings || []).forEach((w) => b.insertAdjacentHTML("beforeend", `<div class="msg warn">${esc(w)}</div>`));
    b.querySelector("[data-undo]").addEventListener("click", (e) => undoWhatIf(e.target));
}
function undoWhatIf(btn) {
  const prev = state.whatif.undo.pop();
  if (!prev) return;
  adoptPlan(prev.request, prev.settings, prev.plan, prev.rec);
  $$("#whatif-log [data-undo]").forEach((b) => b.remove());  // only the latest change can be undone, one step at a time
  bubble("ai", "Undone. The packages are back to how they were before that change.");
  state.whatif.history.push({ role: "assistant", text: "The user undid the last change." });
  if (state.whatif.undo.length) {
    const last = bubble("ai", `<button class="link" data-undo>↶ Undo the change before that too</button>`);
    last.querySelector("[data-undo]").addEventListener("click", (e) => undoWhatIf(e.target));
  }
}

// ---------- 5: trip plan (nothing is booked) ----------
async function choose(id, btn, acceptFix = false) {
  btn.disabled = true;
  try {
    const r = await withLoader($("#busy"), PHRASES.choose, 1800, () => api("/api/approve", {
      request: state.request, settings: state.settings, package_id: id, accept_fix: acceptFix,
      recommended_id: state.rec?.recommendation.recommended_option_id || null }));
    state.chosen = r; state.acceptFix = acceptFix; state.savedActual = null;
    renderTripPlan(r);
    go("approved");
    streamMemo(id);
  } catch (err) { bubble("ai", esc(err.message), "err"); $("#agent").classList.add("open"); } finally { btn.disabled = false; }
}

// Editable email draft: the person reviews and edits it, then sends it from their own email app.
function openEmail(d) {
  $("#email-to").value = d.to || ""; $("#email-subject").value = d.subject; $("#email-body").value = d.body;
  $("#email-note").textContent = `Edit anything you like. Nothing is sent until you send it from your email app. ${d.note || ""}`;
  $("#email-copied").textContent = "";
  $("#email-modal").classList.remove("hidden");
  const body = $("#email-body"); body.focus(); body.setSelectionRange(0, 0); body.scrollTop = 0;
}
$("#email-close").addEventListener("click", () => $("#email-modal").classList.add("hidden"));
$("#email-modal").addEventListener("click", (e) => { if (e.target.id === "email-modal") $("#email-modal").classList.add("hidden"); });
$("#email-open").addEventListener("click", () => {
  const q = `subject=${encodeURIComponent($("#email-subject").value)}&body=${encodeURIComponent($("#email-body").value)}`;
  window.location.href = `mailto:${encodeURIComponent($("#email-to").value.trim())}?${q}`;
});
$("#email-copy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(`Subject: ${$("#email-subject").value}\n\n${$("#email-body").value}`); $("#email-copied").textContent = "Copied."; }
  catch (e) { $("#email-copied").textContent = "Copy failed; select the text and copy it."; }
});
// ---------- Trips: saved plans, season budget, budget vs actual ----------
$("#btn-trips").addEventListener("click", openTrips);
$("#btn-new-trip").addEventListener("click", () => { $("#free-text").value = ""; go("request"); });
async function openTrips() {
  try { renderTrips(await api("/api/trips")); go("trips"); } catch (e) { alert(e.message); }
}
function renderTrips(ov) {
  const t = ov.totals, b = ov.season_budget_usd;
  const pct = b ? Math.min(100, Math.round((t.expected / b) * 100)) : 0;
  $("#season").innerHTML = `<div class="season">
      <label>Season travel budget (USD) <input id="season-budget" type="number" min="0" step="500" value="${b ?? ""}" placeholder="e.g. 60000"></label>
      <button id="btn-budget" type="button">Save budget</button>
      <div class="kpis"><div><small>Trips</small><b>${t.count}</b></div><div><small>Planned (estimates)</small><b>${money(t.planned)}</b></div>
        <div><small>Actual entered</small><b>${money(t.actual_entered)}</b></div>
        <div><small>Remaining</small><b class="${t.remaining != null && t.remaining < 0 ? "neg" : ""}">${t.remaining != null ? money(t.remaining) : "set a budget"}</b></div></div>
    </div>
    ${b ? `<div class="budgetbar"><i class="${t.expected > b ? "over" : ""}" style="width:${pct}%"></i></div>
      <small class="muted">${pct}% of the season budget used (actual cost where entered, otherwise the estimate).</small>` : ""}`;
  $("#btn-budget").addEventListener("click", async () => {
    const v = $("#season-budget").value; renderTrips(await api("/api/trips-budget", { season_budget_usd: v ? Number(v) : null, _method: "PUT" }));
  });
  if (!ov.trips.length) { $("#trip-list").innerHTML = `<div class="card muted">No trips yet. Plan one and press "Choose this plan" to save it here.</div>`; return; }
  const months = {};
  ov.trips.forEach((x) => { (months[x.game.date.slice(0, 7)] ||= []).push(x); });
  $("#trip-list").innerHTML = Object.entries(months).map(([m, list]) => `<div class="month"><h3>${new Date(m + "-15T12:00:00").toLocaleDateString("en-US", { month: "long", year: "numeric" })}</h3>
    ${list.map((x) => `<div class="tripcard"><div class="tdate"><b>${new Date(x.game.date + "T12:00:00").getDate()}</b><small>${new Date(x.game.date + "T12:00:00").toLocaleDateString("en-US", { weekday: "short" })}</small></div>
      <div class="tmain"><b>at ${esc(x.game.opponent)}</b> <span class="muted">· ${esc(x.game.venue)}, ${esc(x.game.city)} ${esc(x.game.state)} · kickoff ${esc(x.game.kickoff_local)}</span>
        <div class="muted">Package ${esc(x.package_id)} · ${esc(x.package_name)} · <span class="badge">${esc(x.status)}</span></div></div>
      <div class="tmoney"><div>Estimate <b>${money(x.estimate.total)}</b></div>
        ${x.actual ? `<div>Actual <b>${money(x.actual.total)}</b> <span class="${x.variance.total > 0 ? "up" : "down"}">${x.variance.total > 0 ? "+" : "−"}${money(Math.abs(x.variance.total))}</span></div>` : `<div class="muted">No actual cost yet</div>`}</div>
      <div class="tact"><button class="primary" data-trip="${esc(x.id)}">Open</button><button class="link" data-del="${esc(x.id)}">Remove</button></div></div>`).join("")}</div>`).join("");
  $$("[data-trip]").forEach((btn) => btn.addEventListener("click", () => openSavedTrip(btn.dataset.trip)));
  $$("[data-del]").forEach((btn) => btn.addEventListener("click", async () => {
    if (!confirm("Remove this trip from the list? Nothing was booked, so nothing else changes.")) return;
    await api(`/api/trips/${btn.dataset.del}`, { _method: "DELETE" }); renderTrips(await api("/api/trips"));
  }));
}
async function openSavedTrip(id) {
  const t = await withLoader($("#busy"), ["Opening the saved trip…", "Drawing the map…"], 900, () => api(`/api/trips/${id}`));
  Object.assign(state, { request: t.request, settings: t.settings, acceptFix: t.accept_fix, savedActual: t.actual });
  state.chosen = { ...t.record, trip_id: t.id, travelers: t.travelers };
  renderTripPlan(state.chosen);
  state.visited.add("approved"); go("approved");
  if (t.memo) { state.memoText = t.memo; $("#memo").innerHTML = mdToHtml(t.memo); checkMemo(t.record.package.id, t.memo); }
  else streamMemo(t.record.package.id);
}
function actualCard(est) {
  const rows = [["transport", "🚌 Bus"], ["lodging", "🏨 Hotel"], ["meals", "🍽 Meals"]];
  return `<div class="card actual"><h3>After the trip: actual costs</h3>
    <p class="muted">Enter what was really paid (invoices, PCard statement). The app compares it with the estimate.</p>
    <table class="cmp actual-t"><tr><th>Category</th><th>Estimate</th><th>Actual (USD)</th><th>Difference</th></tr>
      ${rows.map(([k, label]) => `<tr><td>${label}</td><td>${money(est[k])}</td><td><input type="number" min="0" step="1" data-act="${k}"></td><td data-diff="${k}">–</td></tr>`).join("")}
      <tr class="tot"><td><b>Total</b></td><td><b>${money(est.total)}</b></td><td data-acttot>–</td><td data-diff="total">–</td></tr></table>
    <div class="row tight"><button class="primary" id="btn-actual" type="button">Save actual costs</button><span class="muted" id="actual-msg"></span></div></div>`;
}
function bindActual(tid, est, saved) {
  const show = (act, variance) => {
    $$("[data-act]").forEach((i) => { if (act) i.value = act[i.dataset.act]; });
    ["transport", "lodging", "meals", "total"].forEach((k) => {
      const cell = $(`[data-diff=${k}]`), v = variance?.[k];
      cell.className = v > 0 ? "up" : v < 0 ? "down" : "";
      cell.textContent = v == null ? "–" : v === 0 ? "on estimate" : `${v > 0 ? "+" : "−"}${money(Math.abs(v))} ${v > 0 ? "over" : "under"}`;
    });
    $("[data-acttot]").innerHTML = act ? `<b>${money(act.total)}</b>` : "–";
  };
  if (saved) show(saved, Object.fromEntries(["transport", "lodging", "meals", "total"].map((k) => [k, Math.round(saved[k] - est[k])])));
  $("#btn-actual").addEventListener("click", async () => {
    const body = { _method: "PUT" };
    for (const i of $$("[data-act]")) {
      if (i.value === "") { $("#actual-msg").textContent = "Fill all three amounts (0 is fine)."; return; }
      body[i.dataset.act] = Number(i.value);
    }
    try {
      const r = await api(`/api/trips/${tid}/actual`, body);
      show(r.actual, r.variance); state.savedActual = r.actual;
      $("#actual-msg").textContent = `Saved. ${r.variance.total > 0 ? `${money(r.variance.total)} over` : r.variance.total < 0 ? `${money(-r.variance.total)} under` : "Exactly on"} the estimate.`;
    } catch (e) { $("#actual-msg").textContent = e.message; }
  });
}
function roomingCard(rooms) {
  if (!rooms || !rooms.length) return "";
  const kinds = { players: "Players", "coaches/staff": "Coaches & staff", driver: "Driver" };
  return `<div class="card rooming"><div class="memo-head"><h3>Rooming list <small class="muted">(${rooms.length} rooms)</small></h3>
      <button id="btn-rooming-csv">Download CSV for the hotel</button></div>
    <p class="muted">Assigned by the app: players by position, a senior with a freshman where possible; coaches and staff separate; one room per driver. Room counts match the cost estimate. Synthetic roster.</p>
    <div class="rooms">${rooms.map((x) => `<div class="room ${x.kind === "players" ? "" : "staff"}"><b>Room ${x.room}</b><small>${kinds[x.kind] || esc(x.kind)}</small>
      <ul>${x.occupants.map((o) => `<li>${esc(o)}</li>`).join("")}</ul></div>`).join("")}</div></div>`;
}
function downloadRoomingCsv(r) {
  const q = (v) => `"${String(v).replace(/"/g, '""')}"`;
  const lines = [["Room", "Type", "Guest"].join(",")];
  r.rooming.forEach((x) => x.occupants.forEach((o) => lines.push([x.room, q(x.kind), q(o)].join(","))));
  const blob = new Blob([lines.join("\r\n")], { type: "text/csv" });
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
  a.download = `rooming-${r.game.opponent.toLowerCase().replace(/\W+/g, "-")}-${r.game.date}.csv`; a.click();
}
function gmaps(lat, lon) { return `https://www.google.com/maps/search/?api=1&query=${lat},${lon}`; }
function gdir(from, to) { return `https://www.google.com/maps/dir/?api=1&origin=${encodeURIComponent(from)}&destination=${encodeURIComponent(to)}&travelmode=driving`; }

function renderTripPlan(r) {
  const TRV = r.travelers || state.plan.travelers;
  const k = r.package, g = r.game, T = k.timeline, I = T.iso, L = k.lodging, R = k.group_restaurant, V = r.venue_coords;
  const cap = (w) => w[0].toUpperCase() + w.slice(1);
  const steps = [
    [I.depart_home, 0, T.depart_home, `Bus leaves BGSU (${k.transport.count} × ${k.transport.vendor})`],
    [I.arrive_city, 1, T.arrive_city, `Arrive in ${g.city}` + (L ? ` · check in at ${L.name} (${L.rooms.total} rooms)` : "")],
    ...k.meals.map((m) => [m.time_iso, 2, m.time, m.type === "group" ? `Team dinner at ${m.group.name}` : `${cap(m.meal)} (per diem)${m.post_game ? " after the game, to go" : m.on_road ? " on the road" : ""}`]),
    [I.kickoff, 3, T.kickoff, `Kickoff at ${g.venue}`], [I.leave_after_game, 4, T.leave_after_game, "Bus leaves for Bowling Green"],
    [I.return_home, 5, T.return_home, "Back at BGSU"],
  ].sort((a, b) => (Date.parse(a[0]) - Date.parse(b[0])) || (a[1] - b[1]));
  state.itinerary = steps;
  const venueQ = `${g.venue}, ${g.city}, ${g.state}`;
  const n = TRV.total;
  state.drafts = {
    bus: { to: "", subject: `Charter quote request - BGSU men's soccer at ${g.opponent}, ${fmtDate(g.date)}`,
      note: `${k.transport.vendor} is on BGSU's contracted charter supplier list. Their email is on the BGSU Purchasing page.`,
      body: `Hello,\n\nBGSU Athletics would like a quote for a charter trip:\n\n- Group: ${n} travelers (${TRV.players} players, ${TRV.coaches} coaches, ${TRV.staff} staff) plus team equipment\n- Vehicle: ${k.transport.count} x ${k.transport.vehicle_type}${k.transport.relief_driver_usd ? " with a relief driver (long trip)" : ""}\n- From: BGSU, Bowling Green, OH\n- To: ${venueQ}\n- Depart: ${T.depart_home}\n- Return: leave ${T.leave_after_game}, back about ${T.return_home}\n${L ? `- Overnight: ${L.nights} night(s) at ${L.name}; please include the driver's room and meals\n` : ""}\nPlease send the total price, what is included, and the payment terms. We pay with a BGSU purchasing card.\n\nThank you,\nBGSU Athletics` },
    ...(L ? { hotel: { to: "", subject: `Group rate request - ${L.rooms.total} rooms, ${T.arrive_city.split(",").slice(0, 2).join(",")}`,
      note: "Hotel group sales emails are usually on the hotel's website (\"Groups\" or \"Meetings\").",
      body: `Hello,\n\nBGSU Athletics (men's soccer) is looking for a group rate:\n\n- Check-in: ${T.arrive_city}\n- Nights: ${L.nights}\n- Rooms: ${L.rooms.total} (${L.rooms.players} for players, ${L.rooms.coaches_staff} for coaches and staff, ${L.rooms.drivers} for the bus driver)\n- Group: ${n} travelers; game at ${venueQ}\n${L.breakfast_included ? "- Breakfast included, please confirm\n" : ""}\nWe found a public rate of about $${Math.round(L.price_per_night_usd)} per night. Could you offer a group rate, and send the cancellation policy? We can send a rooming list.\n\nThank you,\nBGSU Athletics` } } : {}),
  };
  const todo = [
    [`Request a firm quote from ${k.transport.vendor} (BGSU-approved charter vendor)`, "email:bus", "Draft email"],
    ...(L ? [[`Ask ${L.name} for a group rate for ${L.rooms.total} rooms`, "email:hotel", "Draft email"]] : []),
    ...(R ? [[`Confirm a table for ${TRV.total} at ${R.name}`, R.url || "#", "Map / info"]] : []),
    ["Register the trip under the BGSU Student Travel Policy", "https://www.bgsu.edu/dean-of-students/student-travel-policy", "BGSU policy"],
    ["Pay with the BGSU purchasing card (PCard) and keep dated quotes", "https://www.bgsu.edu/policies/finance-administration/3341-6-38.html", "Purchasing policy"],
  ];
  $("#approved").innerHTML = `
    <div class="notbooked">Plan selected · <b>nothing has been booked yet</b>. Use the steps below to request quotes and approval.
      ${r.trip_id ? `<span class="saved">✓ Saved to <button class="link" data-open-trips>Trips</button></span>` : ""}</div>
    <div class="plan-head"><div><h2>${esc(k.id)} · ${esc(k.name)} — at ${esc(g.opponent)}, ${fmtDate(g.date)}</h2>
      <p class="muted">${money(k.costs_usd.total)} estimated · ${TRV.total} travelers · ${r.followed_ai === false ? "you chose a different package than the AI" : r.followed_ai ? "matches the AI recommendation" : "no AI recommendation requested"}${g.simulated ? " · simulated date" : ""}</p></div>
      <div class="plan-actions"><button id="btn-ics">Add to calendar (.ics)</button><button id="btn-print">Print / PDF</button></div></div>
    <div class="plan-grid">
      <div class="card"><h3>Where</h3><div id="map" class="map"></div>
        <div class="links">${V ? `<a target="_blank" rel="noopener" href="${gdir("Bowling Green State University, Bowling Green, OH", venueQ)}">Route BGSU → stadium</a>` : ""}
        ${L && L.lat ? `<a target="_blank" rel="noopener" href="${gdir(`${L.lat},${L.lon}`, venueQ)}">Hotel → stadium</a>` : ""}
        ${V ? `<a target="_blank" rel="noopener" href="${gmaps(V.lat, V.lon)}">Stadium on Google Maps</a>` : ""}</div></div>
      <div class="card"><h3>Itinerary</h3><ul class="timeline">${steps.map(([, , t, d]) => `<li>${esc(d)}<small>${esc(t)}</small></li>`).join("")}</ul></div>
    </div>
    ${roomingCard(r.rooming)}
    <div class="card"><h3>Next steps</h3><ul class="todo">${todo.map(([t, href, label], i) => `<li><label class="check"><input type="checkbox" id="todo-${i}"> ${esc(t)}</label>${href.startsWith("email:") ? `<button class="btnlink" data-email="${href.slice(6)}">${esc(label)}</button>` : href && href !== "#" ? `<a class="btnlink" target="_blank" rel="noopener" href="${esc(href)}">${esc(label)}</a>` : ""}</li>`).join("")}</ul></div>
    ${r.trip_id ? actualCard(r.package.costs_usd) : ""}
    <div class="card memo"><div class="memo-head"><h3>Memo for the approver</h3><button id="btn-copy">Copy</button></div>
      <div id="memo" class="memo-body"><span class="muted">Writing the memo…</span></div></div>
    <p class="muted">${esc(r.disclaimer)}</p>
    <div class="row no-print"><button class="link" data-back="compare">← Back to the packages</button><button class="primary" id="btn-new">Plan another trip</button></div>`;
  $("[data-back]").addEventListener("click", () => go("compare"));
  $("#btn-new").addEventListener("click", () => { $("#free-text").value = ""; state.visited = new Set(["request"]); go("request"); });
  $("#btn-print").addEventListener("click", () => window.print());
  $("#btn-ics").addEventListener("click", downloadIcs);
  $$("[data-email]").forEach((b) => b.addEventListener("click", () => openEmail(state.drafts[b.dataset.email])));
  $("#btn-rooming-csv")?.addEventListener("click", () => downloadRoomingCsv(r));
  $$("[data-open-trips]").forEach((b) => b.addEventListener("click", openTrips));
  if (r.trip_id) bindActual(r.trip_id, r.package.costs_usd, state.savedActual || null);
  $("#btn-copy").addEventListener("click", () => navigator.clipboard?.writeText(state.memoText || ""));
  state.mapArgs = [V, L, R, g];
}

function drawMap(V, L, R, g) {
  const el = $("#map");
  if (!window.L || !V) { el.innerHTML = `<p class="muted">Map unavailable (no coordinates or no internet).</p>`; el.classList.add("nomap"); return; }
  if (state.map) { try { state.map.remove(); } catch (e) { /* container already replaced */ } state.map = null; }
  const m = window.L.map(el, { scrollWheelZoom: false });
  window.L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "© OpenStreetMap contributors" }).addTo(m);
  const pts = [];
  const add = (lat, lon, label, color) => {
    if (lat == null || lon == null) return;
    window.L.circleMarker([lat, lon], { radius: 9, color, fillColor: color, fillOpacity: 0.85, weight: 2 }).addTo(m).bindTooltip(label, { permanent: true, direction: "top", offset: [0, -8] });
    pts.push([lat, lon]);
  };
  add(V.lat, V.lon, `⚽ ${g.venue}`, "#fe5000");
  if (L) add(L.lat, L.lon, `🏨 ${L.name}`, "#4f2c1d");
  if (R) add(R.lat, R.lon, `🍽 ${R.name}`, "#2f5f8a");
  if (pts.length > 1) m.fitBounds(pts, { padding: [40, 40] }); else m.setView(pts[0], 14);
  state.map = m;
}

function downloadIcs() {
  const k = state.chosen.package, g = state.chosen.game;
  const utc = (iso) => new Date(iso).toISOString().replace(/[-:]/g, "").replace(/\.\d{3}/, "");
  const ev = (start, mins, title) => `BEGIN:VEVENT\r\nUID:${utc(start)}-${Math.random().toString(36).slice(2)}@falconaway\r\nDTSTAMP:${utc(new Date().toISOString())}\r\nDTSTART:${utc(start)}\r\nDTEND:${utc(new Date(Date.parse(start) + mins * 60000).toISOString())}\r\nSUMMARY:${title}\r\nEND:VEVENT\r\n`;
  const I = k.timeline.iso;
  let body = ev(I.depart_home, 30, `Bus leaves BGSU for ${g.city}`) + ev(I.kickoff, 120, `Kickoff at ${g.venue}`) + ev(I.leave_after_game, 30, "Bus leaves for Bowling Green");
  k.meals.filter((m) => m.type === "group").forEach((m) => { body += ev(m.time_iso, 90, `Team dinner at ${m.group.name}`); });
  const blob = new Blob([`BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//FalconAway//EN\r\n${body}END:VCALENDAR\r\n`], { type: "text/calendar" });
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = `falconaway-${g.opponent.toLowerCase()}-${g.date}.ics`; a.click();
}

function mdToHtml(md) {
  const lines = esc(md).split("\n"); let html = "", inList = false;
  for (const raw of lines) {
    const line = raw.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
    if (/^#{1,6}\s/.test(line)) { if (inList) { html += "</ul>"; inList = false; } html += `<h4>${line.replace(/^#{1,6}\s/, "")}</h4>`; }
    else if (/^\s*[-*]\s/.test(line)) { if (!inList) { html += "<ul>"; inList = true; } html += `<li>${line.replace(/^\s*[-*]\s/, "")}</li>`; }
    else if (line.trim() === "") { if (inList) { html += "</ul>"; inList = false; } }
    else { if (inList) { html += "</ul>"; inList = false; } html += `<p>${line}</p>`; }
  }
  return html + (inList ? "</ul>" : "");
}
async function streamMemo(id) {
  const box = $("#memo"); state.memoText = "";
  try {
    const res = await fetch("/api/memo", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request: state.request, settings: state.settings, package_id: id, accept_fix: !!state.acceptFix }) });
    if (!res.ok) { const d = await res.json().catch(() => ({})); throw new Error(d.error || `Error ${res.status}`); }
    const reader = res.body.getReader(), dec = new TextDecoder();
    for (;;) {
      const { value, done } = await reader.read(); if (done) break;
      state.memoText += dec.decode(value, { stream: true });
      const [text, err] = state.memoText.split("[[ERROR]]");
      box.innerHTML = mdToHtml(text) + (err ? `<div class="msg error">${esc(err.trim())}</div>` : `<span class="caret"></span>`);
    }
    box.querySelector(".caret")?.remove();
    if (!state.memoText.includes("[[ERROR]]")) {
      await checkMemo(id, state.memoText);
      if (state.chosen?.trip_id) api(`/api/trips/${state.chosen.trip_id}/memo`, { text: state.memoText, _method: "PUT" }).catch(() => {});
    }
  } catch (err) { box.innerHTML = `<div class="msg error">${esc(err.message)}</div>`; }
}
// Fact guard: every $, time, date and count in the memo must match the planner's numbers.
async function checkMemo(id, text) {
  const box = $("#memo");
  try {
    const r = await api("/api/memo/check", { request: state.request, settings: state.settings, package_id: id, accept_fix: !!state.acceptFix, text });
    let marked = text;
    for (const u of r.unverified) marked = marked.split(u).join(`\u27e6${u}\u27e7`);
    let html = mdToHtml(marked).replace(/\u27e6(.*?)\u27e7/g, '<mark class="unverified" title="Not one of the planner\'s numbers - check it">$1</mark>');
    const banner = r.unverified.length
      ? `<div class="factcheck warn">⚠ Fact check: ${r.unverified.length} of ${r.checked} figures in this memo do not match the planner (highlighted). Trust the cost table and timeline.</div>`
      : `<div class="factcheck ok">✓ Fact check: all ${r.checked} figures in this memo ($, times, dates, counts) match the planner's numbers.</div>`;
    box.innerHTML = banner + html;
  } catch (e) { /* the memo is still shown; the check is an extra */ }
}

init().catch((e) => document.body.insertAdjacentHTML("afterbegin", `<div class="msg error">${esc(e.message)}</div>`));
