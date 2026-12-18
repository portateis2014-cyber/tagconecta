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


PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
ANDROID = {"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/131.0 Mobile Safari/537.36"}
IPHONE = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile/15E148 Safari/604.1"}


def test_cartao_digital_cliques_e_contatos(app_limpo):
    from app import paginas
    c = app_limpo
    conta(c)
    pagina = {"titulo": "Ana <script>alert(1)</script>", "subtitulo": "Loja da Ana", "sobre": "Doces\nfinos", "cor": "#FFD400",
              "salvar_contato": True, "captar": True,
              "botoes": [{"tipo": "whatsapp", "valor": "(75) 99999-0000"}, {"tipo": "instagram", "valor": "@loja.da_ana", "rotulo": "Siga a loja"},
                         {"tipo": "pix", "valor": 'chave"pix@loja.com'}, {"tipo": "link", "valor": "loja.com/cardapio", "rotulo": "Cardápio"},
                         {"tipo": "mapa", "valor": "Av. Getúlio Vargas, 100, Feira de Santana"}]}
    r = c.post("/api/links", headers=H, json={"nome": "Cartão da Ana", "tipo": "pagina", "pagina": pagina, "foto": PNG})
    assert r.status_code == 200, r.text
    l = r.json()
    assert l["tipo"] == "pagina" and l["foto_url"] and [b["valor"] for b in l["pagina"]["botoes"]][:2] == ["5575999990000", "loja.da_ana"]
    assert l["pagina"]["botoes"][3]["valor"] == "https://loja.com/cardapio"
    cod, ids = l["codigo"], [b["id"] for b in l["pagina"]["botoes"]]
    v = novo(main.app)                                   # visitante, sem login
    h = v.get(f"/t/{cod}", headers=ANDROID)
    assert h.status_code == 200 and "<script>alert(1)" not in h.text and "Ana &lt;script&gt;" in h.text
    assert 'href="https://wa.me/5575999990000"' in h.text and "Siga a loja" in h.text and 'data-pix="chave&quot;pix@loja.com"' in h.text
    assert "Salvar contato" in h.text and 'id="f"' in h.text and "Loja da Ana" in h.text
    assert v.get(f"/t/{cod}", headers={"User-Agent": "WhatsApp/2.23 A"}).status_code == 200      # prévia do WhatsApp não conta
    assert v.get(f"/t/{cod}?q=1", headers=IPHONE).status_code == 200
    assert v.get(f"/t/{cod}/foto").content[:4] == b"\x89PNG"
    vcf = v.get(f"/t/{cod}/contato.vcf")
    assert vcf.status_code == 200 and "TEL;TYPE=CELL:+5575999990000" in vcf.text and "FN:Ana <script>alert(1)</script>" in vcf.text
    assert v.post(f"/t/{cod}/b/{ids[0]}", headers=ANDROID).status_code == 204
    assert v.post(f"/t/{cod}/b/{ids[0]}", headers=ANDROID).status_code == 204
    assert v.post(f"/t/{cod}/b/vcard", headers=ANDROID).status_code == 204
    assert v.post(f"/t/{cod}/b/naoexiste", headers=ANDROID).status_code == 204
    assert v.post(f"/t/{cod}/contato", json={"nome": "Bia", "telefone": "75 98888-1111", "mensagem": "Quero um bolo"}).status_code == 200
    assert v.post(f"/t/{cod}/contato", json={"nome": "Robô", "telefone": "75 98888-2222", "site": "http://spam"}).status_code == 200
    assert v.post(f"/t/{cod}/contato", json={"nome": "B", "telefone": "12"}).status_code == 400
    e = c.get(f"/api/links/{l['id']}/estatisticas").json()
    assert e["total"] == 2 and e["aparelhos"] == {"android": 1, "ios": 1, "outros": 0} and e["origem"] == {"nfc": 1, "qr": 1, "link": 0}
    assert sum(e["horas"]) == 2 and e["contatos"] == 1
    assert [(b["rotulo"], b["n"]) for b in e["botoes"]][0] == ("WhatsApp", 2) and e["botoes"][-1] == {"rotulo": "Salvar contato", "n": 1}
    ct = c.get(f"/api/links/{l['id']}/contatos").json()
    assert len(ct) == 1 and ct[0]["nome"] == "Bia" and ct[0]["mensagem"] == "Quero um bolo"
    res = c.get("/api/links/resumo").json()
    assert res["total"] == 2 and res["contatos"] == 1 and res["mais_lidos"][0]["nome"] == "Cartão da Ana" and len(res["dias"]) == 30
    # editar: os botões mantêm o id (e a contagem); tirar a foto e o formulário
    pagina2 = dict(l["pagina"], captar=False, botoes=l["pagina"]["botoes"][:1])
    r = c.patch(f"/api/links/{l['id']}", headers=H, json={"pagina": pagina2, "foto": None})
    assert r.status_code == 200 and r.json()["foto_url"] is None and r.json()["pagina"]["botoes"][0]["id"] == ids[0]
    assert v.get(f"/t/{cod}/foto").status_code == 404 and 'id="f"' not in v.get(f"/t/{cod}", headers=ANDROID).text
    assert v.post(f"/t/{cod}/contato", json={"nome": "Caio", "telefone": "75 97777-0000"}).status_code == 404
    assert c.delete(f"/api/links/{l['id']}/contatos/{ct[0]['id']}", headers=H).status_code == 200
    assert c.get(f"/api/links/{l['id']}/contatos").json() == []
    # entradas ruins
    for ruim in ({"titulo": "A"}, {"titulo": "Loja", "botoes": [{"tipo": "whatsapp", "valor": "123"}]},
                 {"titulo": "Loja", "botoes": [{"tipo": "link", "valor": "javascript:alert(1)"}]},
                 {"titulo": "Loja", "botoes": [{"tipo": "outro", "valor": "x"}]}, {"titulo": "Loja", "botoes": [{"tipo": "pix", "valor": "k@k.com"}] * 13}):
        assert c.post("/api/links", headers=H, json={"nome": "Ruim", "tipo": "pagina", "pagina": ruim}).status_code == 400, ruim
    assert c.post("/api/links", headers=H, json={"nome": "Foto", "tipo": "pagina", "pagina": {"titulo": "Loja"}, "foto": "data:text/html;base64,PGI+"}).status_code == 400
    assert paginas.url_botao({"tipo": "link", "valor": "https://x.com"}) == "https://x.com"
    # plano Essencial: tem página, não tem formulário de contatos nem regras
    db.banco().contas.update_many({}, {"$set": {"status": planos.ATIVA, "plano": "essencial"}})
    planos.PLANOS["essencial"]["recursos"] = ["links", "paginas"]
    assert c.post("/api/links", headers=H, json={"nome": "Simples", "tipo": "pagina", "pagina": {"titulo": "Loja"}}).status_code == 200
    assert c.post("/api/links", headers=H, json={"nome": "Capta", "tipo": "pagina", "pagina": {"titulo": "Loja", "captar": True}}).status_code == 403
    assert c.post("/api/links", headers=H, json={"nome": "Regra", "destino": "https://a.com", "regras": {"ios": "https://b.com"}}).status_code == 403


