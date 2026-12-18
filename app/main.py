"""Tagconecta: servidor do SaaS (FastAPI + MongoDB), no mesmo desenho do Notaconecta.

Páginas:  /  (site)   /entrar   /cadastro   /app (o app de etiquetas)   /admin (painel da plataforma)   /termos
API:      /api/auth/*   /api/eu   /api/usuarios   /api/assinatura/*   /api/links   /api/perfis   /api/inventario
          /api/relatorios   /api/admin/*   /api/publico/planos   /api/webhooks/mercadopago
Links:    /t/{codigo}  conta o toque e abre a página (cartão digital) ou redireciona para o destino da vez
"""
import json
import logging
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pymongo.errors import DuplicateKeyError

from . import auth, config, db, paginas, pagamentos, planos
from .auth import Contexto, contexto, superadmin

log = logging.getLogger("tagconecta")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

RAIZ = config.BASE_DIR                 # app de etiquetas (index.html, qrcode.js, ícones, ponte USB)
STATIC = RAIZ / "app" / "static"       # páginas do SaaS
TERMOS_VERSAO = "2026-12"


def _preparar_saas():
    """Cria a conta do administrador da plataforma na primeira inicialização."""
    b = db.banco()
    email, senha = (os.getenv("SUPERADMIN_EMAIL") or "").strip().lower(), os.getenv("SUPERADMIN_SENHA")
    if email and senha and not b.usuarios.find_one({"email": email}):
        conta = b.contas.find_one({"padrao": True})
        if not conta:
            cid = db.proximo_id("contas")
            b.contas.insert_one({"_id": cid, "nome": os.getenv("CONTA_PADRAO_NOME", "Portáteis Tecnologias"),
                                 "status": planos.ATIVA, "plano": "empresa", "padrao": True, "criado_em": db.agora()})
            conta = b.contas.find_one({"_id": cid})
        b.usuarios.insert_one({"_id": db.proximo_id("usuarios"), "conta_id": conta["_id"], "nome": "Administrador",
                               "email": email, "senha": auth.hash_senha(senha), "papel": "dono", "superadmin": True,
                               "ativo": True, "trocar_senha": True, "criado_em": db.agora()})
        log.info("Superadmin %s criado", email)
    b.sessoes.delete_many({"expira": {"$lt": time.time()}})
    if planos.atualizar_recursos_salvos():
        log.info("Planos salvos receberam os recursos novos")


@asynccontextmanager
async def lifespan(_app):
    db.iniciar()
    planos.carregar(forcar=True)
    _preparar_saas()
    yield


app = FastAPI(title="Tagconecta", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

LIMITE_CORPO = 2 * 1024 * 1024
# connect-src libera o programa Tagconecta Ponte (leitor USB), que só escuta no próprio computador
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "img-src 'self' data: blob:; font-src 'self' data: https://fonts.gstatic.com; "
       "connect-src 'self' ws://127.0.0.1:27123 ws://localhost:27123; worker-src 'self'; manifest-src 'self'; "
       "base-uri 'self'; form-action 'self'; frame-ancestors 'self'")


