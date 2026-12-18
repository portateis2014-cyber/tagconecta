"""Banco de dados MongoDB (Atlas): contas, usuários, sessões, links dinâmicos, toques e dados da nuvem.

IDs numéricos sequenciais (coleção `contadores`), como no Notaconecta, para manter os endereços simples.
"""
from datetime import datetime

from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument

from . import config

_db = None
OCULTOS = ("_id", "senha")


def agora():
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


def banco():
    global _db
    if _db is None:
        if not config.MONGODB_URI:
            raise RuntimeError("Configure a variável MONGODB_URI com a conexão do MongoDB (ou MONGODB_URI=memoria para testar).")
        if config.MONGODB_URI == "memoria":
            import mongomock  # só para teste local: nada fica gravado
            _db = mongomock.MongoClient()[config.MONGODB_DB]
        else:
            _db = MongoClient(config.MONGODB_URI, serverSelectionTimeoutMS=20000, appname="Tagconecta")[config.MONGODB_DB]
    return _db


def usar(db):
    """Permite injetar outro banco (usado nos testes)."""
    global _db
    _db = db


def iniciar():
    b = banco()
    b.usuarios.create_index("email", unique=True)
    b.usuarios.create_index("conta_id")
    b.contas.create_index("status")
    b.sessoes.create_index("usuario_id")
    b.links.create_index("codigo", unique=True)
    b.links.create_index("conta_id")
    b.toques.create_index([("link_id", ASCENDING), ("dia", ASCENDING)], unique=True)
    b.toques_etiqueta.create_index([("link_id", ASCENDING), ("uid", ASCENDING)], unique=True)
    b.toques.create_index([("conta_id", ASCENDING), ("dia", ASCENDING)])
    b.contatos.create_index([("link_id", ASCENDING), ("_id", DESCENDING)])
    b.links.create_index("apelido", unique=True, sparse=True)
    b.relatorios.create_index([("conta_id", ASCENDING), ("_id", DESCENDING)])
    b.pagamentos.create_index([("conta_id", ASCENDING), ("data", DESCENDING)])
    b.auditoria.create_index([("conta_id", ASCENDING), ("em", DESCENDING)])


def proximo_id(nome):
    r = banco().contadores.find_one_and_update(
        {"_id": nome}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER
    )
    return r["seq"]


def publico(doc):
    if doc is None:
        return None
    d = {k: v for k, v in doc.items() if k not in OCULTOS}
    d["id"] = doc["_id"]
    return d
