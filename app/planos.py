"""Planos do SaaS e regras de acesso da conta.

Os planos e preços são editados no painel do administrador e ficam no banco (sistema {"_id": "planos"}).
Sem nada salvo, valem os padrões abaixo (e a variável PLANOS_JSON, se existir).
"""
import json
import math
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta

DIAS_TESTE = int(os.getenv("DIAS_TESTE", "14"))

# O que cada plano libera. Ler e gravar uma etiqueta por vez faz parte de todos.
RECURSOS = {
    "links": "Links dinâmicos com estatísticas",
    "paginas": "Cartão digital e páginas de links",
    "regras": "Destino por aparelho, horário e validade",
    "contatos": "Captação de contatos nas páginas",
    "serie": "Gravação em série e com planilha",
    "inventario": "Inventário de etiquetas",
    "usb": "Leitor USB no computador",
    "equipe": "Vários usuários na conta",
}
TODOS = list(RECURSOS)
VERSAO_RECURSOS = 2   # 2: entraram páginas, regras e contatos
PLANOS = {
    "essencial": {"nome": "Essencial", "preco": 29.90, "usuarios": 1, "links": 25, "recursos": ["links", "paginas", "inventario"],
                  "descricao": "Cartão digital e links que você troca depois, sem regravar a etiqueta."},
    "profissional": {"nome": "Profissional", "preco": 79.90, "usuarios": 3, "links": 300, "recursos": TODOS, "destaque": True,
                     "descricao": "Regras por aparelho e horário, captação de contatos, série, planilha e leitor USB."},
    "empresa": {"nome": "Empresa", "preco": 199.00, "usuarios": 10, "links": 3000, "recursos": TODOS,
                "descricao": "Equipe maior e volume alto de etiquetas e links."},
}
if os.getenv("PLANOS_JSON"):
    PLANOS.update(json.loads(os.environ["PLANOS_JSON"]))

PLANO_TESTE = "profissional"  # limites liberados durante o teste grátis
CAMPOS = ("nome", "preco", "usuarios", "links", "descricao", "oculto", "destaque", "recursos")
_lido = 0.0


def _banco():
    from . import db
    return db.banco()


def carregar(forcar: bool = False):
    """Lê os planos salvos pelo administrador (relê no máximo a cada 60 s)."""
    global _lido, DIAS_TESTE, PLANO_TESTE
    if not forcar and time.time() - _lido < 60:
        return
    _lido = time.time()
    try:
        d = _banco().sistema.find_one({"_id": "planos"})
    except Exception:  # noqa: BLE001
        return
    if not d or not d.get("planos"):
        return
    PLANOS.clear()
    for p in sorted(d["planos"], key=lambda x: x.get("ordem", 0)):
        PLANOS[p["chave"]] = {k: p[k] for k in CAMPOS if k in p}
    DIAS_TESTE = int(d.get("dias_teste") if d.get("dias_teste") is not None else DIAS_TESTE)
    if d.get("plano_teste") in PLANOS:
        PLANO_TESTE = d["plano_teste"]


def atualizar_recursos_salvos():
    """Planos salvos antes de um recurso existir ganham o recurso novo uma vez (depois vale o que o administrador marcar)."""
    d = _banco().sistema.find_one({"_id": "planos"})
    if not d or not d.get("planos") or d.get("versao_recursos", 1) >= VERSAO_RECURSOS:
        return False
    for p in d["planos"]:
        r = list(p.get("recursos") or [])
        if "links" in r:
            r.append("paginas")
        if "serie" in r:
            r += ["regras", "contatos"]
        p["recursos"] = [x for x in TODOS if x in r]
    _banco().sistema.update_one({"_id": "planos"}, {"$set": {"planos": d["planos"], "versao_recursos": VERSAO_RECURSOS}})
    carregar(forcar=True)
    return True


def visiveis(atual: str | None = None) -> dict:
    """Planos oferecidos aos clientes (os ocultos só aparecem para quem já está neles)."""
    carregar()
    return {k: v for k, v in PLANOS.items() if not v.get("oculto") or k == atual}


def _num(v, nome, minimo=0, inteiro=False):
    try:
        n = int(v) if inteiro else round(float(str(v).replace(",", ".")), 2)
    except (TypeError, ValueError):
        raise ValueError(f"{nome} inválido.") from None
    if n < minimo:
        raise ValueError(f"{nome} precisa ser no mínimo {minimo}.")
    return n


