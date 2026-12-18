"""Cartão digital e páginas de links: o que a etiqueta abre quando o link dinâmico é uma página.

Também ficam aqui as regras inteligentes do link de destino (aparelho, horário e validade).
Tudo o que o cliente digita é validado em `limpar_*` e escapado ao montar o HTML.
"""
import base64
import binascii
import re
import secrets
from datetime import date, datetime
from html import escape
from urllib.parse import quote

from fastapi import HTTPException

# tipo -> (rótulo padrão, ícone)
BOTOES = {
    "whatsapp": "WhatsApp", "telefone": "Ligar", "email": "E-mail", "instagram": "Instagram", "tiktok": "TikTok",
    "link": "Abrir site", "mapa": "Como chegar", "avaliacao": "Avaliar no Google", "pix": "Copiar chave Pix",
}
MAX_BOTOES = 12
MAX_FOTO = 160 * 1024          # bytes da imagem já reduzida pelo app
DIAS = ("seg", "ter", "qua", "qui", "sex", "sab", "dom")


def _texto(v, maximo):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(v or "")).strip()[:maximo]


def _url(v, nome="O endereço") -> str:
    v = str(v or "").strip()
    if v and not re.match(r"https?://", v, re.I):
        v = "https://" + v
    if len(v) > 2000 or not re.fullmatch(r"https?://[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(:\d+)?([/?#][^\s<>\"']*)?", v, re.I):
        raise HTTPException(400, f"{nome} precisa ser um endereço de site válido.")
    return v


def _fone(v, nome) -> str:
    d = re.sub(r"\D", "", str(v or ""))
    if len(d) in (10, 11):           # DDD + número, sem o código do país
        d = "55" + d
    if not 10 <= len(d) <= 15:
        raise HTTPException(400, f"{nome}: informe o número com DDD.")
    return d


def _usuario(v, nome) -> str:
    v = str(v or "").strip()
    v = re.sub(r"^https?://(www\.)?(instagram\.com|tiktok\.com)/", "", v, flags=re.I).strip("/@ ").split("?")[0]
    if not re.fullmatch(r"[A-Za-z0-9._]{1,40}", v):
        raise HTTPException(400, f"{nome}: informe o nome de usuário, como @sualoja.")
    return v


def limpar_botao(b: dict) -> dict:
    tipo = b.get("tipo")
    if tipo not in BOTOES:
        raise HTTPException(400, "Tipo de botão desconhecido.")
    rotulo = _texto(b.get("rotulo"), 40) or BOTOES[tipo]
    v = b.get("valor")
    if tipo in ("whatsapp", "telefone"):
        valor = _fone(v, rotulo)
    elif tipo == "email":
        valor = _texto(v, 200).lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", valor):
            raise HTTPException(400, f"{rotulo}: e-mail inválido.")
    elif tipo in ("instagram", "tiktok"):
        valor = _usuario(v, rotulo)
    elif tipo in ("link", "avaliacao"):
        valor = _url(v, rotulo)
    else:                              # mapa (endereço) e pix (chave ou copia e cola)
        valor = _texto(v, 600)
        if len(valor) < 3:
            raise HTTPException(400, f"{rotulo}: preencha o campo.")
    bid = str(b.get("id") or "")
    return {"id": bid if re.fullmatch(r"[a-z0-9]{6}", bid) else secrets.token_hex(3), "tipo": tipo, "rotulo": rotulo, "valor": valor}


