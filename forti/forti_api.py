import os
import requests
import urllib3
import ipaddress
from dotenv import load_dotenv
from config import BASE
import logging
import time
logger = logging.getLogger(__name__)

# Busca el .env en la carpeta del proyecto y, si no está, en la carpeta superior
load_dotenv(BASE / ".env")


# El FortiGate suele usar certificado autofirmado (laboratorio)
VERIFY_SSL = False
TIMEOUT = 20

if not VERIFY_SSL:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def _env(*nombres):
    """Devuelve la primera variable del .env que exista (acepta nombres alternativos)."""
    for nombre in nombres:
        valor = os.getenv(nombre)
        if valor and valor.strip():
            return valor.strip()
    return ""


HOST = ""
TOKEN = ""
VDOM = ""
# Acepta el host con o sin "https://"
#if HOST and not HOST.startswith(("http://", "https://")):
 #   HOST = "https://" + HOST


class FortiError(Exception):
    """Error devuelto por el FortiGate o por la configuración."""

# Errores que puede lanzar cualquier llamada a la API
ERRORES = (requests.exceptions.RequestException, FortiError)

def configurar_forti(fw, host, vdom):
    
    global HOST, TOKEN
    TOKEN = _env(f"FORTI_KEY_{fw}")
    if not TOKEN:
        raise FortiError(f"No se encontro API KEY para FORTI_KEY_{fw}")
    HOST = host.strip().rstrip("/")
    if not HOST.startswith(("http://", "https://")):
        HOST = "https://" + HOST
    usar_vdom(vdom)    