def salvar(dados: dict) -> dict:
    """Valida e grava a tabela de planos. Devolve {"mudou_preco": {chave: (antigo, novo)}}."""
    lista = dados.get("planos") or []
    if not lista:
        raise ValueError("Mantenha pelo menos um plano.")
    novos, chaves = [], set()
    for i, p in enumerate(lista):
        nome = (p.get("nome") or "").strip()
        if not nome:
            raise ValueError("Todo plano precisa de um nome.")
        chave = (p.get("chave") or "").strip().lower() or re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()).strip("-")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,30}", chave or ""):
            raise ValueError(f"Código do plano {nome} inválido (use letras minúsculas, números e hífen).")
        if chave in chaves:
            raise ValueError(f"Código {chave} repetido.")
        chaves.add(chave)
        rec = p.get("recursos") if isinstance(p.get("recursos"), list) else TODOS
        novos.append({"chave": chave, "nome": nome[:40], "ordem": i, "preco": _num(p.get("preco"), f"Preço do {nome}"),
                      "usuarios": _num(p.get("usuarios"), f"Usuários do {nome}", 1, True),
                      "links": _num(p.get("links"), f"Links do {nome}", 0, True),
                      "descricao": (p.get("descricao") or "").strip()[:160], "oculto": bool(p.get("oculto")),
                      "destaque": bool(p.get("destaque")), "recursos": [r for r in TODOS if r in rec]})
    carregar(forcar=True)
    em_uso = {c["plano"] for c in _banco().contas.find({"plano": {"$exists": True}}, {"plano": 1}) if c.get("plano")}
    sumidos = (set(PLANOS) & em_uso) - chaves
    if sumidos:
        raise ValueError("Há clientes no plano " + ", ".join(PLANOS[k]["nome"] for k in sumidos) + ". Em vez de excluir, marque como oculto.")
    teste = dados.get("plano_teste") or PLANO_TESTE
    if teste not in chaves:
        raise ValueError("Escolha um plano existente para o período de teste.")
    if not any(not p["oculto"] for p in novos):
        raise ValueError("Deixe pelo menos um plano visível para os clientes.")
    dias = _num(dados.get("dias_teste", DIAS_TESTE), "Dias de teste", 0, True)
    mudou = {p["chave"]: (PLANOS[p["chave"]]["preco"], p["preco"]) for p in novos
             if p["chave"] in PLANOS and float(PLANOS[p["chave"]]["preco"]) != p["preco"]}
    _banco().sistema.update_one({"_id": "planos"}, {"$set": {"planos": novos, "dias_teste": dias, "plano_teste": teste,
                                                            "versao_recursos": VERSAO_RECURSOS,
                                                            "atualizado_em": agora().isoformat()}}, upsert=True)
    carregar(forcar=True)
    return {"mudou_preco": mudou}


# status gravado na conta
ATIVA, TESTE, INADIMPLENTE, CANCELADA, BLOQUEADA = "ativa", "teste", "inadimplente", "cancelada", "bloqueada"


def agora():
    return datetime.now().replace(microsecond=0)


def fim_do_teste():
    return (agora() + timedelta(days=DIAS_TESTE)).isoformat()


def situacao(conta: dict) -> dict:
    """Situação efetiva da conta: libera o uso ou pede a assinatura."""
    status = conta.get("status", TESTE)
    if status == TESTE:
        fim = conta.get("teste_ate")
        restam = math.ceil((datetime.fromisoformat(fim) - agora()).total_seconds() / 86400) if fim else 0
        if restam > 0:
            return {"status": TESTE, "pode_usar": True, "dias_teste": restam,
                    "mensagem": f"Teste grátis: {restam} dia(s) restante(s)."}
        return {"status": "teste_expirado", "pode_usar": False, "dias_teste": 0,
                "mensagem": "Seu teste grátis terminou. Assine um plano para continuar gravando etiquetas."}
    if status == ATIVA:
        return {"status": ATIVA, "pode_usar": True, "mensagem": ""}
    if status == INADIMPLENTE:
        return {"status": INADIMPLENTE, "pode_usar": False,
                "mensagem": "Pagamento pendente. Regularize a assinatura para voltar a gravar etiquetas."}
    if status == BLOQUEADA:
        return {"status": BLOQUEADA, "pode_usar": False, "mensagem": "Conta bloqueada. Fale com o suporte."}
    return {"status": CANCELADA, "pode_usar": False,
            "mensagem": "Assinatura cancelada. Seus perfis e relatórios continuam disponíveis para consulta."}


def plano_da_conta(conta: dict) -> dict:
    carregar()
    chave = conta.get("plano") or PLANO_TESTE
    if conta.get("status") == TESTE or chave not in PLANOS:
        chave = PLANO_TESTE if PLANO_TESTE in PLANOS else next(iter(PLANOS))
    p = dict(PLANOS[chave])
    p["chave"] = chave
    extra = conta.get("limites_extra") or {}
    p["usuarios"] = int(p.get("usuarios", 1)) + int(extra.get("usuarios", 0))
    p["links"] = int(p.get("links", 0)) + int(extra.get("links", 0))
    p["recursos"] = [r for r in TODOS if r in p.get("recursos", TODOS)] if isinstance(p.get("recursos"), list) else list(TODOS)
    return p


def tem(plano: dict, recurso: str) -> bool:
    return recurso in (plano.get("recursos") or [])


def menor_plano_com(recurso: str) -> str:
    """Nome do plano visível mais barato que libera o recurso (para o aviso de mudar de plano)."""
    carregar()
    ok = [p for p in PLANOS.values() if not p.get("oculto") and recurso in (p.get("recursos") or [])]
    return min(ok, key=lambda p: p["preco"])["nome"] if ok else ""