@app.middleware("http")
async def protecoes(request: Request, chamar):
    try:
        tam = int(request.headers.get("content-length") or 0)
    except ValueError:
        tam = 0
    if tam > LIMITE_CORPO:
        return JSONResponse({"detail": "Envio grande demais (máximo 2 MB)."}, status_code=413)
    # CSRF: chamadas que alteram dados precisam do cabeçalho X-TC (formulários de outros sites não conseguem enviá-lo)
    if (request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith("/api/")
            and not request.url.path.startswith("/api/webhooks/") and request.headers.get("x-tc") != "1"):
        return JSONResponse({"detail": "Requisição recusada (proteção CSRF)."}, status_code=403)
    resp = await chamar(request)
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    h.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=(), payment=(), usb=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    h.setdefault("Content-Security-Policy", CSP)
    if auth.COOKIE_SEGURO:
        h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if request.url.path.startswith("/api/") and "cache-control" not in h:
        h["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------- páginas e arquivos do app

def _pagina(caminho):
    return FileResponse(caminho, headers={"Cache-Control": "no-cache"})


@app.get("/api/ping", include_in_schema=False)
def ping():
    return {"ok": True}


@app.get("/", include_in_schema=False)
def pagina_inicial():
    return _pagina(STATIC / "landing.html")


@app.get("/e/{codigo}", include_in_schema=False)
def pagina_de_edicao(codigo: str):
    """Editor do dono do cartão. A chave fica depois do # no endereço: não chega ao servidor nem aos registros de acesso."""
    resp = _pagina(STATIC / "editar.html")
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Robots-Tag"] = "noindex"
    return resp


@app.get("/entrar", include_in_schema=False)
def pagina_entrar():
    return _pagina(STATIC / "entrar.html")


@app.get("/cadastro", include_in_schema=False)
def pagina_cadastro():
    return _pagina(STATIC / "cadastro.html")


@app.get("/termos", include_in_schema=False)
def pagina_termos():
    return _pagina(STATIC / "termos.html")


@app.get("/app", include_in_schema=False)
def pagina_app(request: Request):
    if not request.cookies.get(auth.COOKIE):
        return RedirectResponse("/entrar")
    return _pagina(RAIZ / "index.html")


@app.get("/admin", include_in_schema=False)
def pagina_admin(request: Request):
    if not request.cookies.get(auth.COOKIE):
        return RedirectResponse("/entrar?admin=1")
    return _pagina(STATIC / "admin.html")


@app.get("/qrcode.js", include_in_schema=False)
def arq_qrcode():
    return FileResponse(RAIZ / "qrcode.js", media_type="application/javascript")


@app.get("/icon-192.png", include_in_schema=False)
def arq_icone_192():
    return FileResponse(RAIZ / "icon-192.png")


@app.get("/icon-512.png", include_in_schema=False)
def arq_icone_512():
    return FileResponse(RAIZ / "icon-512.png")


PONTE = {"tagconecta_ponte.py": "text/x-python", "iniciar_ponte_windows.bat": "application/octet-stream"}


@app.get("/ponte/{nome}", include_in_schema=False)
def arq_ponte(nome: str):
    if nome not in PONTE:
        raise HTTPException(404, "Arquivo não encontrado.")
    return FileResponse(RAIZ / "ponte" / nome, media_type=PONTE[nome], filename=nome)


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifesto():
    m = json.loads((RAIZ / "manifest.webmanifest").read_text(encoding="utf-8"))
    m.update(start_url="/app", scope="/")
    return Response(json.dumps(m, ensure_ascii=False), media_type="application/manifest+json")


SW = """/* Tagconecta (SaaS): guarda o app de etiquetas para abrir sem internet. Dados da conta nunca ficam em cache. */
const CACHE = 'tagconecta-app-v1';
const ARQUIVOS = ['/app', '/qrcode.js', '/manifest.webmanifest', '/icon-192.png', '/icon-512.png'];
self.addEventListener('install', e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(ARQUIVOS)).catch(() => {}).then(() => self.skipWaiting())); });
self.addEventListener('activate', e => { e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())); });
self.addEventListener('fetch', e => {
  const req = e.request, u = new URL(req.url);
  if (req.method !== 'GET' || u.origin !== location.origin || !ARQUIVOS.includes(u.pathname)) return;
  e.respondWith(fetch(req).then(res => { if (res && res.ok && !res.redirected) { const copia = res.clone(); caches.open(CACHE).then(c => c.put(u.pathname, copia)); } return res; })
    .catch(() => caches.match(u.pathname)));
});
"""


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return Response(SW, media_type="application/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


# ---------------------------------------------------------------- autenticação

def _email(v):
    v = str(v or "").strip().lower()
    if len(v) > 200 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", v):
        raise HTTPException(400, "E-mail inválido.")
    return v


def _url_base(request: Request) -> str:
    return config.URL_PUBLICA or str(request.base_url).rstrip("/")


@app.post("/api/auth/cadastro")
def cadastro(request: Request, dados: dict = Body(...)):
    auth.limitar("cad:" + auth.ip(request), maximo=5, janela=3600)
    nome, empresa = str(dados.get("nome") or "").strip()[:80], str(dados.get("empresa") or "").strip()[:80]
    email, senha = _email(dados.get("email")), dados.get("senha") or ""
    if len(nome) < 3 or len(empresa) < 2:
        raise HTTPException(400, "Informe seu nome e o nome da empresa.")
    if not dados.get("aceite"):
        raise HTTPException(400, "É preciso aceitar os termos de uso e a política de privacidade.")
    auth.validar_senha(senha)
    b = db.banco()
    if b.usuarios.find_one({"email": email}):
        raise HTTPException(409, "Já existe uma conta com este e-mail. Use a opção Entrar.")
    # Primeiro acesso do dono da plataforma: quem se cadastra com o SUPERADMIN_EMAIL, enquanto ainda não
    # existe administrador, vira o administrador e escolhe a própria senha (ninguém mais a conhece).
    admin = email == (os.getenv("SUPERADMIN_EMAIL") or "").strip().lower() and not b.usuarios.find_one({"superadmin": True})
    cid = db.proximo_id("contas")
    conta = {"_id": cid, "nome": empresa, "telefone": re.sub(r"[^0-9+() -]", "", str(dados.get("telefone") or ""))[:20],
             "status": planos.TESTE, "plano": planos.PLANO_TESTE, "teste_ate": planos.fim_do_teste(), "criado_em": db.agora()}
    if admin:
        conta.pop("teste_ate")
        conta.update(status=planos.ATIVA, plano="empresa", padrao=True)
    b.contas.insert_one(conta)
    uid = db.proximo_id("usuarios")
    usuario = {"_id": uid, "conta_id": cid, "nome": nome, "email": email, "senha": auth.hash_senha(senha),
               "papel": "dono", "ativo": True, "criado_em": db.agora(), "aceite_termos_em": db.agora(),
               "aceite_termos_versao": TERMOS_VERSAO}
    if admin:
        usuario["superadmin"] = True
    try:
        b.usuarios.insert_one(usuario)
    except DuplicateKeyError:
        b.contas.delete_one({"_id": cid})
        raise HTTPException(409, "Já existe uma conta com este e-mail. Use a opção Entrar.") from None
    auth.auditar(cid, "cadastro", f"Conta criada por {email}" + (" (administrador da plataforma)" if admin else ""), request, uid)
    resp = JSONResponse({"ok": True, "redirecionar": "/admin" if admin else "/app"})
    auth.criar_sessao(resp, uid, request)
    return resp


@app.post("/api/auth/entrar")
def entrar(request: Request, dados: dict = Body(...)):
    email = str(dados.get("email") or "").strip().lower()[:200]
    auth.limitar("login:" + auth.ip(request))
    auth.limitar("login:" + email, maximo=8)
    u = db.banco().usuarios.find_one({"email": email}) if email else None
    if not u:
        auth.gastar_tempo(dados.get("senha"))
    if not u or not u.get("ativo") or not auth.conferir_senha(dados.get("senha") or "", u.get("senha", "")):
        raise HTTPException(401, "E-mail ou senha incorretos.")
    db.banco().usuarios.update_one({"_id": u["_id"]}, {"$set": {"ultimo_login": db.agora()}})
    auth.auditar(u["conta_id"], "login", u["email"], request, u["_id"])
    resp = JSONResponse({"ok": True, "redirecionar": "/admin" if u.get("superadmin") and dados.get("admin") else "/app",
                         "trocar_senha": bool(u.get("trocar_senha"))})
    auth.criar_sessao(resp, u["_id"], request)
    return resp


@app.post("/api/auth/sair")
def sair(request: Request):
    resp = JSONResponse({"ok": True})
    auth.encerrar_sessao(request, resp)
    return resp


@app.post("/api/auth/senha")
def trocar_senha(request: Request, dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    auth.limitar("senha:" + str(ctx.usuario["_id"]), maximo=8)
    if not auth.conferir_senha(dados.get("atual") or "", ctx.usuario.get("senha", "")):
        raise HTTPException(400, "A senha atual não confere.")
    auth.validar_senha(dados.get("nova") or "")
    b = db.banco()
    b.usuarios.update_one({"_id": ctx.usuario["_id"]}, {"$set": {"senha": auth.hash_senha(dados["nova"])}, "$unset": {"trocar_senha": ""}})
    b.sessoes.delete_many({"usuario_id": ctx.usuario["_id"]})   # sai de todos os aparelhos e entra de novo neste
    auth.auditar(ctx, "seguranca", "Senha alterada", request)
    resp = JSONResponse({"ok": True})
    auth.criar_sessao(resp, ctx.usuario["_id"], request)
    return resp


def _uso(conta_id) -> dict:
    b = db.banco()
    return {"links": b.links.count_documents({"conta_id": conta_id}),
            "usuarios": b.usuarios.count_documents({"conta_id": conta_id, "ativo": True})}


@app.get("/api/eu")
def eu(request: Request, ctx: Contexto = Depends(contexto)):
    u = ctx.usuario
    return {"usuario": {"id": u["_id"], "nome": u.get("nome"), "email": u["email"], "papel": u.get("papel"),
                        "superadmin": bool(u.get("superadmin")), "trocar_senha": bool(u.get("trocar_senha"))},
            "conta": {"id": ctx.conta_id, "nome": ctx.conta.get("nome")},
            "situacao": ctx.situacao, "plano": ctx.plano, "recursos": planos.RECURSOS, "uso": _uso(ctx.conta_id),
            "url_publica": _url_base(request)}


# ---------------------------------------------------------------- usuários da conta

@app.get("/api/usuarios")
def usuarios(ctx: Contexto = Depends(contexto)):
    return [{"id": u["_id"], "nome": u.get("nome"), "email": u["email"], "papel": u.get("papel"), "ultimo_login": u.get("ultimo_login")}
            for u in db.banco().usuarios.find({"conta_id": ctx.conta_id, "ativo": True}).sort("_id", 1)]


@app.post("/api/usuarios")
def criar_usuario(request: Request, dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    ctx.exigir("admin").exigir_ativa().exigir_recurso("equipe")
    if _uso(ctx.conta_id)["usuarios"] >= ctx.plano["usuarios"]:
        raise HTTPException(403, f"O plano {ctx.plano['nome']} permite {ctx.plano['usuarios']} usuário(s). Mude de plano para adicionar mais.")
    nome, email, senha = str(dados.get("nome") or "").strip()[:80], _email(dados.get("email")), dados.get("senha") or ""
    if len(nome) < 3:
        raise HTTPException(400, "Informe o nome do usuário.")
    auth.validar_senha(senha)
    papel = dados.get("papel") if dados.get("papel") in ("admin", "operador") else "operador"
    uid = db.proximo_id("usuarios")
    try:
        db.banco().usuarios.insert_one({"_id": uid, "conta_id": ctx.conta_id, "nome": nome, "email": email,
                                        "senha": auth.hash_senha(senha), "papel": papel, "ativo": True,
                                        "trocar_senha": True, "criado_em": db.agora()})
    except DuplicateKeyError:
        raise HTTPException(409, "Já existe um usuário com este e-mail.") from None
    auth.auditar(ctx, "usuarios", f"Usuário {email} criado ({papel})", request)
    return {"ok": True, "id": uid}


@app.delete("/api/usuarios/{usuario_id}")
def remover_usuario(usuario_id: int, request: Request, ctx: Contexto = Depends(contexto)):
    ctx.exigir("admin")
    alvo = db.banco().usuarios.find_one({"_id": usuario_id, "conta_id": ctx.conta_id})
    if not alvo:
        raise HTTPException(404, "Usuário não encontrado.")
    if alvo.get("papel") == "dono" or alvo["_id"] == ctx.usuario["_id"]:
        raise HTTPException(400, "Não é possível remover o dono da conta nem o próprio usuário.")
    db.banco().usuarios.update_one({"_id": usuario_id}, {"$set": {"ativo": False, "email": f"removido-{usuario_id}-{alvo['email']}"}})
    db.banco().sessoes.delete_many({"usuario_id": usuario_id})
    auth.auditar(ctx, "usuarios", f"Usuário {alvo['email']} removido", request)
    return {"ok": True}


# ---------------------------------------------------------------- assinatura

@app.get("/api/publico/planos")
def planos_publicos():
    return {"planos": planos.visiveis(), "dias_teste": planos.DIAS_TESTE, "recursos": planos.RECURSOS}


@app.get("/api/assinatura")
def assinatura(ctx: Contexto = Depends(contexto)):
    return {"planos": planos.visiveis(ctx.conta.get("plano")), "atual": ctx.plano, "situacao": ctx.situacao,
            "recursos": planos.RECURSOS, "uso": _uso(ctx.conta_id),
            "assinatura": {k: v for k, v in (ctx.conta.get("assinatura") or {}).items() if k != "init_point"},
            "mercado_pago": pagamentos.configurado(), "dias_teste": planos.DIAS_TESTE}


@app.post("/api/assinatura/assinar")
def assinar(request: Request, dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    ctx.exigir("dono")
    plano = dados.get("plano")
    if plano not in planos.visiveis(ctx.conta.get("plano")):
        raise HTTPException(400, "Plano inválido.")
    uso, alvo = _uso(ctx.conta_id), planos.PLANOS[plano]
    if uso["links"] > alvo.get("links", 0) or uso["usuarios"] > alvo.get("usuarios", 1):
        raise HTTPException(400, f"Você tem mais links ou usuários do que o plano {alvo['nome']} permite.")
    if not pagamentos.configurado():
        auth.auditar(ctx, "assinatura", f"Pedido de assinatura manual: {plano}", request)
        return {"manual": True, "mensagem": "Recebemos seu pedido. Nossa equipe vai entrar em contato para ativar o plano."}
    try:
        r = pagamentos.criar_assinatura(ctx.conta, plano, ctx.usuario["email"], _url_base(request))
    except RuntimeError as e:
        raise HTTPException(502, str(e)) from e
    auth.auditar(ctx, "assinatura", f"Checkout iniciado: {plano}", request)
    return {"redirecionar": r["init_point"]}


@app.post("/api/assinatura/cancelar")
def cancelar(request: Request, ctx: Contexto = Depends(contexto)):
    ctx.exigir("dono")
    try:
        pagamentos.cancelar_assinatura(ctx.conta)
    except RuntimeError as e:
        raise HTTPException(502, str(e)) from e
    auth.auditar(ctx, "assinatura", "Assinatura cancelada pelo cliente", request)
    return {"ok": True}


@app.post("/api/webhooks/mercadopago", include_in_schema=False)
async def webhook_mp(request: Request):
    q = request.query_params
    try:
        corpo = await request.json()
    except Exception:  # noqa: BLE001
        corpo = {}
    if not isinstance(corpo, dict):
        corpo = {}
    tipo = q.get("type") or q.get("topic") or corpo.get("type") or ""
    data_id = q.get("data.id") or q.get("id") or str((corpo.get("data") or {}).get("id") or "")
    if not pagamentos.validar_assinatura_webhook(request.headers, data_id):
        return JSONResponse({"detail": "assinatura inválida"}, status_code=401)
    threading.Thread(target=pagamentos.processar_webhook, args=(tipo, data_id), daemon=True).start()
    return {"ok": True}


# ---------------------------------------------------------------- links dinâmicos

ALFABETO = "abcdefghjkmnpqrstuvwxyz23456789"   # sem letras e números que se confundem
ROBOS = re.compile(r"bot|crawl|spider|preview|facebookexternalhit|whatsapp|telegram|slack|discord|curl|wget|python-requests", re.I)


def _destino(v) -> str:
    v = str(v or "").strip()
    if len(v) > 2000 or not re.fullmatch(r"https?://[^\s<>\"']{3,}", v, re.I):
        raise HTTPException(400, "O destino precisa ser um endereço completo, começando com https:// ou http://.")
    return v


RESERVADOS = {"admin", "api", "app", "entrar", "cadastro", "termos", "tagconecta", "suporte", "ajuda", "contato"}


def _apelido(v, link_id=None):
    """Endereço próprio do link (/c/apelido). Vazio tira o endereço."""
    v = str(v or "").strip().lower().lstrip("/")
    if not v:
        return None
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{1,38})[a-z0-9]", v) or "--" in v or v in RESERVADOS:
        raise HTTPException(400, "O endereço próprio aceita de 3 a 40 letras minúsculas, números e hífen, como ana-doces.")
    if db.banco().links.find_one({"apelido": v, "_id": {"$ne": link_id}}):
        raise HTTPException(409, f"O endereço {v} já está em uso. Escolha outro.")
    return v


def _novo_link(doc: dict) -> dict:
    """Grava um link novo, sorteando o código até achar um livre."""
    for _ in range(8):
        doc = {**doc, "_id": db.proximo_id("links"), "codigo": "".join(secrets.choice(ALFABETO) for _ in range(6))}
        try:
            db.banco().links.insert_one(doc)
            return doc
        except DuplicateKeyError as e:
            if "apelido" in str(e):
                raise HTTPException(409, "Este endereço próprio já está em uso. Escolha outro.") from None
    raise HTTPException(500, "Não foi possível gerar o código do link. Tente de novo.")


def _exigir_vaga(ctx: Contexto, quantos=1):
    ctx.exigir_ativa().exigir_recurso("links")
    if _uso(ctx.conta_id)["links"] + quantos > ctx.plano["links"]:
        raise HTTPException(403, f"O plano {ctx.plano['nome']} permite {ctx.plano['links']} links dinâmicos. Mude de plano ou apague links que não usa.")


def _link_publico(l, base) -> dict:
    d = {"id": l["_id"], "codigo": l["codigo"], "nome": l.get("nome"), "tipo": l.get("tipo", "destino"), "destino": l.get("destino"),
         "ativo": l.get("ativo", True), "toques": l.get("toques", 0), "ultimo_toque": l.get("ultimo_toque"),
         "criado_em": l.get("criado_em"), "url": f"{base}/t/{l['codigo']}", "regras": l.get("regras") or {}}
    if l.get("apelido"):
        d.update(apelido=l["apelido"], apelido_url=f"{base}/c/{l['apelido']}")
    if d["tipo"] == "pagina":
        d.update(pagina=l.get("pagina"), contatos=l.get("contatos", 0),
                 edicao_url=f"{base}/e/{l['codigo']}#{l['chave_edicao']}" if l.get("chave_edicao") else None,
                 editado_pelo_dono_em=l.get("editado_pelo_cliente_em"),
                 foto_url=f"/t/{l['codigo']}/foto?v={len(l['foto']['dados'])}" if l.get("foto") else None)
    return d


def _link(ctx: Contexto, link_id: int) -> dict:
    l = db.banco().links.find_one({"_id": link_id, "conta_id": ctx.conta_id})
    if not l:
        raise HTTPException(404, "Link não encontrado.")
    return l


def _conteudo_do_link(ctx: Contexto, dados: dict, tipo: str) -> dict:
    """Valida o que veio do app para um link de destino ou uma página, conferindo o que o plano libera."""
    campos = {}
    if "apelido" in dados:
        campos["apelido"] = _apelido(dados["apelido"], dados.get("_id"))
    if tipo == "pagina":
        if "pagina" in dados:
            ctx.exigir_recurso("paginas")
            campos["pagina"] = paginas.limpar_pagina(dados["pagina"])
            if campos["pagina"]["captar"]:
                ctx.exigir_recurso("contatos")
        if "foto" in dados:
            campos["foto"] = paginas.limpar_foto(dados["foto"])
    else:
        if "destino" in dados:
            campos["destino"] = _destino(dados["destino"])
        if "regras" in dados:
            campos["regras"] = paginas.limpar_regras(dados["regras"])
            if campos["regras"]:
                ctx.exigir_recurso("regras")
    return campos


@app.get("/api/links")
def links(request: Request, ctx: Contexto = Depends(contexto)):
    base = _url_base(request)
    return [_link_publico(l, base) for l in db.banco().links.find({"conta_id": ctx.conta_id}).sort("_id", -1)]


@app.post("/api/links")
def criar_link(request: Request, dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    _exigir_vaga(ctx)
    nome = str(dados.get("nome") or "").strip()[:80]
    if len(nome) < 2:
        raise HTTPException(400, "Dê um nome ao link, para achar depois.")
    tipo = "pagina" if dados.get("tipo") == "pagina" else "destino"
    entrada = ({"pagina": dados.get("pagina"), "foto": dados.get("foto")} if tipo == "pagina"
               else {"destino": dados.get("destino"), "regras": dados.get("regras")})
    if dados.get("apelido"):
        entrada["apelido"] = dados["apelido"]
    conteudo = {k: v for k, v in _conteudo_do_link(ctx, entrada, tipo).items() if v not in (None, {})}
    doc = _novo_link({"conta_id": ctx.conta_id, "nome": nome, "tipo": tipo, "ativo": True, "toques": 0, "criado_em": db.agora(),
                      "criado_por": ctx.usuario["_id"], **conteudo})
    auth.auditar(ctx, "links", f"Página {doc['codigo']} criada ({nome})" if tipo == "pagina"
                 else f"Link {doc['codigo']} criado para {doc['destino'][:120]}", request)
    return _link_publico(doc, _url_base(request))


@app.post("/api/links/previa")
def previa_da_pagina(dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    """Prévia do editor: a página como vai ficar, sem salvar nada. O que está incompleto aparece assim mesmo."""
    pagina = paginas.limpar_pagina(dados.get("pagina") or {}, tolerante=True)
    return {"html": paginas.html_pagina({"codigo": "previa", "pagina": pagina}, ctx.conta.get("nome", ""), previa={"foto": _foto_aceita(dados.get("foto"))})}


def _foto_aceita(foto):
    """Na prévia a foto vem como imagem nova (data URL) ou como o endereço da que já está salva. Outra coisa é ignorada."""
    ok = isinstance(foto, str) and (re.fullmatch(r"data:image/(jpeg|png|webp);base64,[A-Za-z0-9+/=]{1,300000}", foto)
                                    or re.fullmatch(r"/t/[a-z0-9]{4,12}/foto\?v=\d+", foto))
    return foto if ok else None


@app.patch("/api/links/{link_id}")
def alterar_link(link_id: int, request: Request, dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    ctx.exigir_ativa()
    l = _link(ctx, link_id)
    campos = _conteudo_do_link(ctx, {**dados, "_id": link_id}, l.get("tipo", "destino"))
    tirar = {k: "" for k in ("foto", "regras", "apelido") if k in campos and not campos[k]}
    campos = {k: v for k, v in campos.items() if k not in tirar}
    if "nome" in dados and len(str(dados["nome"]).strip()) >= 2:
        campos["nome"] = str(dados["nome"]).strip()[:80]
    if "ativo" in dados:
        campos["ativo"] = bool(dados["ativo"])
    if campos or tirar:
        db.banco().links.update_one({"_id": link_id}, {**({"$set": campos} if campos else {}), **({"$unset": tirar} if tirar else {})})
        if campos.get("destino") and campos["destino"] != l.get("destino"):
            auth.auditar(ctx, "links", f"Link {l['codigo']}: destino trocado para {campos['destino'][:120]}", request)
    return _link_publico(db.banco().links.find_one({"_id": link_id}), _url_base(request))


def _copia(l: dict, ctx: Contexto, nome: str) -> dict:
    base = {k: l[k] for k in ("tipo", "destino", "regras", "pagina", "foto") if k in l}
    return {**base, "conta_id": ctx.conta_id, "nome": nome[:80], "ativo": True, "toques": 0, "criado_em": db.agora(), "criado_por": ctx.usuario["_id"]}


@app.post("/api/links/{link_id}/duplicar")
def duplicar_link(link_id: int, request: Request, ctx: Contexto = Depends(contexto)):
    """Cópia do link ou da página, com código novo e contadores zerados."""
    _exigir_vaga(ctx)
    l = _link(ctx, link_id)
    doc = _novo_link(_copia(l, ctx, (l.get("nome") or "Link") + " (cópia)"))
    auth.auditar(ctx, "links", f"Link {l['codigo']} duplicado em {doc['codigo']}", request)
    return _link_publico(doc, _url_base(request))


CAMPOS_LOTE = ("whatsapp", "telefone", "email", "instagram")


@app.post("/api/links/{link_id}/lote")
def cartoes_em_lote(link_id: int, request: Request, dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    """Um cartão por pessoa, a partir de uma página-modelo: troca nome, linha de baixo e os contatos de cada um."""
    l = _link(ctx, link_id)
    if l.get("tipo") != "pagina":
        raise HTTPException(400, "Escolha uma página como modelo.")
    linhas = [x for x in (dados.get("linhas") or []) if isinstance(x, dict) and str(x.get("nome") or "").strip()]
    if not linhas:
        raise HTTPException(400, "Cole pelo menos uma linha com o nome da pessoa.")
    if len(linhas) > 100:
        raise HTTPException(400, "Crie até 100 cartões por vez.")
    ctx.exigir_recurso("paginas")
    _exigir_vaga(ctx, len(linhas))
    prontos, erros = [], []
    for n, linha in enumerate(linhas, 1):                # valida tudo antes de criar: ou vai o lote inteiro, ou nada
        p = json.loads(json.dumps(l["pagina"]))
        p["titulo"] = str(linha["nome"]).strip()
        if str(linha.get("subtitulo") or "").strip():
            p["subtitulo"] = linha["subtitulo"]
        for campo in CAMPOS_LOTE:
            valor = str(linha.get(campo) or "").strip()
            if not valor:
                continue
            botao = next((b for b in p["botoes"] if b["tipo"] == campo), None)
            if botao:
                botao["valor"] = valor
            else:
                p["botoes"].append({"tipo": campo, "valor": valor})
        for b in p["botoes"]:
            b.pop("id", None)                               # cada cartão conta os próprios cliques
        try:
            prontos.append((p["titulo"], paginas.limpar_pagina(p)))
        except HTTPException as e:
            erros.append({"linha": n, "nome": p["titulo"][:60], "erro": e.detail})
    if erros:
        raise HTTPException(400, "Corrija a lista: " + "; ".join(f"linha {e['linha']} ({e['nome']}): {e['erro']}" for e in erros[:5]))
    base, criados = _url_base(request), []
    for titulo, pagina in prontos:
        doc = _copia(l, ctx, titulo)
        doc["pagina"] = pagina
        if dados.get("edicao"):
            doc["chave_edicao"] = secrets.token_urlsafe(24)
        criados.append(_link_publico(_novo_link(doc), base))
    auth.auditar(ctx, "links", f"{len(criados)} cartões criados em lote a partir de {l['codigo']}", request)
    return {"criados": criados}


@app.post("/api/links/{link_id}/edicao")
def link_de_edicao(link_id: int, request: Request, dados: dict = Body(default={}), ctx: Contexto = Depends(contexto)):
    """Link para o dono do cartão editar a própria página, sem conta. `novo` troca o link e invalida o anterior."""
    ctx.exigir_ativa()
    l = _link(ctx, link_id)
    if l.get("tipo") != "pagina":
        raise HTTPException(400, "Só páginas têm link de edição.")
    if dados.get("novo") or not l.get("chave_edicao"):
        db.banco().links.update_one({"_id": link_id}, {"$set": {"chave_edicao": secrets.token_urlsafe(24)}})
        auth.auditar(ctx, "links", f"Link de edição gerado para a página {l['codigo']}", request)
    return _link_publico(db.banco().links.find_one({"_id": link_id}), _url_base(request))


@app.delete("/api/links/{link_id}/edicao")
def revogar_edicao(link_id: int, request: Request, ctx: Contexto = Depends(contexto)):
    ctx.exigir_ativa()
    l = _link(ctx, link_id)
    db.banco().links.update_one({"_id": link_id}, {"$unset": {"chave_edicao": ""}})
    auth.auditar(ctx, "links", f"Link de edição da página {l['codigo']} desligado", request)
    return _link_publico(db.banco().links.find_one({"_id": link_id}), _url_base(request))


def _pagina_do_cliente(codigo: str, request: Request, previa=False) -> dict:
    """Página aberta pelo link de edição: confere a chave que veio no cabeçalho."""
    # a prévia dispara a cada pausa na digitação: tem limite próprio, para não travar o Salvar de quem edita com calma
    auth.limitar(("edicao-previa:" if previa else "edicao:") + auth.ip(request), maximo=2000 if previa else 120, janela=3600)
    chave = request.headers.get("x-chave", "")
    l = db.banco().links.find_one({"codigo": codigo}) if re.fullmatch(r"[a-z0-9]{4,12}", codigo) else None
    if not l or l.get("tipo") != "pagina" or not l.get("chave_edicao") or not secrets.compare_digest(l["chave_edicao"].encode(), chave.encode("utf-8", "replace")):
        raise HTTPException(404, "Este link de edição não vale mais. Peça um novo a quem entregou o cartão.")
    conta = db.banco().contas.find_one({"_id": l["conta_id"]}) or {}
    if not planos.situacao(conta)["pode_usar"]:
        raise HTTPException(403, "Esta página está indisponível no momento.")
    l["_empresa"] = conta.get("nome", "")
    return l


def _foto_do_cliente(l):
    return f"/t/{l['codigo']}/foto?v={len(l['foto']['dados'])}" if l.get("foto") else None


@app.get("/api/publico/pagina/{codigo}")
def pagina_para_editar(codigo: str, request: Request):
    l = _pagina_do_cliente(codigo, request)
    return {"pagina": l["pagina"], "foto_url": _foto_do_cliente(l), "url": f"{_url_base(request)}/t/{codigo}", "empresa": l["_empresa"]}


@app.put("/api/publico/pagina/{codigo}")
def salvar_pagina_do_cliente(codigo: str, request: Request, dados: dict = Body(...)):
    l = _pagina_do_cliente(codigo, request)
    pagina = paginas.limpar_pagina(dados.get("pagina"))
    pagina["captar"], pagina["captar_titulo"] = l["pagina"].get("captar", False), l["pagina"].get("captar_titulo", "Deixe seu contato")
    campos, tirar = {"pagina": pagina, "editado_pelo_cliente_em": db.agora()}, {}
    if "foto" in dados:
        foto = paginas.limpar_foto(dados["foto"])
        if foto:
            campos["foto"] = foto
        else:
            tirar["foto"] = ""
    db.banco().links.update_one({"_id": l["_id"]}, {"$set": campos, **({"$unset": tirar} if tirar else {})})
    auth.auditar(l["conta_id"], "links", f"Página {codigo} editada pelo link de edição", request)
    l = db.banco().links.find_one({"_id": l["_id"]})
    return {"ok": True, "pagina": l["pagina"], "foto_url": _foto_do_cliente(l)}


@app.post("/api/publico/pagina/{codigo}/previa")
def previa_do_cliente(codigo: str, request: Request, dados: dict = Body(...)):
    l = _pagina_do_cliente(codigo, request, previa=True)
    pagina = paginas.limpar_pagina(dados.get("pagina") or {}, tolerante=True)
    pagina["captar"], pagina["captar_titulo"] = l["pagina"].get("captar", False), l["pagina"].get("captar_titulo", "Deixe seu contato")
    return {"html": paginas.html_pagina({"codigo": "previa", "pagina": pagina}, l["_empresa"], previa={"foto": _foto_aceita(dados.get("foto"))})}


@app.delete("/api/links/{link_id}")
def apagar_link(link_id: int, request: Request, ctx: Contexto = Depends(contexto)):
    ctx.exigir("admin")
    l = _link(ctx, link_id)
    b = db.banco()
    b.links.delete_one({"_id": link_id})
    b.toques.delete_many({"link_id": link_id})
    b.toques_etiqueta.delete_many({"link_id": link_id})
    b.contatos.delete_many({"link_id": link_id})
    auth.auditar(ctx, "links", f"Link {l['codigo']} apagado", request)
    return {"ok": True}


def _ultimos_dias(n=30):
    hoje = date.today()
    return [(hoje - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


def _somar(docs, campo, chaves):
    return {k: sum((t.get(campo) or {}).get(k, 0) for t in docs) for k in chaves}


@app.get("/api/links/resumo")
def resumo_links(ctx: Contexto = Depends(contexto)):
    """Leituras de todos os links da conta nos últimos 30 dias."""
    b, dias = db.banco(), _ultimos_dias()
    docs = list(b.toques.find({"conta_id": ctx.conta_id, "dia": {"$gte": dias[0]}}))
    por_dia, por_link = dict.fromkeys(dias, 0), {}
    for t in docs:
        if t["dia"] in por_dia:
            por_dia[t["dia"]] += t.get("n", 0)
            por_link[t["link_id"]] = por_link.get(t["link_id"], 0) + t.get("n", 0)
    nomes = {l["_id"]: l.get("nome") for l in b.links.find({"conta_id": ctx.conta_id}, {"nome": 1})}
    return {"total": sum(por_dia.values()), "dias": [{"dia": d, "n": n} for d, n in por_dia.items()],
            "aparelhos": _somar(docs, "ap", ("android", "ios", "outros")), "origem": _somar(docs, "o", ("nfc", "qr", "link")),
            "mais_lidos": [{"id": k, "nome": nomes.get(k, "Link apagado"), "n": n}
                           for k, n in sorted(por_link.items(), key=lambda x: -x[1])[:5] if n],
            "contatos": b.contatos.count_documents({"conta_id": ctx.conta_id})}


@app.get("/api/links/{link_id}/estatisticas")
def estatisticas_link(link_id: int, ctx: Contexto = Depends(contexto)):
    l = _link(ctx, link_id)
    b, dias = db.banco(), _ultimos_dias()
    docs = list(b.toques.find({"link_id": link_id, "dia": {"$gte": dias[0]}}))
    por_dia = {t["dia"]: t.get("n", 0) for t in docs}
    etiquetas = [{"uid": t["uid"], "n": t["n"], "ultimo": t.get("ultimo")}
                 for t in b.toques_etiqueta.find({"link_id": link_id}).sort("n", -1).limit(50)]
    cliques = l.get("cliques") or {}
    botoes = [{"rotulo": x["rotulo"], "n": cliques.get(x["id"], 0)} for x in (l.get("pagina") or {}).get("botoes", [])]
    if (l.get("pagina") or {}).get("salvar_contato"):
        botoes.append({"rotulo": "Salvar contato", "n": cliques.get("vcard", 0)})
    return {"total": l.get("toques", 0), "ultimo_toque": l.get("ultimo_toque"), "dias": [{"dia": d, "n": por_dia.get(d, 0)} for d in dias],
            "etiquetas": etiquetas, "aparelhos": _somar(docs, "ap", ("android", "ios", "outros")),
            "origem": _somar(docs, "o", ("nfc", "qr", "link")), "horas": [sum((t.get("h") or {}).get(f"{h:02d}", 0) for t in docs) for h in range(24)],
            "botoes": botoes, "contatos": l.get("contatos", 0)}


@app.get("/api/links/{link_id}/contatos")
def contatos_do_link(link_id: int, ctx: Contexto = Depends(contexto)):
    _link(ctx, link_id)
    return [{"id": c["_id"], "nome": c.get("nome"), "telefone": c.get("telefone"), "mensagem": c.get("mensagem"), "em": c.get("em")}
            for c in db.banco().contatos.find({"link_id": link_id}).sort("_id", -1).limit(2000)]


@app.delete("/api/links/{link_id}/contatos/{contato_id}")
def apagar_contato(link_id: int, contato_id: int, request: Request, ctx: Contexto = Depends(contexto)):
    ctx.exigir("admin")
    _link(ctx, link_id)
    if db.banco().contatos.delete_one({"_id": contato_id, "link_id": link_id}).deleted_count:
        db.banco().links.update_one({"_id": link_id}, {"$inc": {"contatos": -1}})
        auth.auditar(ctx, "links", f"Contato {contato_id} apagado", request)
    return {"ok": True}


AVISO = """<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{t} · Tagconecta</title><style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#EDF1EE;color:#12241D;font:16px/1.5 system-ui,sans-serif}}
main{{max-width:420px;padding:24px;text-align:center}}h1{{font-size:22px}}p{{color:#586A61}}
@media (prefers-color-scheme:dark){{body{{background:#0C1613;color:#E7F0EB}}p{{color:#93A69D}}}}</style></head>
<body><main><h1>{t}</h1><p>{m}</p></main></body></html>"""


def _aviso(titulo, mensagem, status):
    return HTMLResponse(AVISO.format(t=titulo, m=mensagem), status_code=status)


def _link_aberto(codigo: str):
    """Link do endereço gravado na etiqueta. Devolve (link, conta, aviso): com aviso, o link não pode ser usado agora."""
    b = db.banco()
    l = b.links.find_one({"codigo": codigo}) if re.fullmatch(r"[a-z0-9]{4,12}", codigo) else None
    if not l:
        return None, None, _aviso("Link não encontrado", "Esta etiqueta aponta para um link que não existe mais.", 404)
    conta = b.contas.find_one({"_id": l["conta_id"]}) or {}
    vencida = config.LINKS_APOS_VENCER != "manter" and not planos.situacao(conta)["pode_usar"]
    if not l.get("ativo", True) or vencida:
        return l, conta, _aviso("Link indisponível", "Este link está pausado no momento. Tente de novo mais tarde.", 410)
    return l, conta, None


@app.get("/t/{codigo}", include_in_schema=False)
def toque(codigo: str, request: Request, u: str = "", q: str = "", s: str = "", ver: str = ""):
    """Endereço gravado na etiqueta: conta o toque e abre a página ou manda para o destino da vez.
    `q` marca quem veio pelo QR Code e `s` quem recebeu o link compartilhado; sem nenhum dos dois, foi a etiqueta."""
    l, conta, aviso = _link_aberto(codigo)
    return aviso or _abrir(l, conta, request, "qr" if q else "link" if s else "nfc", u, ver)


@app.get("/c/{apelido}", include_in_schema=False)
def endereco_proprio(apelido: str, request: Request, ver: str = ""):
    """Endereço próprio da página (para bio, assinatura de e-mail, cartão impresso)."""
    l = db.banco().links.find_one({"apelido": apelido.lower()}) if re.fullmatch(r"[A-Za-z0-9-]{3,40}", apelido) else None
    l, conta, aviso = _link_aberto(l["codigo"] if l else "")
    return aviso or _abrir(l, conta, request, "link", "", ver)


def _abrir(l, conta, request: Request, origem: str, u: str, ver: str):
    b, agora, ua = db.banco(), datetime.now(), request.headers.get("user-agent", "")
    pagina = l.get("tipo") == "pagina"
    destino = None if pagina else paginas.escolher_destino(l, ua, agora)
    if not pagina and not destino:
        return _aviso("Link encerrado", "O prazo deste link terminou.", 410)
    if not ver and not ROBOS.search(ua):   # a conferência do dono (?ver=1), prévias de mensagem e robôs não são leituras
        b.toques.update_one({"link_id": l["_id"], "dia": agora.date().isoformat()},
                            {"$inc": {"n": 1, "ap." + paginas.aparelho(ua): 1, f"h.{agora.hour:02d}": 1, "o." + origem: 1},
                             "$setOnInsert": {"conta_id": l["conta_id"]}}, upsert=True)
        uid = re.sub(r"[^0-9A-Fa-f]", "", u)[:20].upper()
        if uid:
            b.toques_etiqueta.update_one({"link_id": l["_id"], "uid": uid},
                                         {"$inc": {"n": 1}, "$set": {"ultimo": db.agora()}, "$setOnInsert": {"conta_id": l["conta_id"]}}, upsert=True)
        b.links.update_one({"_id": l["_id"]}, {"$inc": {"toques": 1}, "$set": {"ultimo_toque": db.agora()}})
    if pagina:
        return HTMLResponse(paginas.html_pagina(l, conta.get("nome", "")), headers={"Cache-Control": "no-store"})
    return RedirectResponse(destino, status_code=302, headers={"Cache-Control": "no-store"})


@app.get("/t/{codigo}/foto", include_in_schema=False)
def foto_da_pagina(codigo: str):
    l, _conta, aviso = _link_aberto(codigo)
    if aviso or not l.get("foto"):
        raise HTTPException(404, "Sem foto.")
    return Response(bytes(l["foto"]["dados"]), media_type=l["foto"]["tipo"], headers={"Cache-Control": "public, max-age=86400"})


@app.get("/t/{codigo}/contato.vcf", include_in_schema=False)
def contato_da_pagina(codigo: str):
    l, _conta, aviso = _link_aberto(codigo)
    if aviso or l.get("tipo") != "pagina" or not l["pagina"].get("salvar_contato"):
        raise HTTPException(404, "Contato não disponível.")
    return Response(paginas.vcard(l), media_type="text/vcard; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="contato-{codigo}.vcf"', "Cache-Control": "no-store"})


@app.post("/t/{codigo}/b/{botao}", include_in_schema=False)
def clique_no_botao(codigo: str, botao: str, request: Request):
    """Conta o clique em um botão da página (chamado pela própria página, sem dados de quem clicou)."""
    l, _conta, aviso = _link_aberto(codigo)
    ids = {x["id"] for x in ((l or {}).get("pagina") or {}).get("botoes", [])} | {"vcard"}
    if not aviso and botao in ids and not ROBOS.search(request.headers.get("user-agent", "")):
        auth.limitar("clique:" + auth.ip(request), maximo=120, janela=3600)
        db.banco().links.update_one({"_id": l["_id"]}, {"$inc": {"cliques." + botao: 1}})
    return Response(status_code=204)


@app.post("/t/{codigo}/contato", include_in_schema=False)
def deixar_contato(codigo: str, request: Request, dados: dict = Body(...)):
    """Visitante deixa nome e telefone no formulário da página."""
    l, _conta, aviso = _link_aberto(codigo)
    if aviso or l.get("tipo") != "pagina" or not l["pagina"].get("captar"):
        raise HTTPException(404, "Esta página não recebe contatos.")
    if str(dados.get("site") or "").strip():      # campo escondido: só robô preenche
        return {"ok": True}
    auth.limitar("contato:" + auth.ip(request), maximo=6, janela=3600)
    nome, tel = paginas._texto(dados.get("nome"), 80), re.sub(r"[^0-9+() -]", "", str(dados.get("telefone") or ""))[:30].strip()
    if len(nome) < 2 or len(re.sub(r"\D", "", tel)) < 8:
        raise HTTPException(400, "Informe seu nome e um telefone com DDD.")
    b = db.banco()
    if b.contatos.count_documents({"link_id": l["_id"]}) >= 5000:
        raise HTTPException(429, "Esta página não está recebendo contatos no momento.")
    b.contatos.insert_one({"_id": db.proximo_id("contatos"), "link_id": l["_id"], "conta_id": l["conta_id"], "nome": nome,
                           "telefone": tel, "mensagem": paginas._texto(dados.get("mensagem"), 500), "em": db.agora()})
    b.links.update_one({"_id": l["_id"]}, {"$inc": {"contatos": 1}})
    return {"ok": True}


# ---------------------------------------------------------------- dados na nuvem: perfis, inventário, relatórios

def _lista(dados, maximo, nome):
    itens = dados.get("itens") if isinstance(dados, dict) else None
    if not isinstance(itens, list) or len(itens) > maximo:
        raise HTTPException(400, f"{nome}: lista inválida ou com mais de {maximo} itens.")
    return itens


def _guardado(ctx: Contexto, tipo: str) -> dict:
    d = db.banco().dados.find_one({"_id": f"{tipo}:{ctx.conta_id}"}) or {}
    return {"itens": d.get("itens") or [], "atualizado_em": d.get("atualizado_em")}


def _guardar(ctx: Contexto, tipo: str, itens: list):
    db.banco().dados.update_one({"_id": f"{tipo}:{ctx.conta_id}"},
                                {"$set": {"conta_id": ctx.conta_id, "tipo": tipo, "itens": itens, "atualizado_em": db.agora()}}, upsert=True)
    return {"ok": True, "total": len(itens)}


@app.get("/api/perfis")
def perfis(ctx: Contexto = Depends(contexto)):
    return _guardado(ctx, "perfis")


@app.put("/api/perfis")
def salvar_perfis(dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    ctx.exigir_ativa()
    return _guardar(ctx, "perfis", _lista(dados, 300, "Perfis"))


@app.get("/api/inventario")
def inventario(ctx: Contexto = Depends(contexto)):
    return _guardado(ctx, "inventario")


@app.put("/api/inventario")
def salvar_inventario(dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    ctx.exigir_ativa().exigir_recurso("inventario")
    return _guardar(ctx, "inventario", _lista(dados, 5000, "Inventário"))


@app.get("/api/relatorios")
def relatorios(ctx: Contexto = Depends(contexto)):
    return [{"id": r["_id"], "titulo": r.get("titulo"), "em": r.get("em"), "n": r.get("n", 0), "total": r.get("total", 0),
             "falhas": r.get("falhas", 0), "usuario": r.get("usuario")}
            for r in db.banco().relatorios.find({"conta_id": ctx.conta_id}, {"linhas": 0}).sort("_id", -1).limit(60)]


@app.post("/api/relatorios")
def salvar_relatorio(dados: dict = Body(...), ctx: Contexto = Depends(contexto)):
    ctx.exigir_ativa().exigir_recurso("serie")
    cab, linhas = dados.get("cab"), dados.get("linhas")
    if not isinstance(cab, list) or not isinstance(linhas, list) or len(cab) > 60 or len(linhas) > 5000:
        raise HTTPException(400, "Relatório inválido ou grande demais (máximo 5000 linhas).")
    rid = db.proximo_id("relatorios")
    db.banco().relatorios.insert_one({"_id": rid, "conta_id": ctx.conta_id, "usuario": ctx.usuario.get("nome"),
                                      "titulo": str(dados.get("titulo") or "Gravação em série")[:80], "em": db.agora(),
                                      "n": int(dados.get("n") or 0), "total": int(dados.get("total") or 0),
                                      "falhas": int(dados.get("falhas") or 0),
                                      "cab": [str(c)[:60] for c in cab],
                                      "linhas": [[str(v)[:300] for v in l][:60] for l in linhas if isinstance(l, list)]})
    return {"ok": True, "id": rid}


@app.get("/api/relatorios/{relatorio_id}")
def relatorio(relatorio_id: int, ctx: Contexto = Depends(contexto)):
    r = db.banco().relatorios.find_one({"_id": relatorio_id, "conta_id": ctx.conta_id})
    if not r:
        raise HTTPException(404, "Relatório não encontrado.")
    return {"id": r["_id"], "titulo": r.get("titulo"), "em": r.get("em"), "cab": r.get("cab") or [], "linhas": r.get("linhas") or []}


# ---------------------------------------------------------------- painel do administrador da plataforma

@app.get("/api/admin/resumo")
def admin_resumo(_u: dict = Depends(superadmin)):
    b = db.banco()
    contas = [c for c in b.contas.find({}) if not c.get("padrao")]
    por_status, mrr = {}, 0.0
    for c in contas:
        st = planos.situacao(c)["status"]
        por_status[st] = por_status.get(st, 0) + 1
        if c.get("status") == planos.ATIVA:
            mrr += float(planos.PLANOS.get(c.get("plano"), {}).get("preco", 0))
    d30 = (datetime.now() - timedelta(days=30)).replace(microsecond=0)
    mes = date.today().isoformat()[:7]
    return {"contas": len(contas), "por_status": por_status, "mrr": round(mrr, 2),
            "novas_30d": sum(1 for c in contas if (c.get("criado_em") or "") >= d30.isoformat(sep=" ")),
            "usuarios": b.usuarios.count_documents({"ativo": True}), "links": b.links.count_documents({}),
            "toques_30d": sum(t.get("n", 0) for t in b.toques.find({"dia": {"$gte": d30.date().isoformat()}})),
            "recebido_mes": round(sum(float(p.get("valor") or 0) for p in b.pagamentos.find({"data": {"$regex": "^" + mes}})), 2),
            "mercado_pago": pagamentos.configurado()}


@app.get("/api/admin/contas")
def admin_contas(_u: dict = Depends(superadmin)):
    b = db.banco()
    donos = {u["conta_id"]: u for u in b.usuarios.find({"papel": "dono"}, {"senha": 0})}
    out = []
    for c in b.contas.find({}).sort("_id", -1):
        sit, dono = planos.situacao(c), donos.get(c["_id"]) or {}
        out.append({"id": c["_id"], "nome": c.get("nome"), "status": c.get("status"), "situacao": sit["status"],
                    "dias_teste": sit.get("dias_teste"), "plano": c.get("plano"), "teste_ate": c.get("teste_ate"),
                    "criado_em": c.get("criado_em"), "telefone": c.get("telefone"), "padrao": bool(c.get("padrao")),
                    "dono": dono.get("email"), "dono_nome": dono.get("nome"), "ultimo_login": dono.get("ultimo_login"),
                    "uso": _uso(c["_id"]), "toques": sum(l.get("toques", 0) for l in b.links.find({"conta_id": c["_id"]}, {"toques": 1})),
                    "assinatura": (c.get("assinatura") or {}).get("status_mp"),
                    "proximo_pagamento": (c.get("assinatura") or {}).get("proximo_pagamento"),
                    "limites_extra": c.get("limites_extra") or {}, "anotacao": c.get("anotacao") or ""})
    return out


@app.patch("/api/admin/contas/{conta_id}")
def admin_alterar_conta(conta_id: int, request: Request, dados: dict = Body(...), u: dict = Depends(superadmin)):
    c = db.banco().contas.find_one({"_id": conta_id})
    if not c:
        raise HTTPException(404, "Conta não encontrada.")
    campos = {}
    if dados.get("status") in (planos.ATIVA, planos.TESTE, planos.INADIMPLENTE, planos.CANCELADA, planos.BLOQUEADA):
        campos["status"] = dados["status"]
    if dados.get("plano") in planos.PLANOS:
        campos["plano"] = dados["plano"]
    try:
        if dados.get("estender_teste_dias"):
            base = max(datetime.now(), datetime.fromisoformat(c["teste_ate"]) if c.get("teste_ate") else datetime.now())
            campos.update(teste_ate=(base + timedelta(days=int(dados["estender_teste_dias"]))).replace(microsecond=0).isoformat(),
                          status=planos.TESTE)
        for k in ("links", "usuarios"):
            if f"{k}_extra" in dados:
                campos[f"limites_extra.{k}"] = max(0, int(dados[f"{k}_extra"] or 0))
    except (TypeError, ValueError):
        raise HTTPException(400, "Número inválido.") from None
    if "anotacao" in dados:
        campos["anotacao"] = str(dados["anotacao"] or "")[:1000]
    if campos:
        db.banco().contas.update_one({"_id": conta_id}, {"$set": campos})
        auth.auditar(conta_id, "admin", f"Alterado pelo administrador: {', '.join(sorted(campos))}", request, u["_id"])
    return {"ok": True}


@app.post("/api/admin/contas/{conta_id}/redefinir-senha")
def admin_redefinir_senha(conta_id: int, request: Request, u: dict = Depends(superadmin)):
    dono = db.banco().usuarios.find_one({"conta_id": conta_id, "papel": "dono"})
    if not dono:
        raise HTTPException(404, "Dono da conta não encontrado.")
    temp = auth.senha_temporaria()
    db.banco().usuarios.update_one({"_id": dono["_id"]}, {"$set": {"senha": auth.hash_senha(temp), "trocar_senha": True}})
    db.banco().sessoes.delete_many({"usuario_id": dono["_id"]})
    auth.auditar(conta_id, "admin", "Senha do dono redefinida pelo administrador", request, u["_id"])
    return {"email": dono["email"], "senha_temporaria": temp}


@app.get("/api/admin/pagamentos")
def admin_pagamentos(_u: dict = Depends(superadmin)):
    b = db.banco()
    nomes = {c["_id"]: c.get("nome") for c in b.contas.find({}, {"nome": 1})}
    return [{"id": str(p["_id"]), "conta_id": p.get("conta_id"), "conta": nomes.get(p.get("conta_id"), "?"), "valor": p.get("valor"),
             "data": p.get("data"), "origem": p.get("origem"), "obs": p.get("obs", "")}
            for p in b.pagamentos.find({}).sort("data", -1).limit(300)]


@app.post("/api/admin/pagamentos")
def admin_lancar_pagamento(request: Request, dados: dict = Body(...), u: dict = Depends(superadmin)):
    """Lança um pagamento recebido por fora (Pix, boleto) e, se pedido, deixa a conta ativa."""
    try:
        conta_id, valor = int(dados.get("conta_id")), round(float(str(dados.get("valor")).replace(",", ".")), 2)
        data = date.fromisoformat(str(dados.get("data") or date.today().isoformat())).isoformat()
    except (TypeError, ValueError):
        raise HTTPException(400, "Informe a conta, o valor e a data do pagamento.") from None
    b = db.banco()
    if valor <= 0 or not b.contas.find_one({"_id": conta_id}):
        raise HTTPException(400, "Conta ou valor inválido.")
    b.pagamentos.insert_one({"_id": f"manual:{db.proximo_id('pagamentos')}", "conta_id": conta_id, "valor": valor, "data": data,
                             "origem": "manual", "obs": str(dados.get("obs") or "")[:200]})
    if dados.get("ativar"):
        b.contas.update_one({"_id": conta_id}, {"$set": {"status": planos.ATIVA}})
    auth.auditar(conta_id, "admin", f"Pagamento manual de R$ {valor:.2f} lançado", request, u["_id"])
    return {"ok": True}


@app.get("/api/admin/planos")
def admin_planos(_u: dict = Depends(superadmin)):
    planos.carregar(forcar=True)
    uso = {}
    for c in db.banco().contas.find({"padrao": {"$ne": True}}, {"plano": 1, "status": 1}):
        x = uso.setdefault(c.get("plano"), {"ativas": 0, "teste": 0, "outras": 0})
        x["ativas" if c.get("status") == planos.ATIVA else "teste" if c.get("status") == planos.TESTE else "outras"] += 1
    return {"planos": [{"chave": k, **v, "uso": uso.get(k, {"ativas": 0, "teste": 0, "outras": 0})} for k, v in planos.PLANOS.items()],
            "dias_teste": planos.DIAS_TESTE, "plano_teste": planos.PLANO_TESTE, "recursos": planos.RECURSOS,
            "mercado_pago": pagamentos.configurado()}


@app.put("/api/admin/planos")
def admin_salvar_planos(request: Request, dados: dict = Body(...), usuario: dict = Depends(superadmin)):
    try:
        r = planos.salvar(dados)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    resumo = "; ".join(f"{k}: {a:.2f} -> {n:.2f}" for k, (a, n) in r["mudou_preco"].items()) or "sem mudança de preço"
    auth.auditar(None, "planos", f"Tabela de planos alterada ({resumo})", request, usuario["_id"])
    return admin_planos(usuario)


COLECOES_DA_COPIA = ("contas", "usuarios", "links", "toques", "toques_etiqueta", "contatos", "dados", "relatorios",
                     "pagamentos", "auditoria", "sistema", "contadores")


@app.get("/api/admin/copia")
def admin_copia(request: Request, u: dict = Depends(superadmin)):
    """Cópia de segurança do banco inteiro em um arquivo .json.gz (sem as sessões abertas). Guarde em lugar seguro: tem dados dos clientes."""
    import gzip
    from bson import json_util
    b = db.banco()
    existentes = set(b.list_collection_names())
    dados = {"app": "tagconecta", "feita_em": db.agora(),
             "colecoes": {nome: list(b[nome].find({})) for nome in COLECOES_DA_COPIA if nome in existentes}}
    corpo = gzip.compress(json_util.dumps(dados, ensure_ascii=False).encode("utf-8"))
    auth.auditar(u.get("conta_id"), "admin", "Cópia de segurança do banco baixada", request, u["_id"])
    nome = "tagconecta-copia-" + datetime.now().strftime("%Y%m%d-%H%M") + ".json.gz"
    return Response(corpo, media_type="application/gzip", headers={"Content-Disposition": f'attachment; filename="{nome}"', "Cache-Control": "no-store"})


@app.get("/api/admin/auditoria")
def admin_auditoria(_u: dict = Depends(superadmin)):
    b = db.banco()
    nomes = {c["_id"]: c.get("nome") for c in b.contas.find({}, {"nome": 1})}
    return [{"em": a.get("em"), "conta": nomes.get(a.get("conta_id"), "plataforma"), "acao": a.get("acao"), "detalhe": a.get("detalhe"), "ip": a.get("ip")}
            for a in b.auditoria.find({}).sort("em", -1).limit(150)]
