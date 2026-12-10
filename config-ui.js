// config-ui.js — Pestaña "Config": modo de conexión, credenciales, riesgos, horario y filtro IA.
// Construye el objeto de configuración que consume /session/start (SimpleNamespace del motor).
import { veredictoDemo, iniciarSesion, aiPing, listarEstrategias } from "./motor.js";

const $ = (id) => document.getElementById(id);

const CLAVE = "tradinglab.motor.cfg";

// ─ Cargar / guardar la configuración en localStorage ─────────────
function cargarCfg() {
  try {
    return JSON.parse(localStorage.getItem(CLAVE) || "null") || cfgPorDefecto();
  } catch {
    return cfgPorDefecto();
  }
}

function cfgPorDefecto() {
  return {
    sim: true,
    email: "", password: "",
    assets: ["EURUSD"],
    amount: 5000,          // COP por operación
    expiry: 1,             // minutos
    strategy: "auto",
    ai: "none",
    max_loss: 50000,       // COP por sesión
    max_streak: 4,
    max_trades: 30,
    start_hour: 0, end_hour: 24,
    risk_reduction_pct: 50,
    risk_pct: 1,                 // % del saldo por operación (0 = importe fijo)
    filtro_volatilidad: true,
    filtro_tendencia: true,
    payout_minimo: 0.80,
    filtro_noticias: true,
    aprobar_manual: false, aprobacion_segundos: 30,
    radar: false, radar_max: 3, radar_evidencia: true,
    rotar_estrategia: false,
  };
}

function guardarCfg(cfg) {
  try { localStorage.setItem(CLAVE, JSON.stringify(cfg)); } catch { }
}

// ─ Form → objeto de configuración (validando números) ─────────────
function leerFormulario() {
  const num = (id, defecto) => {
    const v = parseFloat($(id).value);
    return Number.isFinite(v) ? v : defecto;
  };
  const engine_url = ($("cfg-engine-url").value.trim() || null);
  const activos = $("cfg-activos").value
    .split(",").map((a) => a.trim().toUpperCase()).filter(Boolean);
  const cfg = {
    sim: $("cfg-modo").value === "sim",
    cuenta: $("cfg-modo").value === "real" ? "REAL" : "PRACTICE",
    email: $("cfg-email").value.trim() || null,
    password: $("cfg-password").value || null,
    assets: activos.length ? activos : ["EURUSD"],
    amount: num("cfg-amount", 5000),
    expiry: Math.min(15, Math.max(1, Math.round(num("cfg-expiry", 1)))),
    strategy: $("cfg-strategy").value || "auto",
    ai: $("cfg-ai").value,
    max_loss: num("cfg-max-loss", 50000),
    max_streak: Math.round(num("cfg-max-streak", 4)),
    max_trades: Math.round(num("cfg-max-trades", 30)),
    start_hour: Math.min(24, Math.max(0, Math.round(num("cfg-start-hour", 0)))),
    end_hour: Math.min(24, Math.max(0, Math.round(num("cfg-end-hour", 24)))),
    risk_reduction_pct: Math.min(90, Math.max(0, num("cfg-risk-pct", 50))),
    risk_pct: Math.min(5, Math.max(0, num("cfg-risk-saldo", 1))),
    filtro_volatilidad: $("cfg-f-vol").checked,
    filtro_tendencia: $("cfg-f-tend").checked,
    payout_minimo: Math.min(95, Math.max(50, num("cfg-payout-min", 80))) / 100,
    filtro_noticias: $("cfg-f-noticias").checked,
    aprobar_manual: $("cfg-aprobar").checked,
    aprobacion_segundos: Math.min(50, Math.max(10, Math.round(num("cfg-aprobar-seg", 30)))),
    radar: $("cfg-radar").checked,
    radar_max: Math.min(10, Math.max(1, Math.round(num("cfg-radar-max", 3)))),
    radar_evidencia: $("cfg-radar-evid").checked,
    rotar_estrategia: $("cfg-rotar").checked,
    engine_url,
    engine_token: ($("cfg-token").value.trim() || null),
  };
  // Clave IA solo si hay proveedor elegido.
  cfg.ai_key = cfg.ai === "none" ? null : ($("cfg-ai-key").value.trim() || null);
  return cfg;
}

