// FalconAway front end: no secrets here. All AI calls go through the backend.
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => "$" + Math.round(n).toLocaleString("en-US");

const state = { meta: null, plan: null, rec: null, lastRequest: null, lastSettings: null };

async function api(path, body) {
  const res = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({ error: "Unexpected server response." }));
  if (!res.ok) throw new Error(data.error || `Error ${res.status}`);
  return data;
}

function msg(el, kind, text) {
  el.insertAdjacentHTML("beforeend", `<div class="msg ${kind}">${esc(text)}</div>`);
}

async function busy(btn, label, fn) {
  const old = btn.textContent;
  btn.disabled = true; btn.textContent = label;
  try { await fn(); } finally { btn.disabled = false; btn.textContent = old; }
}

// ---------- setup ----------
async function init() {
  const meta = await api("/api/meta");
  state.meta = meta;
  $("#disclaimer").textContent = meta.disclaimer;
  $("#ai-status").textContent = meta.ai_configured ? "AI connected (Aivana)" : "AI not configured: use the form";
  const sel = $("#opponent");
  for (const g of meta.games) {
    const opt = document.createElement("option");
    opt.value = g.opponent;
    opt.textContent = `${g.date} · at ${g.opponent} (${g.city}, ${g.state})${g.kickoff_local ? "" : " · time TBD"}`;
    if (g.scenario === "main") opt.selected = true;
    sel.appendChild(opt);
  }
  renderSettings(meta.settings);
}

function renderSettings(settings) {
  const box = $("#settings");
  const labels = {
    players_per_room: "Players per room", staff_per_room: "Coaches/staff per room",
    seat_buffer_per_bus: "Seats kept free per bus", seats_per_bus_override: "Seats per bus (override)",
    meal_gap_before_game: "Hours between last meal and kickoff", arrive_city_hours_before_game: "Arrive in city (hours before game)",
    max_hotel_travel_min: "Max hotel to stadium (minutes)", charter_rate_factor: "Charter rate factor (× $117/h)",
  };
  let html = "";
  for (const [key, s] of Object.entries(settings)) {
    if (key === "meal_per_diem_usd") {
      for (const m of ["breakfast", "lunch", "dinner"]) {
        html += `<label>Meal allowance: ${m} (USD)
          <input data-setting="meal_per_diem_usd" data-meal="${m}" type="number" min="0" max="200" value="${s.value[m]}">
          <div class="origin">${esc(s.origin)}</div></label>`;
      }
      continue;
    }
    const [lo, hi] = s.range || [];
    html += `<label>${esc(labels[key] || key)}
      <input data-setting="${key}" type="number" step="any" ${lo != null ? `min="${lo}" max="${hi}"` : ""} value="${s.value ?? ""}" placeholder="${s.value == null ? "auto" : ""}">
      <div class="origin">${esc(s.origin)}</div></label>`;
  }
  box.innerHTML = html;
}

// ---------- read form / settings ----------
function readRequest() {
  const f = new FormData($("#req-form"));
  const num = (k) => (f.get(k) === "" || f.get(k) == null ? null : Number(f.get(k)));
  return {
    opponent: f.get("opponent"),
    players: num("players"), coaches: num("coaches") ?? 0, staff: num("staff") ?? 0,
    earliest_departure: f.get("earliest_departure") || null,
    budget_cap_usd: num("budget_cap_usd") || null,
    lodging_cap_per_night_usd: num("lodging_cap_per_night_usd") || null,
    preferences: {
      no_fast_food: f.get("no_fast_food") === "on",
      breakfast_included: f.get("breakfast_included") === "on",
      preferred_cuisines: (f.get("preferred_cuisines") || "").split(",").map((s) => s.trim()).filter(Boolean),
    },
  };
}

function readSettings() {
  const out = {};
  const defaults = state.meta.settings;
  document.querySelectorAll("[data-setting]").forEach((inp) => {
    const key = inp.dataset.setting;
    if (key === "meal_per_diem_usd") {
      out.meal_per_diem_usd = out.meal_per_diem_usd || { ...defaults.meal_per_diem_usd.value };
      out.meal_per_diem_usd[inp.dataset.meal] = Number(inp.value);
      return;
    }
    if (inp.value === "") { if (key === "seats_per_bus_override") out[key] = null; return; }
    out[key] = Number(inp.value);
  });
  return out;
}

