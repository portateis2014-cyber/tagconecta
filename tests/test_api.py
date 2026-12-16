"""Testes da API do Tagconecta com banco em memória (mongomock).  Rodar:  python -m pytest -q"""
import os
from datetime import datetime, timedelta

os.environ.update(MONGODB_URI="memoria", COOKIE_INSEGURO="true", SUPERADMIN_EMAIL="admin@teste.com", SUPERADMIN_SENHA="troque-esta1")

import mongomock
import pytest
from fastapi.testclient import TestClient

from app import auth, db, main, planos

H = {"X-TC": "1"}


@pytest.fixture()
def app_limpo():
    db.usar(mongomock.MongoClient()["teste"])
    auth._tentativas.clear()
    planos.PLANOS.clear()
    planos.PLANOS.update({
        "essencial": {"nome": "Essencial", "preco": 29.9, "usuarios": 1, "links": 2, "recursos": ["links", "inventario"]},
        "profissional": {"nome": "Profissional", "preco": 79.9, "usuarios": 2, "links": 3, "recursos": list(planos.RECURSOS), "destaque": True},
        "empresa": {"nome": "Empresa", "preco": 199.0, "usuarios": 10, "links": 3000, "recursos": list(planos.RECURSOS)}})
    planos.PLANO_TESTE, planos.DIAS_TESTE, planos._lido = "profissional", 14, 0.0
    with TestClient(main.app) as c:
        yield c


def conta(c, email="ana@loja.com", empresa="Loja da Ana"):
    r = c.post("/api/auth/cadastro", headers=H, json={"nome": "Ana Souza", "empresa": empresa, "email": email, "senha": "segredo123", "aceite": True})
    assert r.status_code == 200, r.text
    return r


def novo(app):
    return TestClient(app)


def test_cadastro_login_e_protecoes(app_limpo):
    c = app_limpo
    assert c.get("/api/eu").status_code == 401
    assert c.post("/api/auth/cadastro", json={}).status_code == 403                       # sem o cabeçalho X-TC
    assert c.post("/api/auth/cadastro", headers=H, json={"nome": "Ana Souza", "empresa": "Loja", "email": "a@b.com", "senha": "12345678", "aceite": True}).status_code == 400
    assert c.post("/api/auth/cadastro", headers=H, json={"nome": "Ana Souza", "empresa": "Loja", "email": "a@b.com", "senha": "segredo123"}).status_code == 400
    conta(c)
    eu = c.get("/api/eu").json()
    assert eu["usuario"]["papel"] == "dono" and eu["situacao"]["status"] == "teste" and eu["situacao"]["dias_teste"] == 14
    assert eu["plano"]["chave"] == "profissional" and "serie" in eu["plano"]["recursos"]
    assert c.post("/api/auth/cadastro", headers=H, json={"nome": "Ana Souza", "empresa": "Outra", "email": "ana@loja.com", "senha": "segredo123", "aceite": True}).status_code == 409
    assert c.post("/api/auth/sair", headers=H).status_code == 200 and c.get("/api/eu").status_code == 401
    assert c.post("/api/auth/entrar", headers=H, json={"email": "ana@loja.com", "senha": "errada123"}).status_code == 401
    assert c.post("/api/auth/entrar", headers=H, json={"email": "ninguem@x.com", "senha": "segredo123"}).status_code == 401
    r = c.post("/api/auth/entrar", headers=H, json={"email": "ANA@loja.com ", "senha": "segredo123"})
    assert r.status_code == 200 and r.json()["redirecionar"] == "/app"
    assert "senha" not in str(c.get("/api/usuarios").json())
    assert c.post("/api/auth/senha", headers=H, json={"atual": "errada", "nova": "outra1234"}).status_code == 400
    assert c.post("/api/auth/senha", headers=H, json={"atual": "segredo123", "nova": "outra1234"}).status_code == 200
    assert c.get("/api/eu").status_code == 200
    r = c.get("/api/eu")
    assert "frame-ancestors" in r.headers["content-security-policy"] and r.headers["cache-control"] == "no-store"


