"""Assinaturas recorrentes com Mercado Pago (API de preapproval), como no Notaconecta.

Fluxo:
 1. O cliente escolhe o plano: criamos uma assinatura "pending" e devolvemos o init_point (checkout do MP).
 2. Ele paga no Mercado Pago (o MP cobra todo mês automaticamente).
 3. O MP chama o webhook /api/webhooks/mercadopago; consultamos a assinatura na API e atualizamos a conta
    (ativa, inadimplente ou cancelada). Nunca confiamos só no corpo do webhook.

Variáveis de ambiente:
  MP_ACCESS_TOKEN     token de produção da sua aplicação no Mercado Pago (obrigatório para cobrar)
  MP_WEBHOOK_SECRET   assinatura secreta do webhook (recomendado)
  URL_PUBLICA         endereço do sistema
"""
import hashlib
import hmac
import logging
import os
import re

import requests

from . import config, db, planos

log = logging.getLogger("tagconecta")
API = "https://api.mercadopago.com"


def configurado() -> bool:
    return bool(os.getenv("MP_ACCESS_TOKEN"))


def _cab():
    return {"Authorization": f"Bearer {os.environ['MP_ACCESS_TOKEN']}", "Content-Type": "application/json"}


def criar_assinatura(conta: dict, plano_chave: str, email_pagador: str, url_base: str) -> dict:
    plano = planos.PLANOS[plano_chave]
    corpo = {
        "reason": f"Tagconecta - Plano {plano['nome']}",
        "external_reference": f"conta:{conta['_id']}:{plano_chave}",
        "payer_email": email_pagador,
        "auto_recurring": {"frequency": 1, "frequency_type": "months",
                           "transaction_amount": float(plano["preco"]), "currency_id": "BRL"},
        "back_url": f"{config.URL_PUBLICA or url_base}/app#conta",
        "status": "pending",
    }
    r = requests.post(f"{API}/preapproval", json=corpo, headers=_cab(), timeout=30)
    if r.status_code >= 400:
        log.error("Mercado Pago recusou a assinatura: %s %s", r.status_code, r.text[:500])
        raise RuntimeError(f"Mercado Pago recusou a criação da assinatura (HTTP {r.status_code}).")
    j = r.json()
    db.banco().contas.update_one({"_id": conta["_id"]}, {"$set": {
        "assinatura": {"mp_id": j["id"], "status_mp": j.get("status"), "plano": plano_chave,
                       "criada_em": db.agora(), "init_point": j.get("init_point")}}})
    return {"init_point": j.get("init_point"), "id": j["id"]}


def cancelar_assinatura(conta: dict):
    mp_id = (conta.get("assinatura") or {}).get("mp_id")
    if mp_id and configurado():
        r = requests.put(f"{API}/preapproval/{mp_id}", json={"status": "cancelled"}, headers=_cab(), timeout=30)
        if r.status_code >= 400:
            raise RuntimeError(f"Mercado Pago não cancelou a assinatura (HTTP {r.status_code}).")
    db.banco().contas.update_one({"_id": conta["_id"]}, {"$set": {"status": planos.CANCELADA,
                                                                  "assinatura.status_mp": "cancelled"}})


def validar_assinatura_webhook(headers, data_id: str) -> bool:
    """Confere o header x-signature (HMAC-SHA256) conforme a documentação do Mercado Pago."""
    segredo = os.getenv("MP_WEBHOOK_SECRET")
    if not segredo:
        return True  # sem segredo configurado, a validação é feita consultando a API (sempre feita)
    assinatura = headers.get("x-signature", "")
    partes = dict(p.strip().split("=", 1) for p in assinatura.split(",") if "=" in p)
    ts, v1 = partes.get("ts"), partes.get("v1")
    if not ts or not v1:
        return False
    did = data_id.lower() if data_id and data_id.isalnum() else data_id
    manifesto = f"id:{did};request-id:{headers.get('x-request-id', '')};ts:{ts};"
    esperado = hmac.new(segredo.encode(), manifesto.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, v1)


def _aplicar_preapproval(pre: dict):
    ref = pre.get("external_reference") or ""
    if not ref.startswith("conta:"):
        return
    _, conta_id, plano_chave = ref.split(":")
    conta_id = int(conta_id)
    status_mp = pre.get("status")
    novo = {"assinatura.mp_id": pre["id"], "assinatura.status_mp": status_mp,
            "assinatura.proximo_pagamento": (pre.get("next_payment_date") or "")[:10],
            "assinatura.atualizada_em": db.agora()}
    if status_mp == "authorized":
        novo.update(status=planos.ATIVA, plano=plano_chave)
    elif status_mp == "paused":
        novo.update(status=planos.INADIMPLENTE)
    elif status_mp == "cancelled":
        conta = db.banco().contas.find_one({"_id": conta_id}) or {}
        # só cancela a conta se esta for a assinatura vigente (evita cancelar ao trocar de plano)
        if (conta.get("assinatura") or {}).get("mp_id") in (None, pre["id"]):
            novo.update(status=planos.CANCELADA)
    db.banco().contas.update_one({"_id": conta_id}, {"$set": novo})
    db.banco().auditoria.insert_one({"conta_id": conta_id, "usuario_id": None, "acao": "assinatura",
                                     "detalhe": f"Mercado Pago: {status_mp} ({plano_chave})", "em": db.agora()})


def registrar_pagamento(conta_id: int, valor: float, data: str, mp_id: str):
    """Guarda cada mensalidade paga, para o financeiro do painel do administrador."""
    db.banco().pagamentos.update_one({"_id": f"mp:{mp_id}"}, {"$set": {"conta_id": conta_id, "valor": round(valor, 2),
                                                                      "data": data, "origem": "mercadopago"}}, upsert=True)


def processar_webhook(tipo: str, data_id: str):
    if not configurado() or not data_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(data_id)):
        return
    if tipo in ("subscription_preapproval", "preapproval"):
        r = requests.get(f"{API}/preapproval/{data_id}", headers=_cab(), timeout=30)
        if r.ok:
            _aplicar_preapproval(r.json())
    elif tipo == "subscription_authorized_payment":
        r = requests.get(f"{API}/authorized_payments/{data_id}", headers=_cab(), timeout=30)
        if not r.ok:
            return
        pg = r.json()
        pre = requests.get(f"{API}/preapproval/{pg.get('preapproval_id')}", headers=_cab(), timeout=30)
        if not pre.ok:
            return
        _aplicar_preapproval(pre.json())
        ref = pre.json().get("external_reference", "")
        if not ref.startswith("conta:"):
            return
        conta_id = int(ref.split(":")[1])
        status_pg = (pg.get("payment") or {}).get("status")
        if status_pg == "approved":
            registrar_pagamento(conta_id, float(pg.get("transaction_amount") or 0),
                                (pg.get("debit_date") or pg.get("date_created") or db.agora())[:10], str(pg.get("id") or data_id))
        elif status_pg == "rejected":
            db.banco().contas.update_one({"_id": conta_id}, {"$set": {"status": planos.INADIMPLENTE}})
