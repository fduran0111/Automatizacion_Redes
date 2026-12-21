import logging
import os
import sys
import json
from datetime import datetime
from pathlib import Path
from logging.handlers import RotatingFileHandler
from config import BASE

CARPETA_LOGS = BASE / "logs"
CARPETA_LOGS.mkdir(exist_ok=True)
ARCHIVO_LOG = CARPETA_LOGS / "log.jsonl"
#tamaño maximo de cada archivo de log, al llegar se guarda y se empieza uno nuevo
MAX_BYTES_LOG = 20 * 1024 * 1024
FORMATO_NOMBRE = "%d-%m-%Y"

class FormatoJSON(logging.Formatter):
    def format(self, record):
        datos = {
            "fecha": self.formatTime(record, "%Y-%m-%d %H:%M:%S"),
            "nivel": record.levelname,
            "modulo": record.name,
            "mensaje": record.getMessage(),
        }
        return json.dumps(datos, ensure_ascii=False)

#fecha del primer registro del log, para el nombre del archivo guardado
def fecha_inicio(ruta):
    try:
        with open(ruta, encoding="utf-8") as archivo:
            fecha = json.loads(archivo.readline())["fecha"]
        return datetime.strptime(fecha, "%Y-%m-%d %H:%M:%S").strftime(FORMATO_NOMBRE)
    except (OSError, ValueError, KeyError):
        return datetime.fromtimestamp(ruta.stat().st_mtime).strftime(FORMATO_NOMBRE)

#fecha del ultimo registro del log, se lee desde el final para no recorrer todo el archivo
def fecha_fin(ruta):
    try:
        with open(ruta, "rb") as archivo:
            archivo.seek(0, 2)
            archivo.seek(max(0, archivo.tell() - 2048))
            ultima = archivo.read().decode("utf-8", errors="ignore").strip().splitlines()[-1]
        fecha = json.loads(ultima)["fecha"]
        return datetime.strptime(fecha, "%Y-%m-%d %H:%M:%S").strftime(FORMATO_NOMBRE)
    except (OSError, ValueError, KeyError, IndexError):
        return datetime.now().strftime(FORMATO_NOMBRE)

#al llegar al maximo el log se guarda como log_<inicio>_a_<fin>.jsonl y se sigue en uno nuevo
class LogPorTamano(RotatingFileHandler):
    def doRollover(self):
        if self.stream:
            self.stream.close()
            self.stream = None
        actual = Path(self.baseFilename)
        if actual.exists() and actual.stat().st_size > 0:
            nombre = f"{actual.stem}_{fecha_inicio(actual)}_a_{fecha_fin(actual)}"
            destino = actual.with_name(f"{nombre}{actual.suffix}")
            numero = 2
            while destino.exists():
                destino = actual.with_name(f"{nombre}_{numero}{actual.suffix}")
                numero += 1
            actual.rename(destino)
        if not self.delay:
            self.stream = self._open()

def configurar_logs():
    os.makedirs("logs", exist_ok=True)
    archivo = LogPorTamano(ARCHIVO_LOG, maxBytes=MAX_BYTES_LOG, encoding="utf-8")
    archivo.setFormatter(FormatoJSON())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S",
                        handlers=[archivo, logging.StreamHandler(sys.stdout),],)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
