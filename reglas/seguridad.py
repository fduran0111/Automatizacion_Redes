import ipaddress
import json
from pathlib import Path
from config import RUTA_PUERTO_SEGURIDAD
 
ACCIONES = ("permitir", "advertir","bloquear")
SENTIDOS = ("lan","hacia_internet","desde_internet")
 
def cargar_puerto_seguridad(ruta = RUTA_PUERTO_SEGURIDAD):
    #Abrimos el archivo puerto_seguridad.json, si el archivo no contiene nada o si no tiene el formato da error
    try:
        with open(ruta, "r", encoding="utf-8") as archivo:
            puerto_seguridad = json.load(archivo)
    except FileNotFoundError:
        raise ValueError(f"No existe {Path(ruta).name}.")
    except json.JSONDecodeError as error:
        raise ValueError(f"{Path(ruta).name} no tiene un formato correcto: {error}")
    
    #extraemos las acciones del archivo y las categorias que contiene, las guardamos en el diccionario "acciones_por_categoria"
    acciones_por_categoria = [("por defecto", puerto_seguridad.get("por_defecto", {}))] + list(puerto_seguridad.get("categorias",{}).items())
    #aqui solo verificamos si contiene exactamente las acciones que esta en la variable "ACCIONES"
    for name, acciones in acciones_por_categoria:
        for sentido in SENTIDOS:
            if acciones.get(sentido) not in ACCIONES:
                raise ValueError(
                    f"{Path(ruta).name}: {name} necesita {sentido}"
                    f"con uno de estos valores: {", ".join(ACCIONES)}"
                )
    return puerto_seguridad
 
#funcion para clasificar si una ip es internet o lan
def ips_para_zona(direcciones, objetos):
    """Cambia nombres de objetos/grupos por sus IPs, solo para saber si son LAN o INTERNET."""
    resultado = []
    for direccion in direcciones:
        objeto = objetos.get(str(direccion).lower())
        if objeto is None:
            resultado.append(direccion)                     # IP o dominio, queda igual
        elif "member" in objeto:                            # grupo: se miran sus miembros
            miembros = [m["name"] for m in objeto["member"]]
            resultado += ips_para_zona(miembros, objetos)
        elif objeto.get("subnet"):                          # "10.30.30.10 255.255.255.255"
            resultado.append("/".join(objeto["subnet"].split()))
        else:
            resultado.append(direccion)                     # objeto fqdn u otro tipo
    return resultado

#funcion para clasificar si una ip es internet o lan
def clasificar_ip(direccion):

    #si no es IP es un dominio (normal o comodin), lo tratamos como INTERNET
    try:
        red = ipaddress.ip_network(direccion, strict=False)
    except ValueError:
        return "INTERNET"
    # 0.0.0.0/0 es "cualquier ip" y se incluye a internet
    if red.prefixlen == 0:
        return "INTERNET"
    if red.is_multicast:
        return "LAN"

    return "INTERNET" if red.is_global else "LAN" 

# funcion que clasifica si la zona de direcciones es internet o lan
def zona(direcciones):
 
    zonas = {clasificar_ip(s) for s in direcciones}
    return "INTERNET" if "INTERNET" in zonas else "LAN"
 
#funcion que identifica si va hacia internet, desde internet o es lan
def sentido_de (origenes, destinos):
 
    origen, destino = zona(origenes), zona(destinos)
    sentido = []
 
    if destino == "INTERNET":
        sentido.append("hacia_internet")
    if origen == "INTERNET":
        sentido.append("desde_internet")
    if not sentido:
        sentido.append("lan")
    return origen, destino, sentido
 
#Funcion que extrae los servicios del excel y ve si esta dentro un grupo de servicios y los separa por servicios individuales, si no muestra el servicio solo
def expandir(servicios, datos, vistos=None):
 
    vistos = vistos or set()
    if servicios in vistos:
        return []
    vistos.add(servicios)
 
    entrada = datos.get(servicios, {})
    if "grupo" not in entrada:
        return {servicios}
    miembros = []
    for miembro in entrada ["grupo"]:
        miembros += expandir(miembro,datos,vistos)
    return miembros
 