def test_paginas(app_limpo):
    c = app_limpo
    for p in ("/", "/entrar", "/cadastro", "/termos"):
        assert c.get(p).status_code == 200, p
    assert c.get("/app", follow_redirects=False).headers["location"] == "/entrar"
    assert c.get("/admin", follow_redirects=False).status_code in (302, 307)
    conta(c)
    assert "Tagconecta" in c.get("/app").text
    assert c.get("/manifest.webmanifest").json()["start_url"] == "/app"
    assert "tagconecta-app" in c.get("/sw.js").text and c.get("/qrcode.js").status_code == 200
    assert c.get("/ponte/tagconecta_ponte.py").status_code == 200 and c.get("/ponte/outro.py").status_code == 404
    assert c.get("/api/publico/planos").json()["dias_teste"] == 14


def test_links_dinamicos(app_limpo):
    c = app_limpo
    conta(c)
    assert c.post("/api/links", headers=H, json={"nome": "Cardápio", "destino": "javascript:alert(1)"}).status_code == 400
    assert c.post("/api/links", headers=H, json={"nome": "", "destino": "https://a.com"}).status_code == 400
    l = c.post("/api/links", headers=H, json={"nome": "Cardápio", "destino": "https://loja.com/cardapio"}).json()
    assert l["url"].endswith("/t/" + l["codigo"]) and len(l["codigo"]) == 6
    anon = novo(main.app)
    r = anon.get(f"/t/{l['codigo']}", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://loja.com/cardapio"
    anon.get(f"/t/{l['codigo']}?u=04:a2:2b:6a", follow_redirects=False)
    anon.get(f"/t/{l['codigo']}?u=04A22B6A", follow_redirects=False)
    assert anon.get("/t/naoexiste", follow_redirects=False).status_code == 404
    assert anon.get("/t/..%2F..", follow_redirects=False).status_code == 404
    c.patch(f"/api/links/{l['id']}", headers=H, json={"destino": "https://loja.com/novo"})
    assert anon.get(f"/t/{l['codigo']}", follow_redirects=False).headers["location"] == "https://loja.com/novo"
    e = c.get(f"/api/links/{l['id']}/estatisticas").json()
    assert e["total"] == 4 and e["dias"][-1]["n"] == 4 and e["etiquetas"] == [{"uid": "04A22B6A", "n": 2, "ultimo": e["etiquetas"][0]["ultimo"]}]
    c.patch(f"/api/links/{l['id']}", headers=H, json={"ativo": False})
    assert anon.get(f"/t/{l['codigo']}", follow_redirects=False).status_code == 410
    # limite do plano (3 no teste) e isolamento entre contas
    for i in range(2):
        assert c.post("/api/links", headers=H, json={"nome": f"L{i}", "destino": "https://a.com"}).status_code == 200
    assert c.post("/api/links", headers=H, json={"nome": "demais", "destino": "https://a.com"}).status_code == 403
    outra = novo(main.app)
    conta(outra, "bia@outra.com", "Outra")
    assert outra.get("/api/links").json() == []
    assert outra.patch(f"/api/links/{l['id']}", headers=H, json={"destino": "https://mal.com"}).status_code == 404
    assert outra.get(f"/api/links/{l['id']}/estatisticas").status_code == 404
    assert outra.delete(f"/api/links/{l['id']}", headers=H).status_code == 404
    assert c.delete(f"/api/links/{l['id']}", headers=H).status_code == 200 and len(c.get("/api/links").json()) == 2


def test_nuvem_usuarios_e_teste_vencido(app_limpo):
    c = app_limpo
    conta(c)
    assert c.put("/api/perfis", headers=H, json={"itens": [{"nome": "Cartão", "itens": []}]}).json()["total"] == 1
    assert c.get("/api/perfis").json()["itens"][0]["nome"] == "Cartão"
    assert c.put("/api/perfis", headers=H, json={"itens": "x"}).status_code == 400
    assert c.put("/api/inventario", headers=H, json={"itens": [{"serial": "04:aa"}]}).status_code == 200
    r = c.post("/api/relatorios", headers=H, json={"titulo": "Lote 1", "cab": ["linha", "serie"], "linhas": [[1, "04:aa"], [2, "04:bb"]], "n": 2, "total": 2})
    assert c.get(f"/api/relatorios/{r.json()['id']}").json()["linhas"][1] == ["2", "04:bb"] and c.get("/api/relatorios").json()[0]["n"] == 2
    # equipe: o plano de teste permite 2 usuários
    assert c.post("/api/usuarios", headers=H, json={"nome": "Beto Lima", "email": "beto@loja.com", "senha": "senha4567"}).status_code == 200
    assert c.post("/api/usuarios", headers=H, json={"nome": "Caio Lima", "email": "caio@loja.com", "senha": "senha4567"}).status_code == 403
    beto = novo(main.app)
    assert beto.post("/api/auth/entrar", headers=H, json={"email": "beto@loja.com", "senha": "senha4567"}).json()["trocar_senha"] is True
    assert beto.get("/api/perfis").json()["itens"][0]["nome"] == "Cartão"          # mesma conta
    assert beto.post("/api/usuarios", headers=H, json={"nome": "Dani Lima", "email": "d@loja.com", "senha": "senha4567"}).status_code == 403   # operador
    assert beto.post("/api/assinatura/assinar", headers=H, json={"plano": "empresa"}).status_code == 403
    uid = [u for u in c.get("/api/usuarios").json() if u["email"] == "beto@loja.com"][0]["id"]
    assert c.delete(f"/api/usuarios/{uid}", headers=H).status_code == 200 and beto.get("/api/eu").status_code == 401
    # assinatura sem Mercado Pago configurado vira pedido manual
    a = c.get("/api/assinatura").json()
    assert a["mercado_pago"] is False and set(a["planos"]) == {"essencial", "profissional", "empresa"}
    assert c.post("/api/assinatura/assinar", headers=H, json={"plano": "empresa"}).json()["manual"] is True
    assert c.post("/api/assinatura/assinar", headers=H, json={"plano": "inexistente"}).status_code == 400
    # teste vencido: bloqueia gravações na nuvem e pausa os links
    l = c.post("/api/links", headers=H, json={"nome": "Site", "destino": "https://a.com"}).json()
    db.banco().contas.update_many({}, {"$set": {"teste_ate": (datetime.now() - timedelta(days=1)).isoformat()}})
    assert c.get("/api/eu").json()["situacao"]["status"] == "teste_expirado"
    assert c.put("/api/perfis", headers=H, json={"itens": []}).status_code == 402
    assert c.post("/api/links", headers=H, json={"nome": "x2", "destino": "https://a.com"}).status_code == 402
    assert c.get("/api/perfis").status_code == 200                                 # consulta continua
    assert novo(main.app).get(f"/t/{l['codigo']}", follow_redirects=False).status_code == 410
    # plano Essencial não tem gravação em série nem equipe
    db.banco().contas.update_many({"padrao": {"$ne": True}}, {"$set": {"status": "ativa", "plano": "essencial"}})
    assert c.post("/api/relatorios", headers=H, json={"cab": [], "linhas": []}).status_code == 403
    assert "Profissional" in c.post("/api/usuarios", headers=H, json={"nome": "Eva Lima", "email": "e@loja.com", "senha": "senha4567"}).json()["detail"]
    assert novo(main.app).get(f"/t/{l['codigo']}", follow_redirects=False).status_code == 302


def test_painel_do_administrador(app_limpo):
    c = app_limpo
    conta(c)
    for rota in ("/api/admin/resumo", "/api/admin/contas", "/api/admin/planos", "/api/admin/pagamentos", "/api/admin/auditoria"):
        assert c.get(rota).status_code == 403, rota
    adm = novo(main.app)
    r = adm.post("/api/auth/entrar", headers=H, json={"email": "admin@teste.com", "senha": "troque-esta1", "admin": True})
    assert r.json()["redirecionar"] == "/admin" and r.json()["trocar_senha"] is True
    res = adm.get("/api/admin/resumo").json()
    assert res["contas"] == 1 and res["por_status"] == {"teste": 1} and res["mrr"] == 0
    contas = adm.get("/api/admin/contas").json()
    cli = [x for x in contas if not x["padrao"]][0]
    assert cli["dono"] == "ana@loja.com" and cli["dias_teste"] == 14
    assert adm.patch(f"/api/admin/contas/{cli['id']}", headers=H, json={"status": "ativa", "plano": "essencial", "links_extra": 5, "anotacao": "pagou por Pix"}).status_code == 200
    eu = c.get("/api/eu").json()
    assert eu["situacao"]["status"] == "ativa" and eu["plano"]["chave"] == "essencial" and eu["plano"]["links"] == 7
    assert adm.get("/api/admin/resumo").json()["mrr"] == 29.9
    assert adm.post("/api/admin/pagamentos", headers=H, json={"conta_id": cli["id"], "valor": "29,90", "data": "2026-12-15", "obs": "Pix"}).status_code == 200
    assert adm.get("/api/admin/pagamentos").json()[0]["valor"] == 29.9
    assert adm.patch(f"/api/admin/contas/{cli['id']}", headers=H, json={"estender_teste_dias": 7}).status_code == 200
    assert c.get("/api/eu").json()["situacao"]["dias_teste"] == 21
    # planos: editar preço, criar e não deixar excluir plano em uso
    p = adm.get("/api/admin/planos").json()
    p["planos"][0]["preco"] = 39.9
    p["planos"].append({"nome": "Agência", "preco": 399, "usuarios": 30, "links": 10000, "recursos": ["links", "serie"]})
    novo_p = adm.put("/api/admin/planos", headers=H, json=p).json()
    assert [x["chave"] for x in novo_p["planos"]][-1] == "agencia" and novo_p["planos"][0]["preco"] == 39.9
    assert c.get("/api/publico/planos").json()["planos"]["essencial"]["preco"] == 39.9
    p2 = {"planos": [x for x in novo_p["planos"] if x["chave"] != "essencial"], "plano_teste": "profissional", "dias_teste": 7}
    assert "oculto" in adm.put("/api/admin/planos", headers=H, json=p2).json()["detail"]
    # senha temporária do dono
    t = adm.post(f"/api/admin/contas/{cli['id']}/redefinir-senha", headers=H).json()
    assert c.get("/api/eu").status_code == 401
    assert c.post("/api/auth/entrar", headers=H, json={"email": "ana@loja.com", "senha": t["senha_temporaria"]}).json()["trocar_senha"] is True
    assert any(a["acao"] == "admin" for a in adm.get("/api/admin/auditoria").json())


def test_primeiro_acesso_do_administrador(app_limpo, monkeypatch):
    """Sem SUPERADMIN_SENHA, o dono vira administrador ao se cadastrar com o SUPERADMIN_EMAIL — e só ele, só uma vez."""
    c = app_limpo
    db.banco().usuarios.delete_many({})          # como num serviço novo, sem administrador criado na partida
    db.banco().contas.delete_many({})
    monkeypatch.setenv("SUPERADMIN_EMAIL", "Dono@Plataforma.com")
    assert conta(c).json()["redirecionar"] == "/app"                       # outro e-mail: cliente comum
    assert c.get("/api/admin/resumo").status_code == 403
    dono = novo(main.app)
    r = conta(dono, email="dono@plataforma.com", empresa="Plataforma")
    assert r.json()["redirecionar"] == "/admin"
    assert dono.get("/api/admin/resumo").status_code == 200
    eu = dono.get("/api/eu").json()
    assert eu["usuario"]["superadmin"] is True and eu["usuario"]["trocar_senha"] is False
    u = db.banco().usuarios.find_one({"email": "dono@plataforma.com"})
    c2 = db.banco().contas.find_one({"_id": u["conta_id"]})
    assert c2["status"] == planos.ATIVA and c2["plano"] == "empresa" and "teste_ate" not in c2
    assert db.banco().usuarios.count_documents({"superadmin": True}) == 1
    # com administrador já existente, o mesmo e-mail não dá privilégio a mais ninguém
    db.banco().usuarios.update_one({"_id": u["_id"]}, {"$set": {"email": "antigo@plataforma.com"}})
    outro = novo(main.app)
    assert conta(outro, email="dono@plataforma.com", empresa="Intruso").json()["redirecionar"] == "/app"
    assert outro.get("/api/admin/resumo").status_code == 403