def limpar_pagina(p, tolerante=False) -> dict:
    """`tolerante` é para a prévia do editor: o que ainda está incompleto aparece assim mesmo, em vez de dar erro."""
    if not isinstance(p, dict):
        raise HTTPException(400, "Dados da página inválidos.")
    titulo = _texto(p.get("titulo"), 60)
    if len(titulo) < 2:
        if not tolerante:
            raise HTTPException(400, "Dê um título à página: seu nome ou o nome do negócio.")
        titulo = titulo or "Seu nome ou negócio"
    cor = str(p.get("cor") or "#0B7A55")
    botoes = p.get("botoes") if isinstance(p.get("botoes"), list) else []
    if len(botoes) > MAX_BOTOES:
        raise HTTPException(400, f"A página aceita até {MAX_BOTOES} botões.")
    limpos = []
    for b in botoes:
        if not isinstance(b, dict):
            continue
        try:
            limpos.append(limpar_botao(b))
        except HTTPException:
            if not tolerante:
                raise
            tipo = b.get("tipo") if b.get("tipo") in BOTOES else "link"
            limpos.append({"id": secrets.token_hex(3), "tipo": tipo, "rotulo": _texto(b.get("rotulo"), 40) or BOTOES[tipo], "valor": ""})
    ids = set()
    for b in limpos:                   # ids repetidos confundiriam a contagem de cliques
        if b["id"] in ids:
            b["id"] = secrets.token_hex(3)
        ids.add(b["id"])
    return {"titulo": titulo, "subtitulo": _texto(p.get("subtitulo"), 80), "sobre": _texto(p.get("sobre"), 400),
            "cor": cor if re.fullmatch(r"#[0-9A-Fa-f]{6}", cor) else "#0B7A55", "botoes": limpos,
            "salvar_contato": bool(p.get("salvar_contato")), "captar": bool(p.get("captar")),
            "captar_titulo": _texto(p.get("captar_titulo"), 60) or "Deixe seu contato"}


def limpar_foto(v):
    """Aceita a imagem reduzida pelo app (data URL). Devolve None para tirar a foto."""
    if not v:
        return None
    m = re.fullmatch(r"data:(image/(?:jpeg|png|webp));base64,([A-Za-z0-9+/=]+)", str(v))
    if not m:
        raise HTTPException(400, "Foto inválida. Use uma imagem JPG, PNG ou WebP.")
    try:
        dados = base64.b64decode(m.group(2), validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "Foto inválida.") from None
    if len(dados) > MAX_FOTO:
        raise HTTPException(400, "A foto ficou grande demais. Escolha uma imagem menor.")
    return {"tipo": m.group(1), "dados": dados}


def _hora(v, nome) -> str:
    v = str(v or "").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
        raise HTTPException(400, f"{nome}: use o formato 08:00.")
    return v


def limpar_regras(r) -> dict:
    """Regras do link de destino. Campos vazios ficam de fora."""
    if not isinstance(r, dict):
        return {}
    limpo = {}
    for k, nome in (("ios", "Destino no iPhone"), ("android", "Destino no Android"), ("destino_fim", "Destino depois da validade")):
        if str(r.get(k) or "").strip():
            limpo[k] = _url(r[k], nome)
    fora = r.get("fora") if isinstance(r.get("fora"), dict) else {}
    if str(fora.get("destino") or "").strip():
        dias = [d for d in DIAS if d in (fora.get("dias") or [])]
        de, ate = _hora(fora.get("de"), "Abre às"), _hora(fora.get("ate"), "Fecha às")
        if de >= ate:
            raise HTTPException(400, "O horário de fechar precisa ser depois do horário de abrir.")
        if not dias:
            raise HTTPException(400, "Marque pelo menos um dia de funcionamento.")
        limpo["fora"] = {"de": de, "ate": ate, "dias": dias, "destino": _url(fora["destino"], "Destino fora do horário")}
    if str(r.get("valido_ate") or "").strip():
        try:
            limpo["valido_ate"] = date.fromisoformat(str(r["valido_ate"]).strip()).isoformat()
        except ValueError:
            raise HTTPException(400, "Data de validade inválida.") from None
    return limpo


def aparelho(ua: str) -> str:
    ua = ua or ""
    return "ios" if re.search(r"iPhone|iPad|iPod", ua) else "android" if "Android" in ua else "outros"


def escolher_destino(link: dict, ua: str, agora: datetime):
    """Destino do toque segundo as regras. None = link encerrado (passou da validade, sem destino de reserva)."""
    r = link.get("regras") or {}
    if r.get("valido_ate") and agora.date().isoformat() > r["valido_ate"]:
        return r.get("destino_fim")
    fora = r.get("fora")
    if fora:
        aberto = DIAS[agora.weekday()] in fora["dias"] and fora["de"] <= agora.strftime("%H:%M") < fora["ate"]
        if not aberto:
            return fora["destino"]
    return r.get(aparelho(ua)) or link.get("destino")


