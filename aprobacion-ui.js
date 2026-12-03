// aprobacion-ui.js — Aprobación manual de señales (opt-in desde Configuración). Si no respondes a tiempo, se descarta.
import { onMotor, responderSenal } from "./motor.js";

const $ = (id) => document.getElementById(id);
let actual = null;
let reloj = null;

function cerrar() {
  actual = null;
  clearInterval(reloj);
  $("aprob-tarjeta").hidden = true;
}

async function responder(aprobar) {
  if (!actual) return;
  const id = actual.id;
  cerrar();
  try { await responderSenal(id, aprobar); } catch { /* ya expiró: el motor la descartó */ }
}

export function iniciarAprobacion() {
  if (!$("aprob-tarjeta")) return;
  $("aprob-si").addEventListener("click", () => responder(true));
  $("aprob-no").addEventListener("click", () => responder(false));
  onMotor("signal_pending", (s) => {
    actual = s;
    let resto = s.segundos;
    const pintar = () => {
      $("aprob-texto").textContent = `${s.direction === 1 ? "CALL (sube)" : "PUT (baja)"} en ${s.asset} · estrategia ${s.strategy} · ` +
        `decide en ${resto} s o se descarta`;
    };
    pintar();
    $("aprob-tarjeta").hidden = false;
    clearInterval(reloj);
    reloj = setInterval(() => { resto -= 1; if (resto <= 0) cerrar(); else pintar(); }, 1000);
  });
  onMotor("signal_resolved", (s) => { if (actual && actual.id === s.id) cerrar(); });
}
