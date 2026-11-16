import logging
import os
import sys
import json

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
    archivo = logging.FileHandler("logs/automatizacion.jsonl", encoding="utf-8")
    archivo.setFormatter(FormatoJSON())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S", 
                        handlers=[archivo("logs/automatizacion.log", encoding="utf-8"), logging.StreamHandler(sys.stdout),],)
    logging.getLogger("urllib3").setLevel(logging.WARNING)