def test_regras_do_link(app_limpo):
    from app import paginas
    c = app_limpo
    conta(c)
    regras = {"ios": "apps.apple.com/app/1", "android": "https://play.google.com/store/apps/details?id=x",
              "fora": {"de": "08:00", "ate": "18:00", "dias": ["seg", "ter", "qua", "qui", "sex"], "destino": "https://loja.com/fechado"}}
    r = c.post("/api/links", headers=H, json={"nome": "App", "destino": "https://loja.com", "regras": regras})
    assert r.status_code == 200, r.text
    l = r.json()
    assert l["regras"]["ios"] == "https://apps.apple.com/app/1"
    doc = db.banco().links.find_one({"_id": l["id"]})
    seg10, seg20, dom10 = datetime(2026, 12, 14, 10, 0), datetime(2026, 12, 14, 20, 0), datetime(2026, 12, 13, 10, 0)
    assert paginas.escolher_destino(doc, IPHONE["User-Agent"], seg10) == "https://apps.apple.com/app/1"
    assert paginas.escolher_destino(doc, ANDROID["User-Agent"], seg10).startswith("https://play.google.com")
    assert paginas.escolher_destino(doc, "Mozilla/5.0 (Windows NT 10.0)", seg10) == "https://loja.com"
    assert paginas.escolher_destino(doc, IPHONE["User-Agent"], seg20) == "https://loja.com/fechado"
    assert paginas.escolher_destino(doc, IPHONE["User-Agent"], dom10) == "https://loja.com/fechado"
    # validade: até o dia marcado vale; depois vai para o destino de reserva, ou encerra
    ontem, hoje = (datetime.now() - timedelta(days=1)).date().isoformat(), datetime.now().date().isoformat()
    v = novo(main.app)
    r = c.patch(f"/api/links/{l['id']}", headers=H, json={"regras": {"valido_ate": hoje, "ios": "https://b.com"}})
    assert r.json()["regras"] == {"valido_ate": hoje, "ios": "https://b.com"}
    assert v.get(f"/t/{l['codigo']}", headers=IPHONE, follow_redirects=False).headers["location"] == "https://b.com"
    c.patch(f"/api/links/{l['id']}", headers=H, json={"regras": {"valido_ate": ontem, "destino_fim": "https://loja.com/acabou"}})
    assert v.get(f"/t/{l['codigo']}", headers=IPHONE, follow_redirects=False).headers["location"] == "https://loja.com/acabou"
    c.patch(f"/api/links/{l['id']}", headers=H, json={"regras": {"valido_ate": ontem}})
    fim = v.get(f"/t/{l['codigo']}", headers=IPHONE, follow_redirects=False)
    assert fim.status_code == 410 and "Link encerrado" in fim.text
    assert c.get(f"/api/links/{l['id']}/estatisticas").json()["total"] == 2          # o toque em link encerrado não conta
    assert c.patch(f"/api/links/{l['id']}", headers=H, json={"regras": {}}).json()["regras"] == {}
    assert "regras" not in db.banco().links.find_one({"_id": l["id"]})
    for ruim in ({"fora": {"de": "18:00", "ate": "08:00", "dias": ["seg"], "destino": "https://x.com"}},
                 {"fora": {"de": "08:00", "ate": "18:00", "dias": [], "destino": "https://x.com"}},
                 {"fora": {"de": "8h", "ate": "18:00", "dias": ["seg"], "destino": "https://x.com"}}, {"valido_ate": "amanhã"}, {"ios": "ht tp://x"}):
        assert c.patch(f"/api/links/{l['id']}", headers=H, json={"regras": ruim}).status_code == 400, ruim


