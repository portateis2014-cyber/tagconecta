"""Autenticação: senhas (PBKDF2-SHA256), sessões por cookie e controle de acesso por conta e papel.

Mesmo desenho do Notaconecta: o cookie guarda um token aleatório e o banco guarda só o hash dele.
"""
import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque

from fastapi import Depends, HTTPException, Request

from . import db, planos

COOKIE = "tc_sessao"
DURACAO_SESSAO = 7 * 24 * 3600
VIDA_MAXIMA_SESSAO = 30 * 24 * 3600  # mesmo em uso, a sessão acaba depois de 30 dias e pede login de novo
ITERACOES = 600_000  # recomendação OWASP para PBKDF2-SHA256
PAPEIS = {"dono": 2, "admin": 1, "operador": 0}
COOKIE_SEGURO = os.getenv("COOKIE_INSEGURO", "").lower() != "true"


# ---------------------------------------------------------------- senhas

def hash_senha(senha: str) -> str:
    sal = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", senha.encode(), sal, ITERACOES)
    return f"pbkdf2_sha256${ITERACOES}${sal.hex()}${h.hex()}"


def conferir_senha(senha: str, guardado: str) -> bool:
    if not isinstance(senha, str):
        return False
    try:
        _, it, sal, h = guardado.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", senha.encode(), bytes.fromhex(sal), int(it))
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, AttributeError):
        return False


COMUNS = {"12345678", "123456789", "1234567890", "senha123", "senha1234", "password1", "qwerty123", "abc12345",
          "mudar123", "admin123", "brasil123", "tagconecta1", "a1b2c3d4", "12345678a", "1q2w3e4r", "q1w2e3r4"}


def validar_senha(senha: str):
    if not isinstance(senha, str) or len(senha) > 200:
        raise HTTPException(400, "Senha inválida.")
    if senha.lower() in COMUNS:
        raise HTTPException(400, "Essa senha é muito comum. Escolha outra.")
    if len(senha or "") < 8:
        raise HTTPException(400, "A senha precisa ter pelo menos 8 caracteres.")
    if senha.isdigit() or senha.isalpha():
        raise HTTPException(400, "Use letras e números na senha.")


_FALSO = None


def gastar_tempo(senha):
    """E-mail inexistente leva o mesmo tempo que senha errada: não dá para descobrir quem tem conta pelo relógio."""
    global _FALSO
    if _FALSO is None:
        _FALSO = hash_senha(secrets.token_hex(8))
    conferir_senha(senha if isinstance(senha, str) else "", _FALSO)


def senha_temporaria() -> str:
    letras = "abcdefghjkmnpqrstuvwxyz"
    return "".join(secrets.choice(letras) for _ in range(6)) + "-" + "".join(secrets.choice("23456789") for _ in range(4))


# ---------------------------------------------------------------- limite de tentativas

_tentativas: dict[str, deque] = defaultdict(deque)


def limitar(chave: str, maximo=10, janela=900):
    agora = time.time()
    if len(_tentativas) > 50_000:  # não deixa a memória crescer sem fim com chaves inventadas
        for k in [k for k, f in list(_tentativas.items()) if not f or agora - f[-1] > janela]:
            _tentativas.pop(k, None)
    fila = _tentativas[chave]
    while fila and agora - fila[0] > janela:
        fila.popleft()
    if len(fila) >= maximo:
        raise HTTPException(429, "Muitas tentativas. Aguarde alguns minutos e tente de novo.")
    fila.append(agora)


# ---------------------------------------------------------------- sessões

def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def criar_sessao(resposta, usuario_id: int, request: Request):
    token = secrets.token_urlsafe(32)
    db.banco().sessoes.insert_one({
        "_id": _h(token), "usuario_id": usuario_id, "criada": time.time(),
        "expira": time.time() + DURACAO_SESSAO, "ip": ip(request),
        "agente": (request.headers.get("user-agent") or "")[:200],
    })
    resposta.set_cookie(COOKIE, token, max_age=DURACAO_SESSAO, httponly=True, samesite="lax",
                        secure=COOKIE_SEGURO, path="/")


def encerrar_sessao(request: Request, resposta):
    token = request.cookies.get(COOKIE)
    if token:
        db.banco().sessoes.delete_one({"_id": _h(token)})
    resposta.delete_cookie(COOKIE, path="/")


def ip(request: Request) -> str:
    """IP real do visitante. No Render o tráfego passa pela Cloudflare, que grava CF-Connecting-IP."""
    if not request:
        return ""
    cf = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf:
        return cf[:64]
    return ((request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")).split(",")[0].strip())[:64]


# ---------------------------------------------------------------- dependências

def usuario_atual(request: Request) -> dict:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Faça login para continuar.")
    s = db.banco().sessoes.find_one({"_id": _h(token)})
    if not s or s["expira"] < time.time() or time.time() - s.get("criada", 0) > VIDA_MAXIMA_SESSAO:
        raise HTTPException(401, "Sessão expirada. Faça login novamente.")
    u = db.banco().usuarios.find_one({"_id": s["usuario_id"], "ativo": True})
    if not u:
        raise HTTPException(401, "Usuário desativado.")
    if s["expira"] - time.time() < DURACAO_SESSAO / 2:  # renova a sessão em uso
        db.banco().sessoes.update_one({"_id": s["_id"]}, {"$set": {"expira": time.time() + DURACAO_SESSAO}})
    return u


class Contexto:
    """Usuário logado + conta dele, com a situação da assinatura e o plano."""

    def __init__(self, usuario: dict, conta: dict):
        self.usuario = usuario
        self.conta = conta
        self.conta_id = conta["_id"]
        self.situacao = planos.situacao(conta)
        self.plano = planos.plano_da_conta(conta)

    def exigir(self, papel_minimo: str):
        if PAPEIS.get(self.usuario.get("papel"), 0) < PAPEIS[papel_minimo]:
            raise HTTPException(403, "Seu usuário não tem permissão para esta ação.")
        return self

    def exigir_recurso(self, recurso: str):
        if not planos.tem(self.plano, recurso):
            melhor = planos.menor_plano_com(recurso)
            raise HTTPException(403, f"{planos.RECURSOS.get(recurso, recurso)} não faz parte do plano {self.plano.get('nome')}."
                                     + (f" Mude para o {melhor} em Conta e plano." if melhor else ""))
        return self

    def exigir_ativa(self):
        if not self.situacao["pode_usar"]:
            raise HTTPException(402, self.situacao["mensagem"])
        return self


def contexto(usuario: dict = Depends(usuario_atual)) -> Contexto:
    conta = db.banco().contas.find_one({"_id": usuario["conta_id"]})
    if not conta:
        raise HTTPException(401, "Conta não encontrada.")
    return Contexto(usuario, conta)


def superadmin(usuario: dict = Depends(usuario_atual)) -> dict:
    if not usuario.get("superadmin"):
        raise HTTPException(403, "Acesso restrito ao administrador da plataforma.")
    return usuario


def auditar(ctx_ou_conta_id, acao: str, detalhe: str = "", request: Request | None = None, usuario_id=None):
    conta_id = getattr(ctx_ou_conta_id, "conta_id", ctx_ou_conta_id)
    if usuario_id is None and hasattr(ctx_ou_conta_id, "usuario"):
        usuario_id = ctx_ou_conta_id.usuario["_id"]
    db.banco().auditoria.insert_one({"conta_id": conta_id, "usuario_id": usuario_id, "acao": acao,
                                     "detalhe": detalhe[:500], "ip": ip(request) if request else None,
                                     "em": db.agora()})
