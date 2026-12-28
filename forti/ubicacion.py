import json
import ipaddress
import difflib
import unicodedata
from forti import forti_api
from config import RUTA_CLIENTE
import logging

logger = logging.getLogger(__name__)

ZONAS_INFRA = ("SONDA", "CGTI", "INTERNET")
PARECIDO_MINIMO = 0.75

#errores del inventario (configuracion), no del excel del solicitante
class ErrorInventario(Exception):
    pass

#deja el nombre comparable: sin tildes, mayusculas, espacios ni signos
def normalizar_nombre(texto):
    sin_tildes = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode()
    return "".join(letra for letra in sin_tildes.lower() if letra.isalnum())

def ubicacion_del_cliente(cliente):

    #si el inventario no esta o esta vacio se avisa claro
    try:
        with open(RUTA_CLIENTE, encoding="utf-8") as archivo:
            inventario = json.load(archivo)
    except FileNotFoundError:
        raise ErrorInventario(f"No existe {RUTA_CLIENTE.name}, hay que copiarlo en la carpeta datos") from None
    except json.JSONDecodeError as error:
        raise ErrorInventario(f"{RUTA_CLIENTE.name} esta vacio o mal escrito (linea {error.lineno})") from None

    buscado = normalizar_nombre(cliente)
    #nombre normalizado -> nombre como esta en el inventario
    por_nombre = {normalizar_nombre(nombre): nombre for nombre in inventario["clientes"]}
    clave_cliente = por_nombre.get(buscado)

    if clave_cliente is None:
        #si se parece a alguno se sugiere, pero no se elige solo
        parecidos = difflib.get_close_matches(buscado, por_nombre, n=3, cutoff=PARECIDO_MINIMO)
        if parecidos:
            sugerencias = ", ".join(por_nombre[p] for p in parecidos)
            raise ValueError(f"Cliente no se encontro en el inventario, ¿quisiste decir {sugerencias}?")
        raise ValueError("Cliente no se encontro en el inventario")

    informacion = []
    for fw, vdoms in inventario["clientes"][clave_cliente].items():
        if fw not in inventario["firewalls"]:
            raise ErrorInventario(f"El Forti {fw} del cliente {clave_cliente} no esta en firewalls del inventario")
        host = inventario["firewalls"][fw]
        if not vdoms:      #no se conocen los VDOM, se le preguntan al Forti
            logger.warning(f"{clave_cliente} no tiene VDOM en el inventario para {fw}, se elige segun las IPs de cada fila")
            forti_api.configurar_forti(fw, host, "root")
            vdoms = forti_api.obtener_vdoms()
        for vdom in vdoms:
            clave = (fw, host, vdom)
            informacion.append(clave)
    return informacion
def redes_repetidas(mapa):
    """Redes que aparecen en 2 o más VDOM del cliente."""
    vdoms_por_red = {}
    for fw, host, vdom, red, interfaz, zona in mapa:
        if red not in vdoms_por_red:
            vdoms_por_red[red] = set()
        vdoms_por_red[red].add((fw, vdom)) 
    return {red for red, vdoms in vdoms_por_red.items() if len(vdoms) >= 2}

def mapa_redes(ubicaciones):
    mapa = []
    for fw,host,vdom in ubicaciones:
        interfaz_a_zona = {}
        forti_api.configurar_forti(fw,host,vdom)
        resultado = forti_api.consultar_monitor("router/ipv4", {"vdom": vdom}).get("results", [])
        zonas = forti_api.consultar_cmdb("system/zone", {"vdom": vdom}).get("results", []) 
        
        for zona in zonas:
            for miembro in zona["interface"]:
                interfaz_a_zona[miembro["interface-name"]] = zona["name"]

        for datos in resultado:
            if datos["type"] == "connect" or datos["type"] == "static":
                if datos["ip_mask"] != "0.0.0.0/0" and datos["interface"] != "Null":
                    ip, interface = datos["ip_mask"], datos["interface"]
                    zona = interfaz_a_zona.get(interface, "") 
                    mapa.append((fw,host,vdom,ip,interface, zona))

    return mapa

def es_infra(interfaz, red, zona, repetidas):
    if interfaz.lower().startswith("mgmt"):   # administracion del Forti
        return True
    return zona.upper() in ZONAS_INFRA or str(red) in repetidas
def ubicar_ip(ip,mapa,repetidas):

    ip = ipaddress.ip_network(ip, strict=False)
    ubicacion = []
    mejor = {}
    for fw, host, vdom, red, interfaz, zona in mapa:
        red = ipaddress.ip_network(red)
        if not ip.subnet_of(red):
            continue
        clave = (fw, vdom)
        if clave not in mejor or red.prefixlen > mejor[clave][3].prefixlen:
            mejor[clave] = (fw,host,vdom,red,interfaz,zona)

    for fw,host,vdom,red,interfaz,zona in mejor.values():
        if es_infra(interfaz, red, zona, repetidas):
            continue
        ubicacion.append((fw,host,vdom,interfaz,zona, red.prefixlen))
    return ubicacion

def elegir_vdom(ips, mapa):
    repetidas = redes_repetidas(mapa)
    candidato = None
    vistos = []
    puntaje = {}                                   # <- "ip en vdom" para el mensaje
    for ip in ips:
        donde = set()
        for fw, host, vdom, interfaz, zona, prefijo in ubicar_ip(ip, mapa, repetidas):
            donde.add((fw, host, vdom))
            puntaje[fw,host,vdom] = puntaje.get((fw,host,vdom), 0) + prefijo
        if not donde:
            continue
        vdoms = sorted(u[2] for u in donde)       # <- solo el nombre del VDOM
        vistos.append(f"{ip} en {'/'.join(vdoms)}")
        if candidato is None:
            candidato = donde
        else:
            candidato = candidato & donde

    if candidato is None:
        return None, "Ninguna IP de la fila permite saber el VDOM"
    if len(candidato) == 1:
        return candidato.pop(), None
    if len(candidato) == 0:                      
        return None, "Las IPs de la fila estan en VDOM distintos: " + ", ".join(vistos)
    mejor = max(puntaje[u] for u in candidato)
    ganadores = [u for u in candidato if puntaje[u] == mejor]
    if len(ganadores) == 1:
        return ganadores[0], None
    return None, "VDOM ambiguo: " + ", ".join(sorted(u[2] for u in candidato))  

def ips_de_la_fila(origen, destino):
    """IPs v4 escritas en Origen y Destino. Objetos y FQDN no opinan."""
    ips = []
    for celda in (origen, destino):
        texto = str(celda or "").replace(",", " ").replace(";", " ")
        for parte in texto.split():
            try:
                red = ipaddress.ip_network(parte, strict=False)
            except ValueError:
                continue          # nombre de objeto o FQDN
            if red.version == 4:  # una IPv6 haria caer a ubicar_ip
                ips.append(parte)
    return ips