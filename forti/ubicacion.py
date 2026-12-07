import json
import ipaddress
from forti import forti_api
from config import RUTA_CLIENTE

PALABRAS_INFRA = ("sonda", "cgti", "internet", "mgmt")

def ubicacion_del_cliente(cliente):

    with open(RUTA_CLIENTE, encoding="utf-8") as archivo:
        inventario = json.load(archivo)

    informacion = []
    if cliente not in inventario["clientes"]:
        ValueError("Cliente no se encontro en el inventario")
    for fw, vdoms in inventario["clientes"][cliente].items():
        host = inventario["firewalls"][fw]
        for vdom in vdoms:
            clave = (fw, host, vdom)
            informacion.append(clave)
    return informacion


def mapa_redes(ubicaciones):
    mapa = []
    interfaz_a_zona = {}
    for fw,host,vdom in ubicaciones:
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

def es_infra(interfaz, zona):
    texto = (interfaz + " " + zona).lower()
    return any(palabra in texto for palabra in PALABRAS_INFRA)

def ubicar_ip(ip,mapa):

    ip = ipaddress.ip_network(ip, strict=False)
    ubicacion = []
    mejor = {}
    for fw, host, vdom, red, interfaz, zona in mapa:
        red = ipaddress.ip_network(red)
        if not ip.subnet_of(red):
            continue
        if vdom not in mejor or red.prefixlen > ip.prefixlen:
            mejor[vdom] = (fw,host,vdom,red,interfaz,zona)

    for fw,host,vdom,red,interfaz,zona in mejor.values():
        if es_infra(interfaz, zona):
            continue
        ubicacion.append((fw,host,vdom,interfaz,zona))
    return ubicacion

def elegir_vdom(ips, mapa):
    candidato = None
    vistos = []                                   # <- "ip en vdom" para el mensaje
    for ip in ips:
        donde = set()
        for fw, host, vdom, interfaz, zona in ubicar_ip(ip, mapa):
            donde.add((fw, host, vdom))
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
    if len(candidato) == 0:                       # <- ahora dice cuáles
        return None, "Las IPs de la fila estan en VDOM distintos: " + ", ".join(vistos)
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