function fillForm(req) {
  const form = $("#req-form");
  if (req.opponent) form.opponent.value = req.opponent;
  for (const k of ["players", "coaches", "staff", "budget_cap_usd", "lodging_cap_per_night_usd"]) {
    form[k].value = req[k] ?? "";
  }
  form.earliest_departure.value = req.earliest_departure || "";
  form.no_fast_food.checked = !!req.preferences?.no_fast_food;
  form.breakfast_included.checked = !!req.preferences?.breakfast_included;
  form.preferred_cuisines.value = (req.preferences?.preferred_cuisines || []).join(", ");
}

// ---------- step 1: parse ----------
$("#btn-parse").addEventListener("click", (e) => busy(e.target, "Reading…", async () => {
  const out = $("#parse-msgs"); out.innerHTML = "";
  try {
    const r = await api("/api/parse", { text: $("#free-text").value });
    fillForm(r.request);
    msg(out, "ok", "Form filled from your text. Please review every field before computing.");
    r.missing.forEach((m) => msg(out, "warn", `Not stated in your text: ${m}`));
    r.warnings.forEach((w) => msg(out, "warn", w));
  } catch (err) { msg(out, "error", err.message); }
}));

// ---------- step 2: plan ----------
$("#btn-plan").addEventListener("click", (e) => busy(e.target, "Computing…", async () => {
  const out = $("#parse-msgs"); out.innerHTML = "";
  try {
    state.lastRequest = readRequest();
    state.lastSettings = readSettings();
    state.plan = await api("/api/plan", { request: state.lastRequest, settings: state.lastSettings });
    state.rec = null;
    $("#recommendation").innerHTML = "";
    $("#step-approved").classList.add("hidden");
    renderPlan();
    $("#step-packages").classList.remove("hidden");
    $("#step-recommend").classList.remove("hidden");
    $("#step-packages").scrollIntoView({ behavior: "smooth" });
  } catch (err) { msg(out, "error", err.message); }
}));

function flagList(flags) {
  if (!flags.length) return "";
  return `<ul class="flags">${flags.map((f) => `<li class="${f.level}">${esc(f.message)}${f.source ? ` <a href="${esc(f.source)}" target="_blank" rel="noopener">source</a>` : ""}</li>`).join("")}</ul>`;
}

