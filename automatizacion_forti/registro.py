import logging
import os
import sys


def configurar_logs():
    os.makedirs("logs", exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S", 
                        handlers=[logging.FileHandler("logs/automatizacion.log", encoding="utf-8"), logging.StreamHandler(sys.stdout),],)
    logging.getLogger("urllib3").setLevel(logging.WARNING)