def url_botao(b: dict) -> str:
    t, v = b["tipo"], b["valor"]
    if t == "whatsapp":
        return "https://wa.me/" + v
    if t == "telefone":
        return "tel:+" + v
    if t == "email":
        return "mailto:" + v
    if t == "instagram":
        return "https://instagram.com/" + v
    if t == "tiktok":
        return "https://www.tiktok.com/@" + v
    if t == "mapa":
        return "https://www.google.com/maps/search/?api=1&query=" + quote(v)
    return v                           # link e avaliacao; pix não tem endereço (copia a chave)


def vcard(link: dict) -> str:
    p = link["pagina"]

    def esc(v):
        return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")

    linhas = ["BEGIN:VCARD", "VERSION:3.0", "N:" + esc(p["titulo"]) + ";;;;", "FN:" + esc(p["titulo"])]
    if p.get("subtitulo"):
        linhas.append("TITLE:" + esc(p["subtitulo"]))
    if p.get("sobre"):
        linhas.append("NOTE:" + esc(p["sobre"]))
    for b in p["botoes"]:
        if b["tipo"] in ("whatsapp", "telefone"):
            linhas.append("TEL;TYPE=CELL:+" + b["valor"])
        elif b["tipo"] == "email":
            linhas.append("EMAIL:" + esc(b["valor"]))
        elif b["tipo"] == "mapa":
            linhas.append("ADR:;;" + esc(b["valor"]) + ";;;;")
        elif b["tipo"] in ("link", "instagram", "tiktok"):
            linhas.append("URL:" + esc(url_botao(b)))
    linhas.append("END:VCARD")
    return "\r\n".join(linhas) + "\r\n"


ICONES = {
    "whatsapp": '<path d="M12 3a9 9 0 0 0-7.7 13.6L3 21l4.5-1.2A9 9 0 1 0 12 3Z"/><path d="M9 8.5c0 3 2.5 5.5 5.5 6.5l1.5-1.5-2-1-1 .8a4 4 0 0 1-2.3-2.3l.8-1-1-2Z"/>',
    "telefone": '<path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2Z"/>',
    "email": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
    "instagram": '<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.5" cy="6.5" r=".6" fill="currentColor"/>',
    "tiktok": '<path d="M14 3v11.5a3.5 3.5 0 1 1-3.5-3.5"/><path d="M14 3c.3 2.6 2 4.4 4.5 4.6"/>',
    "link": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
    "mapa": '<path d="M12 21s7-6.2 7-11a7 7 0 0 0-14 0c0 4.8 7 11 7 11Z"/><circle cx="12" cy="10" r="2.5"/>',
    "avaliacao": '<path d="m12 3 2.7 5.6 6.1.8-4.5 4.3 1.1 6.1L12 16.9 6.6 19.8l1.1-6.1L3.2 9.4l6.1-.8Z"/>',
    "pix": '<path d="m12 3 3.5 3.5L12 10 8.5 6.5Z"/><path d="m12 14 3.5 3.5L12 21l-3.5-3.5Z"/><path d="m6.5 8.5 3.5 3.5-3.5 3.5L3 12Z"/><path d="m17.5 8.5 3.5 3.5-3.5 3.5L14 12Z"/>',
    "contato": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
}


def _ic(nome):
    return f'<svg viewBox="0 0 24 24" aria-hidden="true">{ICONES[nome]}</svg>'


def _claro(cor: str) -> bool:
    r, g, b = (int(cor[i:i + 2], 16) for i in (1, 3, 5))
    return (0.299 * r + 0.587 * g + 0.114 * b) > 165


