"""Configurações do Tagconecta (lidas do arquivo .env ou das variáveis do servidor)."""
import os
import time
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # sem python-dotenv, valem só as variáveis do ambiente
    def load_dotenv(*_a, **_k):
        return False

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Horários gravados e exibidos no horário da Bahia (o servidor do Render roda em UTC).
FUSO = os.getenv("FUSO", "America/Bahia")
os.environ["TZ"] = FUSO
if hasattr(time, "tzset"):
    time.tzset()

# Conexão do MongoDB (Atlas). Use MONGODB_URI=memoria para testar sem banco: os dados somem ao reiniciar.
MONGODB_URI = os.getenv("MONGODB_URI", "").strip()
MONGODB_DB = os.getenv("MONGODB_DB", "tagconecta")

# Endereço público do sistema: entra nos links dinâmicos gravados nas etiquetas e na volta do Mercado Pago.
URL_PUBLICA = os.getenv("URL_PUBLICA", "").rstrip("/")

# O que fazer com os links dinâmicos de uma conta vencida: "pausar" (padrão) ou "manter".
LINKS_APOS_VENCER = os.getenv("LINKS_APOS_VENCER", "pausar").strip().lower()
