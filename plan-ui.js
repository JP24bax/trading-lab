// plan-ui.js — Tarjeta "Plan del día" (pestaña Motor Bot). Solo informa; no inicia ni cambia nada.
import { planHoy, planUltimo } from "./motor.js";

const $ = (id) => document.getElementById(id);
const pct = (v, d = 1) => (v == null ? "—" : (v * 100).toLocaleString("es-CO", { maximumFractionDigits: d }) + "%");
const ICONO = { good: "✅", warn: "⚠️", bad: "⛔" };

function cfgGuardada() {
  try { return JSON.parse(localStorage.getItem("tradinglab.motor.cfg") || "null") || {}; } catch { return {}; }
}

function pintar(plan) {
  const est = $("plan-estado");
  const ul = $("plan-avisos");
  const cont = $("plan-activos");
  ul.replaceChildren();
  cont.replaceChildren();
  if (!plan) { est.textContent = "Aún no hay un plan generado."; return; }
  est.textContent = `Generado ${new Date(plan.generado).toLocaleString("es-CO")} · ` +
    (plan.recomendados.length ? `Activos con ventaja fuera de muestra: ${plan.recomendados.join(", ")}` : "Ningún activo con ventaja demostrada.");
  for (const txt of plan.avisos || []) {
    const li = document.createElement("li");
    li.textContent = txt;
    ul.appendChild(li);
  }
  const t = document.createElement("table");
  const cab = document.createElement("tr");
  for (const x of ["", "Activo", "Payout", "Equilibrio", "Estrategia", "Fuera de muestra", "Lectura"]) {
    const th = document.createElement("th"); th.textContent = x; cab.appendChild(th);
  }
  const thead = document.createElement("thead"); thead.appendChild(cab);
  const tb = document.createElement("tbody");
  for (const f of plan.activos || []) {
    const tr = document.createElement("tr");
    const o = f.oos || {};
    const celdas = [ICONO[f.nivel] || "", f.asset + (f.otc ? " (OTC)" : ""), pct(f.payout, 0), pct(f.equilibrio),
      f.estrategia || "—", o.n ? `${o.n} ops · ${pct(o.winrate)}` : "—", f.motivo || ""];
    for (const c of celdas) { const td = document.createElement("td"); td.textContent = c; tr.appendChild(td); }
    tb.appendChild(tr);
  }
  t.append(thead, tb);
  cont.appendChild(t);
}

async function generar() {
  const b = $("btn-plan");
  const c = cfgGuardada();
  b.disabled = true;
  $("plan-estado").textContent = "Analizando cada activo (puede tardar un minuto)…";
  try {
    pintar(await planHoy({
      assets: c.assets || ["EURUSD"], sim: c.sim !== false, expiry: c.expiry || 1,
      payout_minimo: c.payout_minimo ?? 0.8, start_hour: c.start_hour ?? 0, end_hour: c.end_hour ?? 24,
      filtro_volatilidad: c.filtro_volatilidad !== false, filtro_tendencia: c.filtro_tendencia !== false,
      email: c.email || null, password: c.password || null,
    }));
  } catch (e) {
    $("plan-estado").textContent = `No se pudo generar el plan: ${e.message}`;
  } finally {
    b.disabled = false;
  }
}

export async function iniciarPlan() {
  if (!$("btn-plan")) return;
  $("btn-plan").addEventListener("click", generar);
  try { pintar((await planUltimo()).plan); } catch { pintar(null); }
}
