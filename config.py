"""Rutas y valores que se pueden ajustar."""
from pathlib import Path
import json

#carpeta raiz del proyecto (donde esta este archivo)
BASE = Path(__file__).parent


#rutas
EXCEL = BASE / "entrada" / "permisos.xlsx"
CARPETA_SALIDA = BASE / "salida"
CARPETA_VALIDACION = BASE / "config" 
RUTA_SERVICIOS = BASE / "datos" / "puerto.json"
RUTA_PUERTO_SEGURIDAD = BASE / "config" / "puerto_seguridad.json"
RUTA_CLIENTE = BASE / "config" / "inventario.json"
#politicas


CREAR_SERVICIOS = True

