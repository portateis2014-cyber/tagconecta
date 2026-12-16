#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tagconecta Ponte USB
====================
Liga um leitor NFC USB (qualquer leitor PC/SC, como ACR122U, ACR1252U, uTrust)
ao Tagconecta aberto no navegador do computador.

Instalar (uma vez):   pip install pyscard websockets
Rodar:                python tagconecta_ponte.py
Testar sem leitor:    python tagconecta_ponte.py --simular

O programa escuta só neste computador (127.0.0.1) e só aceita páginas das
origens liberadas (por padrão, https://tagconecta.onrender.com e https://tagconecta-app.onrender.com). Para liberar
outro endereço:       python tagconecta_ponte.py --origem https://meusite.com.br

Nesta versão: etiquetas NFC Forum Tipo 2 (NTAG210/212/213/215/216, MIFARE
Ultralight e compatíveis). Lê, grava e apaga NDEF, identifica o chip e lê a
memória bruta. Não bloqueia etiquetas nem configura senha.
"""
import argparse
import asyncio
import json
import os
import sys
import threading
import time

VERSAO = "1.0"
PORTA = 27123
ORIGENS = ["https://tagconecta.onrender.com", "https://tagconecta-app.onrender.com"]


class ErroPonte(Exception):
    """Erro com código curto que o Tagconecta traduz para o usuário."""

    def __init__(self, codigo, detalhe=""):
        super().__init__(codigo + (": " + detalhe if detalhe else ""))
        self.codigo = codigo
        self.detalhe = detalhe


# --------------------------------------------------------------------------
# Etiqueta NFC Forum Tipo 2, falando com o leitor por APDUs PC/SC
# --------------------------------------------------------------------------
# byte de tamanho do GET_VERSION -> (nome, byte de tamanho do CC, total de páginas)
NTAG = {0x0B: ("NTAG210", 0x06, 20), 0x0E: ("NTAG212", 0x10, 41), 0x0F: ("NTAG213", 0x12, 45),
        0x11: ("NTAG215", 0x3E, 135), 0x13: ("NTAG216", 0x6D, 231)}
ULTRALIGHT = {0x0B: ("MIFARE Ultralight EV1 (48 bytes)", 0x06, 20), 0x0E: ("MIFARE Ultralight EV1 (128 bytes)", 0x10, 41)}
POR_CC = {0x06: "MIFARE Ultralight ou NTAG210", 0x10: "NTAG212", 0x12: "NTAG213", 0x3E: "NTAG215", 0x6D: "NTAG216"}
ATR_NOMES = {0x0001: "MIFARE Classic 1K", 0x0002: "MIFARE Classic 4K", 0x0003: "MIFARE Ultralight ou NTAG",
             0x0026: "MIFARE Mini", 0x003A: "MIFARE Ultralight C", 0xF004: "Topaz", 0xF011: "FeliCa", 0xF012: "FeliCa"}


def nome_pelo_atr(atr):
    """Nome do cartão segundo o ATR PC/SC de cartões de memória (3B 8F 80 01 80 4F 0C A0 00 00 03 06 SS NN NN ...)."""
    atr = bytes(atr or b"")
    i = atr.find(bytes([0xA0, 0x00, 0x00, 0x03, 0x06]))
    if i < 0 or len(atr) < i + 8:
        return ""
    return ATR_NOMES.get((atr[i + 6] << 8) | atr[i + 7], "")


class Tipo2:
    def __init__(self, transmitir, reconectar=None):
        self.tx = transmitir          # tx(lista de bytes) -> (dados, sw1, sw2)
        self.reconectar = reconectar  # reativa a etiqueta depois de um comando recusado

    def _ok(self, apdu, onde):
        dados, sw1, sw2 = self.tx(list(apdu))
        if (sw1, sw2) != (0x90, 0x00):
            raise ErroPonte("io", "%s (resposta %02X %02X)" % (onde, sw1, sw2))
        return bytes(dados)

    def uid(self):
        return self._ok([0xFF, 0xCA, 0x00, 0x00, 0x00], "ler número de série")

    def ler_paginas(self, pagina, quantas=4):
        return self._ok([0xFF, 0xB0, 0x00, pagina, quantas * 4], "ler página %d" % pagina)[:quantas * 4]

    def gravar_pagina(self, pagina, dados):
        self._ok([0xFF, 0xD6, 0x00, pagina, 0x04] + list(dados), "gravar página %d" % pagina)

    def versao(self):
        """GET_VERSION pelo comando direto dos leitores com chip PN532 (ACR122U). Outros leitores devolvem None."""
        try:
            dados, sw1, _ = self.tx([0xFF, 0x00, 0x00, 0x00, 0x03, 0xD4, 0x42, 0x60])
            dados = bytes(dados)
            if sw1 == 0x90 and len(dados) >= 11 and dados[0] == 0xD5 and dados[1] == 0x43 and dados[2] == 0x00:
                return dados[3:11]
        except Exception:
            pass
        if self.reconectar:
            try:
                self.reconectar()
            except Exception:
                pass
        return None

    def ler_dados(self, quantos):
        """Lê `quantos` bytes da área de dados, que começa na página 4."""
        saida = b""
        pagina = 4
        while len(saida) < quantos:
            n = min(4, (quantos - len(saida) + 3) // 4)
            saida += self.ler_paginas(pagina, n)
            pagina += n
        return saida[:quantos]

    @staticmethod
    def localizar(dados):
        """Procura o bloco NDEF nos TLVs. Devolve ('ndef', posição, cabeçalho, tamanho), ('fim', posição) ou ('nada', primeira posição livre)."""
        i = livre = 0
        while i < len(dados):
            t = dados[i]
            if t == 0x00:
                i += 1
                continue
            if t == 0xFE:
                return ("fim", i)
            if i + 1 >= len(dados):
                break
            tam, cab = dados[i + 1], 2
            if tam == 0xFF:
                if i + 3 >= len(dados):
                    break
                tam, cab = (dados[i + 2] << 8) | dados[i + 3], 4
            if t == 0x03:
                return ("ndef", i, cab, tam)
            i += cab + tam
            livre = i
        return ("nada", livre)

    def info(self, cc, versao, atr=b""):
        nome, exato, paginas = "", False, 0
        if versao and versao[1] == 0x04 and versao[2] in (0x03, 0x04):
            tabela = NTAG if versao[2] == 0x04 else ULTRALIGHT
            if versao[6] in tabela:
                nome, _, paginas = tabela[versao[6]]
                exato = True
        if not nome and cc[0] == 0xE1:
            nome = POR_CC.get(cc[2], "Etiqueta Tipo 2 de %d bytes" % (cc[2] * 8))
        if not nome:
            nome = nome_pelo_atr(atr) or "Etiqueta não identificada"
        return {"tipo": nome, "exato": exato, "formatada": cc[0] == 0xE1,
                "memoria": cc[2] * 8 if cc[0] == 0xE1 else 0,
                "gravavel": cc[0] != 0xE1 or (cc[3] & 0x0F) == 0,
                "paginas": paginas or (4 + cc[2] * 2 if cc[0] == 0xE1 else 0),
                "versao": versao.hex() if versao else "", "atr": bytes(atr or b"").hex()}

    def ler(self, atr=b""):
        uid = self.uid()
        cc = self.ler_paginas(3, 1)
        ndef = b""
        if cc[0] == 0xE1:
            area = cc[2] * 8
            dados = self.ler_dados(min(16, area))
            achado = self.localizar(dados)
            if achado[0] == "ndef":
                _, pos, cab, tam = achado
                if pos + cab + tam <= area:
                    if pos + cab + tam > len(dados):
                        dados = self.ler_dados(pos + cab + tam)
                    ndef = dados[pos + cab:pos + cab + tam]
        versao = self.versao()   # por último: se a etiqueta recusar, ela precisa ser reativada
        return {"uid": uid.hex(), "ndef": ndef.hex(), "info": self.info(cc, versao, atr)}

    def gravar(self, ndef):
        ndef = bytes(ndef)
        cc = self.ler_paginas(3, 1)
        if cc[0] != 0xE1:
            # Etiqueta de fábrica sem formatação: só formata quando o chip informa o próprio tamanho.
            versao = self.versao()
            tabela = NTAG if versao and versao[2] == 0x04 else ULTRALIGHT
            if not versao or versao[1] != 0x04 or versao[6] not in tabela:
                raise ErroPonte("nao_ndef", "etiqueta sem formatação NDEF")
            cc = bytes([0xE1, 0x10, tabela[versao[6]][1], 0x00])
            self.gravar_pagina(3, cc)
        if cc[3] & 0x0F:
            raise ErroPonte("somente_leitura")
        area = cc[2] * 8
        dados = self.ler_dados(min(16, area))
        achado = self.localizar(dados)
        pos = achado[1] if achado[1] < area else 0
        cab = 2 if len(ndef) < 255 else 4
        total = pos + cab + len(ndef)
        if total > area:
            raise ErroPonte("nao_cabe", "%d bytes; cabem %d" % (len(ndef), max(0, area - pos - (2 if area - pos - 2 < 255 else 4))))
        tlv = bytes([0x03, len(ndef)]) if cab == 2 else bytes([0x03, 0xFF, len(ndef) >> 8, len(ndef) & 0xFF])
        novo = dados[:pos] + tlv + ndef + (b"\xFE" if total < area else b"")
        novo += b"\x00" * (-len(novo) % 4)
        zerado = bytearray(novo)
        zerado[pos + 1] = 0x00                      # primeiro grava como vazia; o tamanho real entra por último
        pag_cab = sorted(set(range(pos // 4, (pos + cab - 1) // 4 + 1)))
        for p in pag_cab:
            self.gravar_pagina(4 + p, zerado[p * 4:p * 4 + 4])
        for p in range(pos // 4, len(novo) // 4):
            if p not in pag_cab:
                self.gravar_pagina(4 + p, novo[p * 4:p * 4 + 4])
        for p in pag_cab:
            self.gravar_pagina(4 + p, novo[p * 4:p * 4 + 4])
        return {}

    def memoria(self, atr=b""):
        cc = self.ler_paginas(3, 1)
        versao = self.versao()
        info = self.info(cc, versao, atr)
        total = info["paginas"] or 16
        saida = b""
        for p in range(0, total, 4):
            n = min(4, total - p)
            saida += self.ler_paginas(p, n)
        return {"paginas": saida.hex(), "total": total, "info": info}


# --------------------------------------------------------------------------
# Leitor de verdade (PC/SC, biblioteca pyscard)
# --------------------------------------------------------------------------
class LeitorPcsc:
    def __init__(self):
        try:
            from smartcard.System import readers   # noqa: F401
        except ImportError:
            raise SystemExit("Falta a biblioteca pyscard. Instale com:  pip install pyscard websockets")
        self.trava = threading.Lock()
        self.con = None
        self.leitor = ""
        self.leitores = []
        self.uid = ""
        self.atr = b""
        self.vez = 0

    def _tx(self, apdu):
        return self.con.transmit(apdu)

    def _reconectar(self):
        self.con.disconnect()
        self.con.connect()

    def _soltar(self):
        try:
            if self.con:
                self.con.disconnect()
        except Exception:
            pass
        self.con = None
        self.uid = ""

    def sondar(self):
        """Olha os leitores e a etiqueta. Devolve True quando algo mudou."""
        from smartcard.System import readers
        with self.trava:
            antes = (tuple(self.leitores), self.leitor, self.uid, self.vez)
            try:
                lista = [r for r in readers() if "SAM" not in str(r).upper()]
            except Exception:
                lista = []
            self.leitores = [str(r) for r in lista]
            if self.con is not None:
                try:
                    Tipo2(self._tx).uid()
                except Exception:
                    self._soltar()
            if self.con is None:
                for r in lista:
                    try:
                        c = r.createConnection()
                        c.connect()
                        self.con = c
                        self.leitor = str(r)
                        self.atr = bytes(c.getATR())
                        self.uid = Tipo2(self._tx).uid().hex()
                        self.vez += 1
                        break
                    except Exception:
                        self.con = None
                if self.con is None and lista and self.leitor not in self.leitores:
                    self.leitor = self.leitores[0]
                if not lista:
                    self.leitor = ""
            return antes != (tuple(self.leitores), self.leitor, self.uid, self.vez)

    def estado(self):
        return {"t": "estado", "leitores": self.leitores, "leitor": self.leitor, "presente": bool(self.uid), "uid": self.uid, "vez": self.vez}

    def operar(self, m):
        with self.trava:
            if not self.leitores:
                raise ErroPonte("sem_leitor")
            if self.con is None:
                raise ErroPonte("sem_cartao")
            etiqueta = Tipo2(self._tx, self._reconectar)
            try:
                return executar(etiqueta, m, self.atr)
            except ErroPonte:
                raise
            except Exception as e:      # etiqueta saiu do leitor no meio da operação
                self._soltar()
                raise ErroPonte("io", str(e))


def executar(etiqueta, m, atr=b""):
    t = m.get("t")
    if t == "ler":
        return etiqueta.ler(atr)
    if t == "gravar":
        return etiqueta.gravar(bytes.fromhex(m.get("ndef", "")))
    if t == "memoria":
        return etiqueta.memoria(atr)
    raise ErroPonte("nao_suportado", str(t))


# --------------------------------------------------------------------------
# Leitor simulado (--simular): uma etiqueta virtual, para testar sem hardware
# --------------------------------------------------------------------------
class EtiquetaSimulada:
    MODELOS = {"NTAG213": (0x0F, 0x12, 45), "NTAG215": (0x11, 0x3E, 135), "NTAG216": (0x13, 0x6D, 231)}

    def __init__(self, modelo="NTAG215", numero=1, formatada=True):
        tam, cc, paginas = self.MODELOS[modelo]
        self.versao = bytes([0x00, 0x04, 0x04, 0x02, 0x01, 0x00, tam, 0x03])
        self.uid = bytes([0x04, 0xA2, 0x2B, 0x6A, 0x5C, (numero >> 8) & 0xFF, numero & 0xFF])
        self.mem = bytearray(paginas * 4)
        self.mem[0:3], self.mem[4:8] = self.uid[0:3], self.uid[3:7]
        if formatada:
            self.mem[12:16] = bytes([0xE1, 0x10, cc, 0x00])
            # conteúdo de fábrica: só a NTAG213 traz o TLV de controle de bloqueio antes do NDEF
            inicial = bytes([0x01, 0x03, 0xA0, 0x0C, 0x34, 0x03, 0x00, 0xFE]) if modelo == "NTAG213" else bytes([0x03, 0x00, 0xFE, 0x00])
            self.mem[16:16 + len(inicial)] = inicial
        self.fim_dados = 16 + cc * 8

    def tx(self, apdu):
        a = list(apdu)
        if a[:5] == [0xFF, 0xCA, 0x00, 0x00, 0x00]:
            return list(self.uid), 0x90, 0x00
        if a[:3] == [0xFF, 0xB0, 0x00]:
            ini = a[3] * 4
            return [self.mem[(ini + k) % len(self.mem)] for k in range(a[4])], 0x90, 0x00
        if a[:3] == [0xFF, 0xD6, 0x00] and a[4] == 4:
            ini = a[3] * 4
            if a[3] < 2 or ini + 4 > len(self.mem) or (a[3] >= 4 and (ini >= self.fim_dados or self.mem[15] & 0x0F)):
                return [], 0x63, 0x00
            self.mem[ini:ini + 4] = bytes(a[5:9])
            return [], 0x90, 0x00
        if a == [0xFF, 0x00, 0x00, 0x00, 0x03, 0xD4, 0x42, 0x60]:
            return [0xD5, 0x43, 0x00] + list(self.versao), 0x90, 0x00
        return [], 0x6A, 0x81


class LeitorSimulado:
    def __init__(self, modelo="NTAG215"):
        self.trava = threading.Lock()
        self.modelo = modelo
        self.numero = 1
        self.etiqueta = EtiquetaSimulada(modelo, 1)
        self.vez = 1
        self.leitores = ["Leitor simulado"]
        self.leitor = "Leitor simulado"
        self.trocar_em = 0.0
        self.visto = None

    def sondar(self):
        with self.trava:
            if self.trocar_em and time.time() >= self.trocar_em:
                if self.etiqueta is not None:
                    self.etiqueta, self.trocar_em = None, time.time() + 0.6
                else:
                    self._nova()
            agora = (self.etiqueta.uid.hex() if self.etiqueta else "", self.vez)
            mudou, self.visto = agora != self.visto, agora
            return mudou

    def _nova(self, modelo=None):
        self.numero += 1
        self.etiqueta = EtiquetaSimulada(modelo or self.modelo, self.numero)
        self.vez += 1
        self.trocar_em = 0.0

    def estado(self):
        e = self.etiqueta
        return {"t": "estado", "leitores": self.leitores, "leitor": self.leitor, "presente": e is not None, "uid": e.uid.hex() if e else "", "vez": self.vez}

    def operar(self, m):
        with self.trava:
            if m.get("t") == "sim":           # só existe no modo simulado
                acao = m.get("acao")
                if acao == "tirar":
                    self.etiqueta, self.trocar_em = None, 0.0
                elif acao == "nova":
                    self._nova(m.get("modelo"))
                return {}
            if self.etiqueta is None:
                raise ErroPonte("sem_cartao")
            r = executar(Tipo2(self.etiqueta.tx), m, bytes.fromhex("3b8f8001804f0ca000000306030003000000006b"))
            if m.get("t") == "gravar" and not m.get("manter"):
                self.trocar_em = time.time() + 2.5   # depois de gravar, "troca" a etiqueta sozinho
            return r


# --------------------------------------------------------------------------
# Servidor WebSocket local
# --------------------------------------------------------------------------
async def servir(leitor, porta, origens):
    try:
        import websockets
    except ImportError:
        raise SystemExit("Falta a biblioteca websockets. Instale com:  pip install pyscard websockets")
    clientes = set()

    async def difundir():
        msg = json.dumps(leitor.estado())
        for c in list(clientes):
            try:
                await c.send(msg)
            except Exception:
                clientes.discard(c)

    async def tratar(ws, *_):
        clientes.add(ws)
        try:
            ola = leitor.estado()
            ola.update(t="ola", versao=VERSAO)
            await ws.send(json.dumps(ola))
            async for bruto in ws:
                try:
                    m = json.loads(bruto)
                except ValueError:
                    continue
                resp = {"id": m.get("id")}
                try:
                    resp.update(await asyncio.to_thread(leitor.operar, m), ok=True)
                except ErroPonte as e:
                    resp.update(ok=False, erro=e.codigo, detalhe=e.detalhe)
                except Exception as e:
                    resp.update(ok=False, erro="io", detalhe=str(e))
                await ws.send(json.dumps(resp))
                if m.get("t") in ("gravar", "sim"):
                    await asyncio.to_thread(leitor.sondar)
                    await difundir()
        except Exception:
            pass
        finally:
            clientes.discard(ws)

    async with websockets.serve(tratar, "127.0.0.1", porta, origins=origens):
        print("Tagconecta Ponte %s pronta em ws://127.0.0.1:%d" % (VERSAO, porta))
        print("Origens liberadas: " + ", ".join(origens))
        print("Deixe esta janela aberta e, no Tagconecta, toque em Conectar leitor USB. Ctrl+C para sair.")
        ultimo = None
        while True:
            if await asyncio.to_thread(leitor.sondar):
                await difundir()
            e = leitor.estado()
            resumo = (e["leitor"], e["uid"])
            if resumo != ultimo:
                ultimo = resumo
                print("[%s] leitor: %s | etiqueta: %s" % (time.strftime("%H:%M:%S"), e["leitor"] or "nenhum", e["uid"] or "nenhuma"))
            await asyncio.sleep(0.35)


def principal():
    p = argparse.ArgumentParser(description="Ponte entre um leitor NFC USB (PC/SC) e o Tagconecta no navegador.")
    p.add_argument("--porta", type=int, default=PORTA)
    p.add_argument("--origem", action="append", default=[], help="endereço extra autorizado a usar a ponte (pode repetir)")
    p.add_argument("--simular", nargs="?", const="NTAG215", choices=sorted(EtiquetaSimulada.MODELOS), help="usa uma etiqueta virtual em vez de um leitor")
    a = p.parse_args()
    leitor = LeitorSimulado(a.simular) if a.simular else LeitorPcsc()
    try:
        asyncio.run(servir(leitor, a.porta, ORIGENS + a.origem))
    except KeyboardInterrupt:
        print("\nPonte encerrada.")
    except OSError as e:
        raise SystemExit("Não foi possível abrir a porta %d (%s). Feche outra cópia da ponte ou use --porta." % (a.porta, e))


if __name__ == "__main__":
    principal()