// ─ Objeto → form (al cargar la página) ─────────────
function pintarFormulario(cfg) {
  $("cfg-engine-url").value = cfg.engine_url || "http://localhost:8100";
  $("cfg-token").value = cfg.engine_token || "";
  // Por seguridad nunca se restaura «real» al abrir la app: el dinero real se elige a propósito cada vez.
  $("cfg-modo").value = cfg.sim ? "sim" : "iq";
  $("cfg-email").value = cfg.email || "";
  $("cfg-password").value = cfg.password || "";
  $("cfg-activos").value = (cfg.assets || ["EURUSD"]).join(", ");
  $("cfg-amount").value = cfg.amount;
  $("cfg-expiry").value = cfg.expiry;
  $("cfg-strategy").value = cfg.strategy || "auto";
  $("cfg-ai").value = cfg.ai || "none";
  $("cfg-max-loss").value = cfg.max_loss;
  $("cfg-max-streak").value = cfg.max_streak;
  $("cfg-max-trades").value = cfg.max_trades;
  $("cfg-start-hour").value = cfg.start_hour ?? 0;
  $("cfg-end-hour").value = cfg.end_hour ?? 24;
  $("cfg-risk-pct").value = cfg.risk_reduction_pct ?? 50;
  $("cfg-risk-saldo").value = cfg.risk_pct ?? 1;
  $("cfg-f-vol").checked = cfg.filtro_volatilidad ?? true;
  $("cfg-f-tend").checked = cfg.filtro_tendencia ?? true;
  $("cfg-payout-min").value = Math.round((cfg.payout_minimo ?? 0.80) * 100);
  $("cfg-f-noticias").checked = cfg.filtro_noticias ?? true;
  $("cfg-aprobar").checked = cfg.aprobar_manual ?? false;
  $("cfg-aprobar-seg").value = cfg.aprobacion_segundos ?? 30;
  $("cfg-radar").checked = cfg.radar ?? false;
  $("cfg-radar-max").value = cfg.radar_max ?? 3;
  $("cfg-radar-evid").checked = cfg.radar_evidencia ?? true;
  $("cfg-rotar").checked = cfg.rotar_estrategia ?? false;
  alternarLogin();
}

function alternarLogin() {
  const esSim = $("cfg-modo").value === "sim";
  $("cfg-login").hidden = esSim;
  $("cfg-aviso-sim").hidden = !esSim;
  $("cfg-aviso-real").hidden = $("cfg-modo").value !== "real";
}

// ─ Guardar e iniciar el bot con esta configuración ─────────────
async function guardarEIniciar() {
  const cfg = leerFormulario();
  const panel = $("cfg-resultado");

  // Validación cruzada de riesgos (como validate_cross_risks de la GUI).
  if (cfg.risk_pct === 0 && cfg.amount >= cfg.max_loss) {
    mostrar(`⚠️ El importe por operación (${cfg.amount} COP) es mayor o igual a la pérdida máxima (${cfg.max_loss} COP). Ajusta los límites.`, "error");
    return;
  }
  if (!cfg.sim && (!cfg.email || !cfg.password)) {
    mostrar("❌ Modo IQ Option: escribe tu correo y contraseña (o usa Simulación).", "error");
    return;
  }
  if (cfg.strategy === "auto" && !confirm("«Automática» vuelve a elegir estrategia cada vez que inicias el bot, así que tu prueba de demo mezclaría estrategias distintas. Para medir una, elígela fija en el desplegable. ¿Iniciar en automático de todos modos?")) {
    return;
  }
  if (cfg.rotar_estrategia && !confirm("Rotar de estrategia tras perder es el sesgo del jugador: no mejora los resultados y hace imposible medir una estrategia fija. ¿Continuar de todos modos?")) {
    return;
  }
  if (cfg.ai !== "none" && !cfg.ai_key && !confirm(`Filtro IA elegido (${cfg.ai}) sin clave API: el filtro quedará desactivado si no hay clave guardada en el motor. ¿Continuar?`)) {
    return;
  }

  let frase = null;
  if (cfg.cuenta === "REAL") {
    let demo = "sin datos de demo";
    try { demo = (await veredictoDemo()).texto; } catch { }
    frase = prompt(
      "⚠️ VAS A OPERAR CON DINERO REAL\n\n" +
      `Activo(s): ${cfg.assets.join(", ")} · ${cfg.risk_pct > 0 ? cfg.risk_pct + " % del saldo por operación" : cfg.amount + " COP por operación"}\n` +
      `Límites: pérdida máx. ${cfg.max_loss} COP · racha máx. ${cfg.max_streak} · máx. ${cfg.max_trades} operaciones\n\n` +
      `Evidencia de tu demo: ${demo}\n\n` +
      "Las opciones binarias pueden perder el 100 % de cada operación y la mayoría de los traders pierde. " +
      "Nada de esto garantiza ganancias.\n\nPara continuar escribe exactamente: OPERAR REAL");
    if ((frase || "").trim().toUpperCase() !== "OPERAR REAL") {
      mostrar("Cancelado: no se confirmó el trading con dinero real.", "error");
      return;
    }
  }

  guardarCfg(cfg);
  // motor.js lee engine_url de esta clave: sincronízala.
  try {
    const prev = JSON.parse(localStorage.getItem("tradinglab.motor.cfg") || "null") || {};
    localStorage.setItem("tradinglab.motor.cfg", JSON.stringify({ ...prev, engine_url: cfg.engine_url || "http://localhost:8100" }));
  } catch { }
  panel.hidden = false;
  panel.className = "webhook-resultado";
  panel.textContent = "⏳ Enviando configuración al motor e iniciando sesión...";

  try {
    // La clave IA se guarda en el motor si el usuario la trajo.
    if (cfg.ai !== "none" && cfg.ai_key) {
      await aiPing(cfg.ai, cfg.ai_key);   // valida y persiste la clave en el motor
    }
    await iniciarSesion(frase ? { ...cfg, confirmar_real: frase } : cfg);
    panel.className = "webhook-resultado exito";
    panel.textContent = `✅ Sesión iniciada en modo ${cfg.sim ? "SIMULACIÓN" : cfg.cuenta === "REAL" ? "IQ Option REAL (dinero real)" : "IQ Option DEMO"}. ` +
      `Activo(s): ${cfg.assets.join(", ")} · ${cfg.risk_pct > 0 ? cfg.risk_pct + " % del saldo" : cfg.amount + " COP"} · expiración ${cfg.expiry} min · ` +
      `máx. ${cfg.max_trades} ops · pérdida máx. ${cfg.max_loss} COP. Mira el progreso en la pestaña "Motor Bot".`;
  } catch (e) {
    panel.className = "webhook-resultado error";
    panel.textContent = `❌ No se pudo iniciar: ${e.message}`;
  }
}

