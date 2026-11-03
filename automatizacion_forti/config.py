"""Rutas y valores que se pueden ajustar."""
from pathlib import Path

#carpeta raiz del proyecto (donde esta este archivo)
BASE = Path(__file__).parent


#rutas
EXCEL = BASE / "entrada" / "permisos.xlsx"
CARPETA_SALIDA = BASE / "salida"
RUTA_SERVICIOS = BASE / "datos" / "puerto.json"
RUTA_PUERTO_SEGURIDAD = BASE / "config" / "puerto_seguridad.json"

#politicas
ESTADO_POLICY = "disable"