# True si el servicio abre ese puerto, suelto (3389) o dentro de un rango ("3380-3399")
def abre_puerto(entrada, proto, puerto):
    for valor in entrada.get(proto, []):
        if isinstance(valor, int):
            if valor == puerto:
                return True
        else:
            inicio, _, fin = str(valor).partition("-")
            if int(inicio) <= puerto <= int(fin or inicio):
                return True
    return False

# aqui sacamos la categoria de los servicios o servicio (kerberos - categoria = Windows interno)
# un servicio entra en una categoria por su nombre o si abre alguno de sus puertos (aunque sea dentro de un rango)
def categorias_de(servicio, datos, puerto_seguridad):
    nombre = servicio.upper()
    entrada = datos.get(servicio, {})
    categorias = []
    for categoria, acciones in puerto_seguridad["categorias"].items():
        por_nombre = nombre in (s.upper() for s in acciones.get("servicios", []))
        por_puerto = False
        for texto in acciones.get("puertos", []):          # "tcp/3389"
            proto, _, numero = texto.partition("/")
            if abre_puerto(entrada, proto, int(numero)):
                por_puerto = True
                break
        if por_nombre or por_puerto:
            categorias.append(categoria)
    return categorias

# aqui esta la funcion que recopila todo, para identificar los origen, destino y servicios para detectar warning
 
def evaluar (origenes, destinos, servicios, datos, puerto_seguridad):
 
    if not origenes or not destinos or not servicios:
        return [], []
 
    origen, destino, sentidos = sentido_de(origenes, destinos) #vemos el sentido de donde viene nuestro origen/es y destino/s
    trayecto = f"{origen} -> {destino}" #variable para mostrar en pantalla
 
    errores, advertencias = [], []
 
    if origen == "INTERNET" and destino == "INTERNET":
        advertencias.append(f"origen y destino en internet {trayecto}, escalar para aprobación")
    if zona(destinos) == "INTERNET" and len({clasificar_ip(i) for i in destinos}) > 1:
        #empieza con "Destino:" para que el excel de revision pinte la columna F
        advertencias.append("Destino: existe LAN y INTERNET en la misma fila, escalar para aprobación")
 
    for servicio in servicios:
        for real in expandir(servicio, datos): #real va tomar el valor de que venga de vuelta de la funcion expandir, si servicio es un grupo(email access), real sera (DNS", "IMAP",etc)
            categorias = categorias_de(real, datos, puerto_seguridad)
            if real != servicio:
                via = f"(dentro de {servicio})"
            else:
                via = ""
            acciones_por_categoria = []
            #obtenemos las acciones de cada categoria
            for c in categorias:
                configuracion_accion= puerto_seguridad["categorias"][c] #aqui guardamos la configuracion de las acciones de la categoria: window interno (lan:permitir...)
                acciones_por_categoria.append((c, configuracion_accion))
            if not acciones_por_categoria:
                acciones_por_categoria.append(("sin categoría",puerto_seguridad["por_defecto"]))
       
            for categoria, acciones in acciones_por_categoria:
                 for sentido in sentidos:
                    accion = acciones[sentido] #aqui acciones[sentido] me arroja que si sentido es "hacia internet" y ve si la categoria la permite, me dara permitir, advertir o bloquear
                    texto_info = f"{real}{via} [{categoria}] no permitido en {trayecto}"
                    if accion == "bloquear":
                        errores.append(f"Seguridad: {texto_info}")
                    if accion == "advertir":
                        advertencias.append(f"{real}{via} en {trayecto}, escalar para aprobación")
    return list(set(errores)), list(dict.fromkeys(advertencias)) #elimina errores y advertencias repetidas.