def test_planos_salvos_ganham_recursos_novos(app_limpo):
    b = db.banco()
    b.sistema.insert_one({"_id": "planos", "plano_teste": "pro", "dias_teste": 7, "planos": [
        {"chave": "basico", "nome": "Básico", "ordem": 0, "preco": 10, "usuarios": 1, "links": 5, "recursos": ["links"]},
        {"chave": "pro", "nome": "Pro", "ordem": 1, "preco": 50, "usuarios": 3, "links": 50, "recursos": ["links", "serie", "usb"]},
        {"chave": "leitor", "nome": "Só leitor", "ordem": 2, "preco": 5, "usuarios": 1, "links": 0, "recursos": ["usb"]}]})
    assert planos.atualizar_recursos_salvos() is True
    rec = {p["chave"]: p["recursos"] for p in b.sistema.find_one({"_id": "planos"})["planos"]}
    assert rec == {"basico": ["links", "paginas"], "pro": ["links", "paginas", "regras", "contatos", "serie", "usb"], "leitor": ["usb"]}
    assert planos.atualizar_recursos_salvos() is False                   # só uma vez
    assert planos.PLANOS["pro"]["recursos"] == rec["pro"]


def test_previa_da_pagina(app_limpo):
    c = app_limpo
    conta(c)
    # rascunho incompleto: sem título, WhatsApp sem número, tipo desconhecido — a prévia não dá erro
    r = c.post("/api/links/previa", headers=H, json={"pagina": {"titulo": "", "cor": "#123456", "captar": True, "salvar_contato": True, "botoes": [
        {"tipo": "whatsapp", "valor": ""}, {"tipo": "instagram", "valor": "@loja", "rotulo": "<b>Siga</b>"}, {"tipo": "xyz", "valor": "1"}]}, "foto": PNG})
    assert r.status_code == 200, r.text
    h = r.json()["html"]
    assert "Seu nome ou negócio" in h and "WhatsApp" in h and "&lt;b&gt;Siga&lt;/b&gt;" in h and "<b>Siga</b>" not in h
    assert "<script" not in h and "pointer-events:none" in h and 'src="data:image/png;base64,' in h and "#123456" in h
    assert 'id="f"' in h and "Salvar contato" in h and db.banco().links.count_documents({}) == 0       # nada foi salvo
    # foto já salva entra pelo endereço dela; qualquer outro endereço é ignorado
    h = c.post("/api/links/previa", headers=H, json={"pagina": {"titulo": "Loja"}, "foto": "/t/abc234/foto?v=70"}).json()["html"]
    assert 'src="/t/abc234/foto?v=70"' in h
    h = c.post("/api/links/previa", headers=H, json={"pagina": {"titulo": "Loja"}, "foto": 'https://x.com/a.png" onerror="alert(1)'}).json()["html"]
    assert "onerror" not in h and 'class="letra"' in h
    assert novo(main.app).post("/api/links/previa", headers=H, json={"pagina": {"titulo": "Loja"}}).status_code == 401
    # a página de verdade continua com o script e sem o estilo da prévia
    l = c.post("/api/links", headers=H, json={"nome": "Real", "tipo": "pagina", "pagina": {"titulo": "Loja", "botoes": [{"tipo": "pix", "valor": "k@k.com"}]}}).json()
    real = novo(main.app).get(f"/t/{l['codigo']}", headers=ANDROID).text
    assert 'var C="' + l["codigo"] + '";' in real and "pointer-events:none" not in real and "sendBeacon" in real