MODELO = """<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><meta name="theme-color" content="{cor}"><title>{titulo}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;background:#F1F4F2;color:#12241D;font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}}
.topo{{background:{cor};height:152px}}main{{max-width:460px;margin:-84px auto 0;padding:0 18px 40px}}
.cartao{{background:#fff;border-radius:22px;padding:22px 20px 20px;box-shadow:0 10px 30px rgba(18,36,29,.10);text-align:center}}
.foto{{width:108px;height:108px;border-radius:50%;object-fit:cover;border:4px solid #fff;margin:-76px auto 10px;display:block;background:#DDE5E0}}
.letra{{width:108px;height:108px;border-radius:50%;border:4px solid #fff;margin:-76px auto 10px;display:grid;place-items:center;background:{cor};color:{sobre_cor};font-size:44px;font-weight:700}}
h1{{font-size:24px;line-height:1.2;margin:0 0 2px;text-wrap:balance}}.sub{{color:#586A61;margin:0}}.sobre{{margin:12px 0 0;color:#33453C;white-space:pre-line}}
.botoes{{display:flex;flex-direction:column;gap:10px;margin-top:18px}}
.b{{display:flex;align-items:center;gap:12px;min-height:54px;padding:10px 16px;border-radius:14px;border:1.5px solid #D5DED9;background:#fff;color:#12241D;
font:inherit;font-weight:600;text-decoration:none;text-align:left;cursor:pointer;width:100%}}
.b svg{{width:24px;height:24px;flex:none;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}}
.b.pri{{background:{cor};border-color:{cor};color:{sobre_cor}}}.b:active{{transform:scale(.99)}}.b:focus-visible,input:focus-visible,textarea:focus-visible{{outline:3px solid {cor};outline-offset:2px}}
form{{margin-top:22px;text-align:left;border-top:1px solid #E3E9E5;padding-top:18px}}h2{{font-size:18px;margin:0 0 10px}}
label{{display:block;font-size:14px;font-weight:600;margin:10px 0 4px}}input,textarea{{width:100%;font:inherit;padding:12px;border:1.5px solid #C9D3CD;border-radius:12px;background:#fff;color:inherit}}
textarea{{min-height:84px;resize:vertical}}.nota{{font-size:13px;color:#586A61;margin:10px 0}}.ok{{font-weight:600;margin:12px 0 0}}.hp{{position:absolute;left:-9999px}}
.pe{{text-align:center;font-size:13px;color:#6C7C74;margin-top:18px}}.pe a{{color:inherit}}
.comp{{display:block;margin:16px auto 0;padding:10px 18px;border:0;background:none;color:inherit;font:inherit;font-weight:600;text-decoration:underline;cursor:pointer;border-radius:10px}}
@media (prefers-color-scheme:dark){{body{{background:#0C1613;color:#E7F0EB}}.cartao{{background:#15221D;box-shadow:none}}.sub,.nota,.pe{{color:#93A69D}}.sobre{{color:#C5D2CB}}
.b{{background:#15221D;border-color:#2B3B34;color:#E7F0EB}}.b.pri{{background:{cor};border-color:{cor};color:{sobre_cor}}}form{{border-color:#2B3B34}}input,textarea{{background:#0F1A16;border-color:#34463E}}
.foto,.letra{{border-color:#15221D}}}}
</style></head><body><div class="topo"></div><main><div class="cartao">
{foto}<h1>{titulo}</h1>{sub}{sobre}
<div class="botoes">{botoes}</div>{captar}
</div>{compartilhar}<p class="pe">Página criada com <a href="/">Tagconecta</a></p></main>
{script}</body></html>"""

SCRIPT = """<script>
var C="__CODIGO__";
function conta(id){try{navigator.sendBeacon("/t/"+C+"/b/"+id)}catch(e){}}
document.querySelectorAll("[data-b]").forEach(function(el){el.addEventListener("click",function(){conta(el.dataset.b);
 if(el.dataset.pix){var t=el.querySelector("span"),o=t.textContent;(navigator.clipboard?navigator.clipboard.writeText(el.dataset.pix):Promise.reject()).then(function(){t.textContent="Chave Pix copiada"},function(){window.prompt("Copie a chave Pix:",el.dataset.pix)});setTimeout(function(){t.textContent=o},2500)}})});
var cp=document.getElementById("comp");if(cp)cp.addEventListener("click",function(){var u=location.origin+"/t/"+C+"?s=1",o=cp.textContent;
 if(navigator.share){navigator.share({title:document.title,url:u}).catch(function(){});return}
 (navigator.clipboard?navigator.clipboard.writeText(u):Promise.reject()).then(function(){cp.textContent="Link copiado"},function(){window.prompt("Copie o link:",u)});setTimeout(function(){cp.textContent=o},2500)});
var f=document.getElementById("f");if(f)f.addEventListener("submit",function(e){e.preventDefault();var b=f.querySelector("button"),m=document.getElementById("m");b.disabled=true;
 fetch("/t/"+C+"/contato",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({nome:f.nome.value,telefone:f.telefone.value,mensagem:f.mensagem.value,site:f.site.value})})
 .then(function(r){return r.json().then(function(d){if(!r.ok)throw new Error(d.detail||"Não foi possível enviar.");f.reset();m.textContent="Recebido. Obrigado pelo contato!"})})
 .catch(function(err){m.textContent=err.message}).then(function(){b.disabled=false})});
</script>"""
# na prévia do editor nada é clicável e nada é contado
INERTE = "<style>a,button,input,textarea{pointer-events:none}</style>"