def _headers():
    return {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def _params(extra=None):
    params = dict(extra or {})
    # Si la llamada ya trae su propio vdom (ej. "*"), se respeta
    if VDOM and "vdom" not in params:
        params["vdom"] = VDOM
    return params


def _validar_config():
    if not HOST or not TOKEN:
        raise FortiError("Falta FORTI_HOST / FORTI_KEY en el archivo .env")


# --------------------------------------------------
# VDOM
# --------------------------------------------------

def usar_vdom(nombre):
    """Define el VDOM con el que trabajan todas las llamadas siguientes."""
    global VDOM
    #solo se avisa cuando cambia de vdom
    if VDOM != nombre:
        logger.info(f"Trabajando en el VDOM: {nombre}")
    VDOM = nombre

def vdom_actual():
    return VDOM


def obtener_vdoms():
    """Devuelve los VDOMs a los que la API key tiene acceso."""

    _validar_config()

    respuesta = requests.get(
        f"{HOST}/api/v2/cmdb/firewall/address",
        headers=_headers(),
        params={"vdom": "*", "format": "name"},
        verify=VERIFY_SSL,
        timeout=TIMEOUT,
    )
    if respuesta.status_code != 200:
        raise FortiError(
            f"No se pudieron leer los VDOMs (HTTP {respuesta.status_code}): {respuesta.text[:200]}"
        )

    bloques = respuesta.json()
    # Con un solo VDOM el Forti puede devolver un dict en vez de una lista
    if isinstance(bloques, dict):
        bloques = [bloques]

    vdoms = []
    for bloque in bloques:
        nombre = bloque.get("vdom")
        if nombre and bloque.get("status") == "success":
            vdoms.append(nombre)

    if not vdoms:
        raise FortiError("La API key no tiene acceso a ningún VDOM")

    return vdoms


def consultar_cmdb(recurso, params=None):
    """GET sobre /api/v2/cmdb/<recurso> (solo lectura)."""

    _validar_config()
    logger.debug(f"GET cmdb/{recurso} params={_params(params)}")
    respuesta = requests.get(
        f"{HOST}/api/v2/cmdb/{recurso}",
        headers=_headers(),
        params=_params(params),
        verify=VERIFY_SSL,
        timeout=TIMEOUT,
    )
    respuesta.raise_for_status()

    resultado = respuesta.json()

    if resultado.get("status") == "error":
        raise FortiError(f"El FortiGate informó un error: {resultado}")

    return resultado
#CMDB - MONITOR
def consultar_monitor(recurso, params=None):
    """GET sobre /api/v2/monitor/<recurso>."""
    _validar_config()
    logger.debug(f"GET monitor/{recurso} params={_params(params)}")
    respuesta = requests.get(
        f"{HOST}/api/v2/monitor/{recurso}",
        headers=_headers(),
        params=_params(params),
        verify=VERIFY_SSL,
        timeout=TIMEOUT,
    )
    respuesta.raise_for_status()
    return respuesta.json()

def crear_en_cmdb(recurso, datos):
    """POST sobre /api/v2/cmdb/<recurso>. Lanza FortiError si falla."""

    _validar_config()

    respuesta = requests.post(
        f"{HOST}/api/v2/cmdb/{recurso}",
        headers=_headers(),
        params=_params(),
        json=datos,
        verify=VERIFY_SSL,
        timeout=TIMEOUT,
    )

    try:
        resultado = respuesta.json()
    except ValueError:
        resultado = {"respuesta": respuesta.text}
    
    if respuesta.ok and resultado.get("status", "success") == "success":
        logger.info(f"Se creo {datos.get("name")} en {recurso} en el VDOM {VDOM}")
        return resultado
    
    raise FortiError(
        f"No se pudo crear en {recurso} [VDOM {VDOM or 'por defecto'}] "
        f"(HTTP {respuesta.status_code}): {resultado}"
    )

def actualizar_en_cmdb(recurso, mkey, datos):
    """PUT sobre /api/v2/cmdb/<recurso>. Lanza FortiError si falla."""

    _validar_config()

    respuesta = requests.put(
        f"{HOST}/api/v2/cmdb/{recurso}/{mkey}",
        headers=_headers(),
        params=_params(),
        json=datos,
        verify=VERIFY_SSL,
        timeout=TIMEOUT,
    )

    try:
        resultado = respuesta.json()
    except ValueError:
        resultado = {"respuesta": respuesta.text}
    
    if respuesta.ok and resultado.get("status", "success") == "success":
        logger.info(f"Se actualizo {recurso}/{mkey} en el VDOM {VDOM}")
        return resultado
    
    raise FortiError(
        f"No se pudo actualizar en {recurso}/{mkey} [VDOM {VDOM or 'por defecto'}] "
        f"(HTTP {respuesta.status_code}): {resultado}"
    )
    
# --------------------------------------------------
# Llamadas genéricas
# --------------------------------------------------

def redes_del_vdom(vdom):
    interfaces = consultar_cmdb("system/interface",{"vdom": vdom}).get("results", [])
    link = []
    for interfaz in interfaces:
        if interfaz["type"] == "vdom-link":
            link.append(interfaz["name"])
    direcciones = consultar_monitor("router/ipv4", {"vdom": vdom}).get("results", [])
    ip_mask = []
    for direccion in direcciones:
        if direccion["interface"] in link: 
            continue
        if direccion["ip_mask"] == "0.0.0.0/0":
            continue
        ip_mask.append(direccion["ip_mask"])
    return ip_mask

def vdoms_de_ip(ip, vdoms):
    if "/" in ip:
        direccion = ipaddress.ip_network(ip, strict=False)
        es_red = True
    else:
        direccion = ipaddress.ip_address(ip)
        es_red = False

    resultado = []
    for vdom in vdoms:
        for red in redes_del_vdom(vdom):
            red = ipaddress.ip_network(red)
            # IPv4 e IPv6 no se pueden comparar
            if red.version != direccion.version:
                continue
            if es_red:
                calza = direccion.subnet_of(red)
            else:
                calza = direccion in red
            if calza:
                resultado.append(vdom)
                break
    return resultado


def detectar_vdom(ips, vdoms):
    encontrados = set()

    for ip in ips:
        # Limpiar espacios (y por si del Excel viene un número o None)
        ip = str(ip).strip()

        # Saltar lo que no es IP (G Suite, *.dropbox.com...)
        try:
            red = ipaddress.ip_network(ip, strict=False)
        except ValueError:
            # Solo números, puntos y "/" = era una IP, pero está mal escrita
            if all(c in "0123456789./" for c in ip):
                logger.warning(f"IP inválida: {ip}")
            continue

        # Saltar las IPs públicas (no son de ningún cliente)
        if not red.is_private:
            continue

        # Anotar en qué VDOM cae
        for vdom in vdoms_de_ip(ip, vdoms):
            encontrados.add(vdom)

    if len(encontrados) == 1:
        return encontrados.pop()

    if not encontrados:
        logger.warning("Ninguna IP privada del ticket pertenece a un VDOM")
    else:
        logger.warning(f"El ticket mezcla IPs de varios VDOMs: {sorted(encontrados)}")
    return None

# devuelve las IPs privadas del Excel que NO están en las redes de ese VDOM
def ips_fuera_del_vdom(ips, vdom):

    # se le pide al Forti las redes de UN solo VDOM, una sola vez
    redes = []
    for red in redes_del_vdom(vdom):
        redes.append(ipaddress.ip_network(red))

    fuera = []
    revisadas = 0       # cuántas IPs privadas se pudieron verificar
    for ip in ips:
        ip = str(ip).strip()
        try:
            direccion = ipaddress.ip_network(ip, strict=False)
        except ValueError:
            continue    # no es IP (objeto, dominio...): se salta

        if not direccion.is_private:
            continue    # IP pública: no es de ningún cliente

        revisadas += 1
        calza = False
        for red in redes:
            if red.version == direccion.version and direccion.subnet_of(red):
                calza = True
                break
        if not calza:
            fuera.append(ip)

    return fuera, revisadas




def esperar_fqdns(nombres, intentos=6, espera=5):
    """Espera a que el Forti resuelva los FQDN indicados. Devuelve {fqdn: [ips]}."""
    fqdns = {}
    for intento in range(intentos):
        fqdns = obtener_fqdns()
        faltan = [nombre for nombre in nombres if not fqdns.get(nombre)]
        if not faltan:
            return fqdns
        logger.info(f"FQDN aún sin resolver ({intento + 1}/{intentos}): {', '.join(faltan)}")
        time.sleep(espera)

    logger.warning(f"FQDN sin resolver, se usará la ruta default: {', '.join(faltan)}")
    return fqdns

def politica_que_atrapa(srcintf, ip_o, ip_d, protocolo, puerto):
    parametros = {
        "srcintf": srcintf,
        "sourceip": ip_o,
        "dest": ip_d,
        "protocol" : protocolo,
        "destport": puerto
    }
    results = consultar_monitor("firewall/policy-lookup", _params(parametros)).get("results", {})

    if not results.get("success"):
        logger.warning(f"el fortinet no pudo revisar la combinacion {ip_o} -> {ip_d}: {results}")
        return 0
    return results["policy_id"]

# --------------------------------------------------
# Consultas
# --------------------------------------------------

def obtener_objetos():
    return consultar_cmdb("firewall/address").get("results", [])


def obtener_grupos_objetos():
    return consultar_cmdb("firewall/addrgrp").get("results", [])


def obtener_servicios():
    return consultar_cmdb("firewall.service/custom").get("results", [])


def obtener_grupos_servicio():
    return consultar_cmdb("firewall.service/group").get("results", [])


def obtener_interfaces(ip):
    """Interfaces del VDOM activo"""
    inter = consultar_monitor("router/lookup", {"destination": ip}).get("results", [])
    return inter["interface"], inter["network"]

def obtener_rutas():
    #tabla de rutas activas del vdom, se pide una sola vez
    return consultar_monitor("router/ipv4").get("results", [])

def obtener_zonas():
    #interfaz -> zona a la que pertenece
    zonas = {}
    for zona in consultar_cmdb("system/zone").get("results", []):
        for miembro in zona.get("interface", []):
            zonas[miembro["interface-name"]] = zona["name"]
    return zonas

def obtener_fqdns():
    results = consultar_monitor("firewall/address-fqdns").get("results", {})
    fqdn = {}
    for datos in results.values():
        fqdn[datos["fqdn"]] = datos["addrs"]
    return fqdn

def obtener_politicas():
    return consultar_cmdb("firewall/policy").get("results", [])

def obtener_horarios():
    return consultar_cmdb("firewall.schedule/onetime").get("results", [])

def obtener_politicaid(policyid):
    result = consultar_cmdb(f"firewall/policy/{policyid}").get("results", [])
    if not result:
        raise FortiError(f"No existe la politica {policyid}")
    return result[0]

def actualizar_politica(policyid, dato):
    return actualizar_en_cmdb(f"firewall/policy",policyid, dato)
# --------------------------------------------------
# Creación
# --------------------------------------------------

def enviar_objeto_cmb(objeto):
    return crear_en_cmdb("firewall/address", objeto)


def enviar_politica(regla):
    return crear_en_cmdb("firewall/policy", regla)

def enviar_horario(horario):
    return crear_en_cmdb("firewall.schedule/onetime", horario)

def enviar_servicio(servicio):
    return crear_en_cmdb("firewall.service/custom", servicio)
