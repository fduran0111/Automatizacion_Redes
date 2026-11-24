import logging
import os
import sys
import json
from config import BASE

CARPETA_LOGS = BASE / "logs"
CARPETA_LOGS.mkdir(exist_ok=True)
ARCHIVO_LOG = CARPETA_LOGS / "automatizacion.jsonl"

class FormatoJSON(logging.Formatter):
    def format(self, record):
        datos = {
            "fecha": self.formatTime(record, "%Y-%m-%d %H:%M:%S"),
            "nivel": record.levelname,
            "modulo": record.name,
            "mensaje": record.getMessage(),
        }
        return json.dumps(datos, ensure_ascii=False)
def configurar_logs():
    os.makedirs("logs", exist_ok=True)
    archivo = logging.FileHandler(ARCHIVO_LOG, encoding="utf-8")
    archivo.setFormatter(FormatoJSON())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S", 
                        handlers=[archivo, logging.StreamHandler(sys.stdout),],)
    logging.getLogger("urllib3").setLevel(logging.WARNING)