def html_pagina(link: dict, empresa: str, previa=None) -> str:
    """Monta a página. `previa` (dict com "foto") é a prévia do editor: mesma página, sem script e sem cliques."""
    p, cod = link["pagina"], link["codigo"]
    cor = p.get("cor") or "#0B7A55"
    partes = []
    primeiro = True
    for b in p["botoes"]:
        cls = "b pri" if primeiro else "b"
        primeiro = False
        dentro = f'{_ic(b["tipo"])}<span>{escape(b["rotulo"])}</span>'
        if b["tipo"] == "pix":
            partes.append(f'<button class="{cls}" type="button" data-b="{b["id"]}" data-pix="{escape(b["valor"], quote=True)}">{dentro}</button>')
        else:
            partes.append(f'<a class="{cls}" href="{escape(url_botao(b), quote=True)}" data-b="{b["id"]}" rel="noopener">{dentro}</a>')
    if p.get("salvar_contato"):
        partes.append(f'<a class="b" href="/t/{cod}/contato.vcf" data-b="vcard">{_ic("contato")}<span>Salvar contato</span></a>')
    captar = ""
    if p.get("captar"):
        captar = (f'<form id="f"><h2>{escape(p.get("captar_titulo") or "Deixe seu contato")}</h2>'
                  '<label for="nome">Seu nome</label><input id="nome" name="nome" autocomplete="name" required maxlength="80">'
                  '<label for="telefone">WhatsApp ou telefone</label><input id="telefone" name="telefone" type="tel" autocomplete="tel" inputmode="tel" required maxlength="30">'
                  '<label for="mensagem">Mensagem (opcional)</label><textarea id="mensagem" name="mensagem" maxlength="500"></textarea>'
                  '<div class="hp" aria-hidden="true"><label for="site">Não preencha</label><input id="site" name="site" tabindex="-1" autocomplete="off"></div>'
                  f'<p class="nota">Ao enviar, você concorda em compartilhar estes dados com {escape(empresa or p["titulo"])}, que responde por eles.</p>'
                  '<button class="b pri" type="submit" style="justify-content:center">Enviar</button><p class="ok" id="m" role="status"></p></form>')
    origem = (previa.get("foto") if previa is not None else f'/t/{cod}/foto?v={len(link["foto"]["dados"])}' if link.get("foto") else None)
    foto = (f'<img class="foto" src="{escape(origem, quote=True)}" alt="">' if origem
            else f'<div class="letra" aria-hidden="true">{escape(p["titulo"][:1].upper())}</div>')
    html = MODELO.format(cor=cor, sobre_cor="#12241D" if _claro(cor) else "#fff", titulo=escape(p["titulo"]),
                         sub=f'<p class="sub">{escape(p["subtitulo"])}</p>' if p.get("subtitulo") else "",
                         sobre=f'<p class="sobre">{escape(p["sobre"])}</p>' if p.get("sobre") else "",
                         botoes="".join(partes), captar=captar, foto=foto,
                         compartilhar='<button class="comp" id="comp" type="button">Compartilhar este cartão</button>',
                         script=INERTE if previa is not None else SCRIPT.replace("__CODIGO__", cod))
    if previa is not None:             # na prévia dá para rolar, mas o teclado não entra nos botões (o texto do cliente já está escapado)
        for tag in ("<a ", "<button ", "<input ", "<textarea "):
            html = html.replace(tag, tag + 'tabindex="-1" ')
    return html
