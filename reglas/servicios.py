
import json
import logging
from pathlib import Path
from forti import forti_api
from config import RUTA_SERVICIOS, CREAR_SERVICIOS
PROTOCOLOS = ("tcp", "udp", "sctp")
logger = logging.getLogger(__name__)

 
# --------------------------------------------------
# 1. Forti -> puerto.json
# --------------------------------------------------
 
def _leer_rangos(texto):
    """'443 8000-8080:1024-65535' -> ([443, '8000-8080'], restringido)."""
 
    puertos, restringido = [], False
 
    for token in str(texto or "").split():
 
        destino, _, origen = token.partition(":")
        if origen and origen not in ("1-65535", "0-65535"):
            restringido = True  # limita el puerto de origen
 
        inicio, _, fin = destino.partition("-")
 
        if fin and fin != inicio:
            puertos.append(f"{int(inicio)}-{int(fin)}")
        else:
            puertos.append(int(inicio))
 
    return puertos, restringido
 
 
def convertir_servicio(servicio):
    """Servicio custom del Forti -> entrada de puerto.json."""
 
    protocolo = servicio.get("protocol", "TCP/UDP/SCTP")
 
    if protocolo != "TCP/UDP/SCTP":
        return {"protocolo": protocolo}  # ICMP, IP, ICMP6...
 
    entrada = {}
    restringido = bool(servicio.get("fqdn")) or servicio.get(
        "iprange", "0.0.0.0"
    ) not in ("", "0.0.0.0")
 
    for proto in PROTOCOLOS:
        puertos, limita_origen = _leer_rangos(servicio.get(f"{proto}-portrange"))
        restringido = restringido or limita_origen
        if puertos or proto != "sctp":
            entrada[proto] = puertos
 
    if restringido:
        entrada["restringido"] = True
 
    return entrada
 
 
def sincronizar_servicios(ruta=RUTA_SERVICIOS):
    """Descarga servicios y grupos del Forti y los guarda en puerto.json."""
 
    datos = {
        s["name"]: convertir_servicio(s) for s in forti_api.obtener_servicios()
    }
 
    for grupo in forti_api.obtener_grupos_servicio():
        datos[grupo["name"]] = {
            "grupo": [m["name"] for m in grupo.get("member", [])]
        }
 
    datos = dict(sorted(datos.items(), key=lambda x: x[0].upper()))
 
    # Una línea por servicio para que el archivo se pueda leer a simple vista
    lineas = [
        f"    {json.dumps(nombre, ensure_ascii=False)}: "
        f"{json.dumps(entrada, ensure_ascii=False)}"
        for nombre, entrada in datos.items()
    ]

    Path(ruta).parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as archivo:
        archivo.write("{\n" + ",\n".join(lineas) + "\n}\n")
 
    logger.info(f"{len(datos)} servicios guardados del VDOM")
 
    return datos
 
 
# --------------------------------------------------
# 2. puerto.json -> catálogo
# --------------------------------------------------
 
def cargar_servicios(ruta=RUTA_SERVICIOS):
 
    try:
        with open(ruta, "r", encoding="utf-8") as archivo:
            datos = json.load(archivo)
    except FileNotFoundError:
        raise ValueError(
            f"No existe {Path(ruta).name}. Sincroniza los servicios del Forti primero."
        )
    except json.JSONDecodeError as error:
        raise ValueError(f"{Path(ruta).name} no tiene un formato válido: {error}")
 
    if not isinstance(datos, dict) or not datos:
        raise ValueError(f"{Path(ruta).name} está vacío o mal formado.")
 
    return datos
 
 
def _puertos_exactos(entrada):
    """{(proto, puerto)} si el servicio abre solo puertos sueltos; si no, None."""
 
    if "grupo" in entrada or "protocolo" in entrada or entrada.get("restringido"):
        return None
 
    pares = set()
 
    for proto in PROTOCOLOS:
        for puerto in entrada.get(proto, []):
            if not isinstance(puerto, int):
                return None  # rango
            pares.add((proto, puerto))
 
    return pares or None
 
 
