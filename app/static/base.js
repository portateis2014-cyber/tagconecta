// Tagconecta: utilitários compartilhados pelas páginas do SaaS
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = v => (v ?? "").toString().replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const brl = v => (Number(v) || 0).toLocaleString("pt-BR", {style: "currency", currency: "BRL"});
const num = v => (Number(v) || 0).toLocaleString("pt-BR");
const dataBR = v => { if (!v) return "—"; const d = new Date(v.length > 10 ? v.replace(" ", "T") : v + "T00:00"); return isNaN(d) ? v : d.toLocaleDateString("pt-BR"); };
const dataHoraBR = v => { if (!v) return "—"; const d = new Date(v.replace(" ", "T")); return isNaN(d) ? v : d.toLocaleString("pt-BR", {dateStyle: "short", timeStyle: "short"}); };

function toast(msg, ms = 4500) {
  let t = $("#toast");
  if (!t) { t = document.createElement("div"); t.id = "toast"; t.className = "toast"; t.setAttribute("role", "status"); document.body.appendChild(t); }
  t.textContent = msg; t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => { t.hidden = true; }, ms);
}

async function api(url, opt = {}) {
  opt.headers = Object.assign({"X-TC": "1"}, opt.headers || {});
  if (opt.json !== undefined) { opt.body = JSON.stringify(opt.json); opt.headers["Content-Type"] = "application/json"; delete opt.json; }
  opt.credentials = "same-origin";
  const r = await fetch(url, opt);
  if (r.status === 401 && !location.pathname.startsWith("/entrar") && !url.includes("/api/auth/entrar")) { location.href = "/entrar"; throw new Error("Sessão expirada"); }
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} const e = new Error(m); e.status = r.status; throw e; }
  return (r.headers.get("content-type") || "").includes("json") ? r.json() : r;
}