PAGINA = {"titulo": "Modelo da Loja", "subtitulo": "Equipe de vendas", "cor": "#224466", "salvar_contato": True, "captar": True,
          "botoes": [{"tipo": "whatsapp", "valor": "75 3333-0000"}, {"tipo": "link", "valor": "loja.com", "rotulo": "Site"}]}


def test_duplicar_lote_e_endereco_proprio(app_limpo):
    c = app_limpo
    conta(c)
    planos.PLANOS[planos.PLANO_TESTE]["links"] = 50
    base = c.post("/api/links", headers=H, json={"nome": "Modelo", "tipo": "pagina", "pagina": PAGINA, "foto": PNG, "apelido": "Loja-Modelo"}).json()
    assert base["apelido"] == "loja-modelo" and base["apelido_url"].endswith("/c/loja-modelo") and base["edicao_url"] is None
    # endereço próprio abre a mesma página e conta como "link"
    v = novo(main.app)
    assert "Modelo da Loja" in v.get("/c/loja-modelo", headers=ANDROID).text and "Modelo da Loja" in v.get("/c/LOJA-MODELO", headers=ANDROID).text
    assert v.get("/c/nao-existe", headers=ANDROID).status_code == 404
    pagina_html = v.get(f"/t/{base['codigo']}?s=1", headers=ANDROID).text                     # link compartilhado conta como "link"
    assert 'id="comp"' in pagina_html and "Compartilhar este cartão" in pagina_html
    assert c.get(f"/api/links/{base['id']}/estatisticas").json()["origem"] == {"nfc": 0, "qr": 0, "link": 3}
    for ruim in ("ab", "-ana", "ana--doces", "Ana Doces", "admin", "a" * 41):
        assert c.patch(f"/api/links/{base['id']}", headers=H, json={"apelido": ruim}).status_code == 400, ruim
    # duplicar: conteúdo igual, código novo, contadores zerados, sem endereço próprio
    d = c.post(f"/api/links/{base['id']}/duplicar", headers=H).json()
    assert d["nome"] == "Modelo (cópia)" and d["codigo"] != base["codigo"] and d["toques"] == 0 and "apelido" not in d
    assert d["pagina"]["titulo"] == "Modelo da Loja" and d["foto_url"] and v.get(f"/t/{d['codigo']}/foto").content[:4] == b"\x89PNG"
    assert c.patch(f"/api/links/{d['id']}", headers=H, json={"apelido": "loja-modelo"}).status_code == 409        # já usado pela outra
    assert c.patch(f"/api/links/{base['id']}", headers=H, json={"apelido": "loja-modelo"}).status_code == 200     # a própria pode regravar
    assert "apelido" not in c.patch(f"/api/links/{base['id']}", headers=H, json={"apelido": ""}).json()
    assert v.get("/c/loja-modelo", headers=ANDROID).status_code == 404
    destino = c.post("/api/links", headers=H, json={"nome": "Site", "destino": "https://loja.com", "apelido": "site"}).json()
    assert v.get("/c/site", headers=IPHONE, follow_redirects=False).headers["location"] == "https://loja.com"
    r = c.post(f"/api/links/{destino['id']}/duplicar", headers=H)
    assert r.status_code == 200 and r.json()["destino"] == "https://loja.com", r.text
    # lote: um cartão por pessoa, trocando os contatos; quem não tem o botão ganha um
    linhas = [{"nome": "Ana Souza", "subtitulo": "Gerente", "whatsapp": "75 99999-1111", "email": "ana@loja.com"},
              {"nome": "Beto Lima", "whatsapp": "(75) 98888-2222", "instagram": "@beto.lima"}, {"nome": "  "}]
    r = c.post(f"/api/links/{base['id']}/lote", headers=H, json={"linhas": linhas, "edicao": True})
    assert r.status_code == 200, r.text
    ana, beto = r.json()["criados"]
    assert ana["nome"] == "Ana Souza" and ana["pagina"]["subtitulo"] == "Gerente" and beto["pagina"]["subtitulo"] == "Equipe de vendas"
    assert [(b["tipo"], b["valor"]) for b in ana["pagina"]["botoes"]] == [("whatsapp", "5575999991111"), ("link", "https://loja.com"), ("email", "ana@loja.com")]
    assert [(b["tipo"], b["valor"]) for b in beto["pagina"]["botoes"]] == [("whatsapp", "5575988882222"), ("link", "https://loja.com"), ("instagram", "beto.lima")]
    assert ana["edicao_url"] and ana["edicao_url"] != beto["edicao_url"] and ana["foto_url"] and ana["pagina"]["captar"] is True
    ids = {b["id"] for l in (base, ana, beto) for b in l["pagina"]["botoes"]}
    assert len(ids) == 2 + 3 + 3                                             # cada cartão conta os próprios cliques
    antes = db.banco().links.count_documents({})
    r = c.post(f"/api/links/{base['id']}/lote", headers=H, json={"linhas": [{"nome": "Caio", "whatsapp": "75 97777-3333"}, {"nome": "Dani", "whatsapp": "123"}]})
    assert r.status_code == 400 and "linha 2 (Dani)" in r.json()["detail"] and db.banco().links.count_documents({}) == antes     # ou tudo, ou nada
    assert c.post(f"/api/links/{destino['id']}/lote", headers=H, json={"linhas": [{"nome": "X Y"}]}).status_code == 400
    assert c.post(f"/api/links/{base['id']}/lote", headers=H, json={"linhas": []}).status_code == 400
    # limite do plano vale para o lote inteiro
    planos.PLANOS[planos.PLANO_TESTE]["links"] = antes + 1
    assert c.post(f"/api/links/{base['id']}/lote", headers=H, json={"linhas": [{"nome": "Eva Reis"}, {"nome": "Fabio Sá"}]}).status_code == 403
    assert c.post(f"/api/links/{base['id']}/duplicar", headers=H).status_code == 200
    assert c.post(f"/api/links/{base['id']}/duplicar", headers=H).status_code == 403