function renderPlan() {
  const p = state.plan;
  const g = p.game;
  $("#trip-summary").innerHTML = `${esc(g.date)} at <b>${esc(g.opponent)}</b>, ${esc(g.venue)} (${esc(g.city)}, ${esc(g.state)}) ·
    kickoff ${esc(g.kickoff_local)} local · ${p.travelers.total} travelers · ${p.route.distance_mi} mi, about ${Math.round(p.route.drive_min / 6) / 10} h each way
    <span class="muted">(${p.route.source === "estimate_pending_api" ? "estimated route" : "route from " + esc(p.route.source)})</span>`;
  const recId = state.rec?.recommendation.recommended_option_id;
  const opts = Object.fromEntries((state.rec?.recommendation.options || []).map((o) => [o.id, o]));
  $("#packages").innerHTML = p.packages.map((k) => {
    const o = opts[k.id];
    const lodging = k.lodging
      ? `<div class="kv"><b>Hotel:</b> ${esc(k.lodging.name)} · ${k.lodging.travel_min_to_venue} min to venue · ${k.lodging.rooms.total} rooms
         (${k.lodging.rooms.players} players, ${k.lodging.rooms.coaches_staff} coaches/staff, ${k.lodging.rooms.drivers} driver) · ${money(k.lodging.price_per_night_usd)}/night (${esc(k.lodging.price_source)})</div>`
      : `<div class="kv"><b>Hotel:</b> none</div>`;
    const meals = k.meals.map((m) => `${m.meal}${m.post_game ? " (after game)" : ""}${m.type === "group" ? ` · team dinner at ${esc(m.group.name)}` : ""}`).join(", ");
    return `<article class="pkg ${k.feasible ? "" : "infeasible"} ${recId === k.id ? "recommended" : ""}">
      ${recId === k.id ? `<span class="badge rec">AI recommends</span>` : ""}
      <div><span class="badge ${k.feasible ? "ok" : "bad"}">${k.feasible ? "Feasible" : "Not feasible"}</span></div>
      <h3>${esc(k.id)} · ${esc(k.name)}</h3>
      <div class="idea">${esc(k.idea)}</div>
      <div class="total">${money(k.costs_usd.total)} <small>estimated total</small></div>
      <div class="breakdown">
        <span>Transport</span><span>${money(k.costs_usd.transport)}</span>
        <span>Lodging</span><span>${money(k.costs_usd.lodging)}</span>
        <span>Meals</span><span>${money(k.costs_usd.meals)}</span>
      </div>
      <div class="kv"><b>Leave:</b> ${esc(k.timeline.depart_home)} · <b>Arrive:</b> ${esc(k.timeline.arrive_city)}</div>
      <div class="kv"><b>Home:</b> ${esc(k.timeline.return_home)}</div>
      <div class="kv"><b>Bus:</b> ${k.transport.count} × ${esc(k.transport.vendor)} ${esc(k.transport.vehicle_type)} (${k.transport.seats_per_bus} usable seats${k.transport.restroom ? ", restroom" : ", no restroom"}) · rate: ${esc(k.transport.rate_source)}</div>
      ${lodging}
      <div class="kv"><b>Meals:</b> ${meals || "none"}</div>
      ${flagList(k.flags)}
      ${o ? `<div class="proscons"><div class="pros"><h4>AI: pros</h4><ul>${o.pros.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
             <div class="cons"><h4>AI: cons</h4><ul>${o.cons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div></div>` : ""}
      ${k.feasible ? `<button class="${recId === k.id ? "primary" : ""}" data-approve="${esc(k.id)}">Approve ${esc(k.id)}</button>` : ""}
    </article>`;
  }).join("");
  $("#trip-flags").innerHTML = `<h4>Trip notices</h4>${flagList(p.trip_flags)}`;
  document.querySelectorAll("[data-approve]").forEach((b) => b.addEventListener("click", () => approve(b.dataset.approve, b)));
}

// ---------- step 3: recommend ----------
$("#btn-recommend").addEventListener("click", (e) => busy(e.target, "Thinking…", async () => {
  const out = $("#recommendation"); out.innerHTML = "";
  try {
    const r = await api("/api/recommend", { request: state.lastRequest, settings: state.lastSettings, priorities: $("#priorities").value });
    state.plan = r.plan; state.rec = r;
    renderPlan();
    const rec = r.recommendation;
    out.innerHTML = `<div class="headline">${esc(rec.headline)}</div>
      ${rec.watch_outs.length ? `<div class="muted">Check before booking:</div><ul>${rec.watch_outs.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
      <div class="muted">Pros and cons are shown on each package. You decide: approve any feasible package.</div>`;
    r.warnings.forEach((w) => msg(out, "warn", w));
    $("#step-packages").scrollIntoView({ behavior: "smooth" });
  } catch (err) { msg(out, "error", err.message); }
}));

// ---------- step 4: approve (human decision) ----------
async function approve(id, btn) {
  await busy(btn, "Approving…", async () => {
    try {
      const r = await api("/api/approve", {
        request: state.lastRequest, settings: state.lastSettings, package_id: id,
        recommended_id: state.rec?.recommendation.recommended_option_id || null,
      });
      const k = r.package;
      $("#approved").innerHTML = `<div class="msg ok">Package ${esc(k.id)} (${esc(k.name)}) approved at ${esc(r.approved_at)} UTC
        ${r.followed_ai === false ? "· staff chose a different package than the AI" : r.followed_ai ? "· matches the AI recommendation" : ""}.</div>
        <p><b>${money(k.costs_usd.total)}</b> estimated · leave ${esc(k.timeline.depart_home)} · back ${esc(k.timeline.return_home)}</p>
        <p class="muted">${esc(r.disclaimer)}</p>`;
      $("#step-approved").classList.remove("hidden");
      $("#step-approved").scrollIntoView({ behavior: "smooth" });
    } catch (err) {
      $("#approved").innerHTML = "";
      msg($("#approved"), "error", err.message);
      $("#step-approved").classList.remove("hidden");
    }
  });
}

init().catch((e) => { document.body.insertAdjacentHTML("afterbegin", `<div class="msg error">${esc(e.message)}</div>`); });