function mostrar(texto, clase) {
  const panel = $("cfg-resultado");
  panel.hidden = false;
  panel.textContent = texto;
  panel.className = "webhook-resultado" + (clase ? " " + clase : "");
}

// ─ Probar la conexión del filtro IA ─────────────
async function probarIA() {
  const proveedor = $("cfg-ai").value;
  if (proveedor === "none") { mostrar("Elige primero Groq o Gemini en el desplegable.", "error"); return; }
  const clave = $("cfg-ai-key").value.trim() || null;
  mostrar(`⏳ Probando conexión con ${proveedor}...`, "");
  try {
    const r = await aiPing(proveedor, clave);
    mostrar(`${r.ok ? "✅" : "❌"} ${r.msg}`, r.ok ? "exito" : "error");
  } catch (e) {
    mostrar(`❌ Error contactando el motor: ${e.message}`, "error");
  }
}

// Carga las 92 estrategias del motor en el desplegable (si el motor no responde, quedan las 4 de siempre).
async function cargarCatalogo() {
  try {
    const cat = await listarEstrategias();
    const sel = $("cfg-strategy");
    const actual = sel.value;
    const auto = [...sel.options].find((o) => o.value === "auto");
    const opciones = cat.estrategias.map((e) => {
      const o = document.createElement("option");
      o.value = e.nombre;
      o.textContent = `${e.nombre} — ${e.descripcion.slice(0, 70)}`;
      return o;
    });
    sel.replaceChildren(auto, ...opciones);
    sel.value = [...sel.options].some((o) => o.value === actual) ? actual : "auto";
  } catch { /* motor no disponible ahora */ }
}

export function iniciarConfig() {
  if (!$("cfg-modo")) return;
  pintarFormulario(cargarCfg());
  cargarCatalogo();
  $("cfg-engine-url").addEventListener("change", () => {
    // La URL y el token se leen de lo guardado: guárdalos para que el catálogo use los nuevos.
    guardarCfg(leerFormulario());
    cargarCatalogo();
  });
  $("cfg-modo").addEventListener("change", alternarLogin);
  $("cfg-ai").addEventListener("change", () => { $("cfg-ai-key-row").hidden = $("cfg-ai").value === "none"; });
  $("cfg-ai-key-row").hidden = ($("cfg-ai").value === "none");
  $("btn-cfg-iniciar").addEventListener("click", guardarEIniciar);
  $("btn-cfg-guardar").addEventListener("click", () => {
    const cfg = leerFormulario();
    guardarCfg(cfg);
    mostrar("Configuración guardada (no se ha iniciado el bot).", "exito");
  });
  $("btn-cfg-probar-ia").addEventListener("click", probarIA);
}
