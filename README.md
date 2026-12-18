# Tagconecta

SaaS para ler, gravar e gerenciar etiquetas NFC, no estilo do NFC Tools, com gravação em série, planilha, leitor USB e links dinâmicos com estatísticas. Mesmo desenho do Notaconecta: FastAPI + MongoDB, páginas estáticas e assinatura pelo Mercado Pago.

## O que tem aqui

| Caminho | O que é |
|---|---|
| `index.html`, `qrcode.js`, ícones | O app de etiquetas. Funciona sozinho (site estático) e, servido pelo servidor, ganha a aba Conta. |
| `app/` | Servidor do SaaS: login, contas, planos, assinatura, links dinâmicos, dados na nuvem e painel da plataforma. |
| `app/static/` | Site de divulgação, telas de entrar e cadastro, termos e painel administrativo. |
| `ponte/` | Programa Tagconecta Ponte, que liga um leitor USB (ACR122U e outros PC/SC) ao navegador. |
| `tests/` | Testes da API com banco em memória. |

## Endereços do servidor

- `/` site de divulgação, com os planos lidos do painel
- `/cadastro` e `/entrar` criação de conta (com teste grátis) e login
- `/app` o app de etiquetas, com a aba Conta: assinatura, links dinâmicos, equipe e relatórios
- `/admin` painel da plataforma (só para o administrador): resumo, clientes, financeiro, planos e atividade
- `/t/{código}` endereço gravado nas etiquetas com link dinâmico: conta a leitura e redireciona
- `/termos` termos de uso e privacidade (modelo inicial, para revisar)

## Rodar no seu computador

No Windows, o jeito mais rápido é abrir o arquivo `testar_local.bat`: ele instala o que falta, pede um e-mail e uma senha para o administrador do teste e abre o navegador. Pelo terminal:

```
pip install -r requirements-dev.txt
set MONGODB_URI=memoria & set COOKIE_INSEGURO=true & set SUPERADMIN_EMAIL=voce@exemplo.com & set SUPERADMIN_SENHA=troque-esta1
uvicorn app.main:app --port 8000
```

No Linux ou macOS, troque `set A=b &` por `export A=b;`. Com `MONGODB_URI=memoria` nada fica gravado: serve para conhecer o sistema. Abra `http://localhost:8000`.

Testes: `python -m pytest -q`

## Publicar no Render

1. **Banco**: no MongoDB Atlas, crie um usuário de banco para o Tagconecta e copie a conexão (Database > Connect > Drivers). Em Network Access, libere o acesso do Render.
2. **Serviço**: no Render, New > Blueprint e escolha este repositório (o arquivo `render.yaml` já descreve o serviço `tagconecta-app`). Ou New > Web Service, com:
   - Build: `pip install -r requirements.txt`
   - Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
3. **Variáveis** (veja `.env.example`): `MONGODB_URI`, `MONGODB_DB`, `URL_PUBLICA`, `SUPERADMIN_EMAIL`, `SUPERADMIN_SENHA` e, para cobrar, `MP_ACCESS_TOKEN` e `MP_WEBHOOK_SECRET`. `SUPERADMIN_SENHA` é opcional: sem ela, quem se cadastrar em `/cadastro` com o `SUPERADMIN_EMAIL`, enquanto não existir administrador, vira o administrador e escolhe a própria senha.
4. **Primeiro acesso**: abra `/admin`, entre com o e-mail e a senha do administrador e troque a senha em Conta, dentro do app.
5. **Mercado Pago**: cadastre o webhook `{URL_PUBLICA}/api/webhooks/mercadopago` com os eventos de Planos e assinaturas. Sem o token, os pedidos de plano chegam como pedido manual: ative o cliente em Clientes e lance o pagamento em Financeiro.

Defina `URL_PUBLICA` antes de gravar etiquetas com link dinâmico: o endereço fica gravado nelas. Se for usar domínio próprio, configure o domínio primeiro.

No plano grátis do Render o serviço hiberna quando fica parado, e a primeira leitura de um link dinâmico depois disso demora. Para uso com clientes, use um plano que fique sempre ligado.

## Planos e regras

Os planos, preços, limites e dias de teste são editados em `/admin` > Planos e ficam no banco. Os valores iniciais em `app/planos.py` são uma sugestão.

- Ler e gravar uma etiqueta por vez faz parte de todos os planos.
- Recursos que cada plano liga ou desliga: links dinâmicos, gravação em série e planilha, inventário, leitor USB e equipe.
- Teste vencido ou pagamento pendente: o app continua lendo etiquetas e mostrando os dados, mas não grava, e os links dinâmicos ficam pausados (mude com `LINKS_APOS_VENCER=manter`).

## Leitor USB

O navegador não acessa leitores NFC USB direto. O `ponte/tagconecta_ponte.py` faz a ligação.

1. Instale o Python 3.9 ou mais novo.
2. Baixe os dois arquivos da pasta `ponte/` (o app tem os links em Ferramentas) para a mesma pasta.
3. No Windows, abra `iniciar_ponte_windows.bat`. Em outros sistemas: `pip install pyscard websockets` e `python tagconecta_ponte.py`.
4. No app, Ferramentas > Conectar leitor USB.

A ponte só aceita páginas das origens liberadas. Para o endereço do seu serviço: `python tagconecta_ponte.py --origem https://tagconecta-app.onrender.com`. Para testar sem leitor: `--simular`.

## O que ainda não tem

- Login em duas etapas no painel da plataforma (o Notaconecta tem).
- Recuperação de senha por e-mail: o administrador gera uma senha temporária em Clientes.
- Bloqueio e senha de etiqueta pelo leitor USB.

By Portáteis Tecnologias

## Páginas, regras e contatos

- **Cartão digital e páginas** (`app/paginas.py`): um link dinâmico pode abrir uma página hospedada em `/t/{codigo}`, com foto, botões (WhatsApp, telefone, e-mail, Instagram, TikTok, site, mapa, avaliação no Google, Pix), Salvar contato (vCard) e formulário de contato.
- **Regras do link**: destino por aparelho (iPhone ou Android), fora do horário de funcionamento e validade com destino de reserva.
- **Estatísticas**: leituras por dia, por hora, por aparelho, pela etiqueta ou pelo QR Code (`?q=1`), e cliques por botão. Prévias de mensagem e robôs não contam; `?ver=1` também não.
- **Contatos**: ficam em `contatos`, com exportação em CSV. São dados pessoais de terceiros: a conta do cliente responde por eles.

## Praticidade

- **Gravar direto**: o botão Gravar de cada página ou link já pede a etiqueta, e o editor tem "Salvar e gravar".
- **Duplicar e lote**: `POST /api/links/{id}/duplicar` e `POST /api/links/{id}/lote` (uma pessoa por linha: nome, cargo, WhatsApp, e-mail, Instagram). O lote vale por inteiro ou não cria nada.
- **Link para o dono editar** (`/e/{codigo}#chave`): a chave fica depois do `#`, então não chega ao servidor na abertura da página nem aparece nos registros de acesso; as chamadas a `/api/publico/pagina/{codigo}` mandam a chave no cabeçalho `X-Chave`. O dono da conta troca ou desliga o link quando quiser. Quem edita por ele não mexe no formulário de contatos.
- **Endereço próprio**: `/c/{apelido}` abre a mesma página do link curto e conta à parte nas leituras.
- **Cópia de segurança**: no painel, aba Atividade, "Baixar cópia do banco" (`GET /api/admin/copia`, só superadmin).