def test_link_de_edicao_do_cliente(app_limpo):
    c = app_limpo
    conta(c)
    l = c.post("/api/links", headers=H, json={"nome": "Cartão", "tipo": "pagina", "pagina": PAGINA, "foto": PNG}).json()
    cod = l["codigo"]
    cli = novo(main.app)                                   # o dono do cartão, sem conta
    assert cli.get(f"/e/{cod}").status_code == 200 and cli.get(f"/e/{cod}").headers["referrer-policy"] == "no-referrer"
    assert cli.get(f"/api/publico/pagina/{cod}", headers={"X-Chave": "qualquer"}).status_code == 404       # sem link gerado, ninguém edita
    url = c.post(f"/api/links/{l['id']}/edicao", headers=H).json()["edicao_url"]
    assert url.split("#")[0].endswith(f"/e/{cod}") and c.post(f"/api/links/{l['id']}/edicao", headers=H).json()["edicao_url"] == url
    K = {"X-Chave": url.split("#")[1], "X-TC": "1"}
    for ruim in ({}, {"X-Chave": ""}, {"X-Chave": "errada"}):
        assert cli.get(f"/api/publico/pagina/{cod}", headers=ruim).status_code == 404, ruim
    d = cli.get(f"/api/publico/pagina/{cod}", headers=K).json()
    assert d["pagina"]["titulo"] == "Modelo da Loja" and d["foto_url"] and d["empresa"] == "Loja da Ana" and d["url"].endswith(f"/t/{cod}")
    nova = dict(d["pagina"], titulo="Ana <b>Souza</b>", captar=False, captar_titulo="Hackeado",
                botoes=d["pagina"]["botoes"][:1] + [{"tipo": "instagram", "valor": "@ana"}])
    h = cli.post(f"/api/publico/pagina/{cod}/previa", headers=K, json={"pagina": dict(nova, titulo=""), "foto": d["foto_url"]}).json()["html"]
    assert "Seu nome ou negócio" in h and 'id="f"' in h and "<script" not in h
    assert cli.put(f"/api/publico/pagina/{cod}", headers={"X-Chave": K["X-Chave"]}, json={"pagina": nova}).status_code == 403    # sem o cabeçalho do app
    r = cli.put(f"/api/publico/pagina/{cod}", headers=K, json={"pagina": nova, "foto": None})
    assert r.status_code == 200 and r.json()["foto_url"] is None
    salvo = db.banco().links.find_one({"_id": l["id"]})
    assert salvo["pagina"]["titulo"] == "Ana <b>Souza</b>" and salvo["pagina"]["captar"] is True and salvo["pagina"]["captar_titulo"] == "Deixe seu contato"
    assert salvo["pagina"]["botoes"][0]["id"] == d["pagina"]["botoes"][0]["id"] and "foto" not in salvo and salvo["nome"] == "Cartão"
    assert "Ana &lt;b&gt;Souza&lt;/b&gt;" in novo(main.app).get(f"/t/{cod}", headers=ANDROID).text
    assert cli.put(f"/api/publico/pagina/{cod}", headers=K, json={"pagina": {"titulo": "A"}}).status_code == 400
    assert any("editada pelo link de edição" in a["detalhe"] for a in db.banco().auditoria.find({}))
    # trocar o link invalida o anterior; desligar invalida todos
    url2 = c.post(f"/api/links/{l['id']}/edicao", headers=H, json={"novo": True}).json()["edicao_url"]
    assert url2 != url and cli.get(f"/api/publico/pagina/{cod}", headers=K).status_code == 404
    K2 = {"X-Chave": url2.split("#")[1], "X-TC": "1"}
    assert cli.get(f"/api/publico/pagina/{cod}", headers=K2).status_code == 200
    assert c.delete(f"/api/links/{l['id']}/edicao", headers=H).json()["edicao_url"] is None
    assert cli.put(f"/api/publico/pagina/{cod}", headers=K2, json={"pagina": nova}).status_code == 404
    # link de destino não tem edição; conta vencida também não
    dest = c.post("/api/links", headers=H, json={"nome": "Site", "destino": "https://loja.com"}).json()
    assert c.post(f"/api/links/{dest['id']}/edicao", headers=H).status_code == 400
    url3 = c.post(f"/api/links/{l['id']}/edicao", headers=H).json()["edicao_url"]
    db.banco().contas.update_many({}, {"$set": {"status": planos.TESTE, "teste_ate": "2020-01-01T00:00:00"}})
    assert cli.get(f"/api/publico/pagina/{cod}", headers={"X-Chave": url3.split("#")[1]}).status_code == 403


def test_copia_de_seguranca(app_limpo):
    import gzip
    from bson import json_util
    c = app_limpo
    conta(c)
    c.post("/api/links", headers=H, json={"nome": "Cartão", "tipo": "pagina", "pagina": PAGINA, "foto": PNG})
    assert c.get("/api/admin/copia").status_code == 403                    # cliente comum não baixa
    adm = novo(main.app)
    assert adm.post("/api/auth/entrar", headers=H, json={"email": "admin@teste.com", "senha": "troque-esta1"}).status_code == 200
    r = adm.get("/api/admin/copia")
    assert r.status_code == 200 and r.headers["content-disposition"].endswith('.json.gz"')
    d = json_util.loads(gzip.decompress(r.content).decode("utf-8"))
    cols = d["colecoes"]
    assert d["app"] == "tagconecta" and "sessoes" not in cols and len(cols["contas"]) >= 2 and cols["links"][0]["pagina"]["titulo"] == "Modelo da Loja"
    assert bytes(cols["links"][0]["foto"]["dados"])[:4] == b"\x89PNG" and any(u["email"] == "ana@loja.com" for u in cols["usuarios"])
    assert any("Cópia de segurança" in a["detalhe"] for a in db.banco().auditoria.find({}))