class Catalogo:
    """Traduce nombres y puertos del Excel a servicios que existen en el Forti."""
 
    def __init__(self, datos):
 
        self.datos = datos
        self.nombres = {nombre.upper(): nombre for nombre in datos}
        self.con_espacios = [nombre for nombre in datos if " " in nombre]
        self.exactos = {}
        self.nuevos = {}     # servicios que no existen y se crearan en el Forti: {nombre: datos para la API}

        for nombre, entrada in datos.items():
            pares = _puertos_exactos(entrada)
            if pares:
                self.exactos[nombre] = pares

    def proponer(self, protocolo, inicio, fin):
        """Arma un servicio nuevo para protocolo/inicio-fin, que se creara en el Forti.
        Devuelve (nombre, error). Ej: tcp 5000 5000 -> TCP_5000 | tcp 5000 5080 -> TCP_5000_5080
        """
        if inicio == fin:
            nombre, puertos = f"{protocolo.upper()}_{inicio}", str(inicio)
        else:
            nombre, puertos = f"{protocolo.upper()}_{inicio}_{fin}", f"{inicio}-{fin}"

        # otra fila ya pidio el mismo servicio
        if nombre in self.nuevos:
            return nombre, None

        # existe un servicio con ese nombre, pero no abre exactamente lo pedido (si no, se habria encontrado)
        if nombre in self.datos:
            return None, (
                f"Ya existe un servicio {nombre} en el Forti pero no abre exactamente "
                f"{protocolo}/{puertos}, revisar"
            )

        servicio = {
            "name": nombre,
            "protocol": "TCP/UDP/SCTP",
            f"{protocolo}-portrange": puertos,
            "comment": "Creado mediante automatizacion",
        }
        self.nuevos[nombre] = servicio

        # se agrega a datos para que la seguridad revise sus puertos. No va a "exactos":
        # asi un "5000" sin protocolo no toma un servicio propuesto por otra fila
        # (las filas con protocolo lo reutilizan por el chequeo de self.nuevos de arriba)
        self.datos[nombre] = convertir_servicio(servicio)
        return nombre, None

    def por_nombre(self, texto):
        return self.nombres.get(texto.strip().upper())
 
    def por_puerto(self, puerto, protocolo=None):
        """Devuelve (nombre, error). nombre=None y error=None => no existe.

        Puerto suelto (443): servicios que abren SOLO ese número (en tcp, udp o ambos).
        Con protocolo (514/udp): servicios que abren SOLO ese protocolo/puerto.
        Si hay varios, se prefiere uno que sea solo TCP y solo ese puerto
        (el primero por orden alfabético). Si no hay, se crea TCP_<puerto>.
        """

        if protocolo:
            candidatos = [
                n for n, p in self.exactos.items() if p == {(protocolo, puerto)}
            ]
        else:
            candidatos = [
                n for n, p in self.exactos.items() if {x[1] for x in p} == {puerto}
            ]

        if len(candidatos) == 1:
            return candidatos[0], None

        if not candidatos:
            return None, None

        # varios: el que abre solo tcp/<puerto> (HTTPS, tcp_443...)
        solo_tcp = sorted(
            (n for n in candidatos if self.exactos[n] == {("tcp", puerto)}),
            key=str.upper,
        )
        if solo_tcp:
            return solo_tcp[0], None

        # con protocolo todos abren lo mismo: se toma el primero
        if protocolo:
            return sorted(candidatos, key=str.upper)[0], None

        # ninguno es solo tcp (ej. UDP-443 y un tcp+udp 443): se crea TCP_<puerto>
        if CREAR_SERVICIOS:
            return self.proponer("tcp", puerto, puerto)

        return None, (
            f"Puerto {puerto} ambiguo: {', '.join(sorted(candidatos))}. "
            "Escribe el nombre del servicio en el Excel."
        )
    def por_rango(self,inicio,fin, protocolo=None):
        """Servicio que abre SOLO el rango inicio-fin. Devuelve (nombre, error)."""
        rango = f"{inicio}-{fin}"
        candidatos = []
        for nombre, entrada in self.datos.items():
            if "grupo" in entrada or "protocolo" in entrada or entrada.get("restringido"):
                continue
            usados = {p for p in PROTOCOLOS if entrada.get(p)}
            if not usados or any(entrada[p] != [rango] for p in usados):
                continue
            if protocolo and usados != {protocolo}:
                continue
            candidatos.append(nombre)

        if len(candidatos) == 1:
            return candidatos[0], None
        if not candidatos:
            return None, None
        return None, (
            f"Rango {rango} ambiguo: {', '.join(sorted(candidatos))}. "
            "Escribe el nombre del servicio en el Excel."
        )
 
def cargar_catalogo(ruta=RUTA_SERVICIOS):
    return Catalogo(cargar_servicios(ruta))
 