# Tagconecta NFC

App web para ler e gravar etiquetas NFC (texto, link, WhatsApp, telefone, Wi-Fi, contato, localização, Pix e outros), no estilo do NFC Tools.

## No celular

- Abra no **Chrome do Android**, em endereço **HTTPS**, com o NFC do aparelho ligado.
- Não funciona no iPhone (o NFC pela web não existe lá).

## No computador, com leitor USB

O navegador não acessa leitores NFC USB direto. O programa `ponte/tagconecta_ponte.py` faz a ligação entre o leitor (qualquer leitor PC/SC, como o ACR122U) e o Tagconecta aberto no Chrome ou Edge.

1. Instale o Python 3.9 ou mais novo.
2. Baixe `ponte/tagconecta_ponte.py` e, no Windows, `ponte/iniciar_ponte_windows.bat` para a mesma pasta.
3. No Windows, abra o `.bat`. Em outros sistemas: `pip install pyscard websockets` e `python tagconecta_ponte.py`.
4. No Tagconecta, vá em Ferramentas e toque em **Conectar leitor USB**.

Opções da ponte:

- `--simular [NTAG213|NTAG215|NTAG216]`: usa uma etiqueta virtual, para testar sem leitor.
- `--origem https://meusite.com.br`: libera outro endereço além de `https://tagconecta.onrender.com`.
- `--porta 27123`: troca a porta local.

A ponte escuta só em `127.0.0.1` e recusa páginas de origens não liberadas. Nesta versão ela trabalha com etiquetas NFC Forum Tipo 2 (NTAG210/212/213/215/216, MIFARE Ultralight e compatíveis): lê, grava e apaga NDEF, identifica o chip e lê a memória bruta. Bloqueio e senha ainda não estão disponíveis pelo USB.

## Publicação

Site estático, sem etapa de build: basta servir os arquivos desta pasta.

By Portáteis Tecnologias
