"""Rutas y valores que se pueden ajustar."""
from pathlib import Path


#carpeta raiz del proyecto (donde esta este archivo)
BASE = Path(__file__).parent


#rutas
CARPETA_SALIDA = BASE / "salida"
CARPETA_VALIDACION = BASE / "estructura_regla" 
RUTA_SERVICIOS = BASE / "datos" / "puerto.json"
RUTA_PUERTO_SEGURIDAD = BASE / "datos" / "puerto_seguridad.json"
RUTA_CLIENTE = BASE / "datos" / "inventario.json"
#politicas
CREAR_SERVICIOS = True

