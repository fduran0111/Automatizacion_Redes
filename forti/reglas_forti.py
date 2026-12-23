import ipaddress
from forti import forti_api
from reglas import servicios
import logging

logger = logging.getLogger(__name__)
#definimos la cantidad de caracteres que puede tomar el nombre de la politica
MAX_NAME_POLITICA = 35
ERRORES_API = forti_api.ERRORES
REDES_PRIVADAS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
]
CAMPO_A_FILA = {"srcaddr": "origenes", "dstaddr": "destinos", "service": "servicios"}
INTF_DEL_CAMPO = {"srcaddr": "srcintf", "dstaddr": "dstintf"}
_MAPA_OBJETOS = None

# --------------------------------------------------
# 1. INTERFACES
# --------------------------------------------------


def mapa_objetos():
    """Carga una sola vez los objetos y grupos del Forti: {nombre: objeto}, {grupo: [miembros]}."""
    global _MAPA_OBJETOS
    if _MAPA_OBJETOS is None:
        objetos = {o["name"]: o for o in forti_api.obtener_objetos()}
        grupos = {g["name"]: [m["name"] for m in g.get("member", [])]
                  for g in forti_api.obtener_grupos_objetos()}
        _MAPA_OBJETOS = (objetos, grupos)
    return _MAPA_OBJETOS

def ip_de_objeto(nombre):
    """Primera IP de un objeto o grupo (busca dentro de grupos anidados). None si no tiene."""
    objetos, grupos = mapa_objetos()
    if nombre in grupos:
        for miembro in grupos[nombre]:
            ip = ip_de_objeto(miembro)
            if ip:
                return ip
        return None
    objeto = objetos.get(nombre, {})
    if objeto.get("type", "ipmask") == "ipmask" and objeto.get("subnet"):
        return objeto["subnet"].split()[0]     # "10.30.30.10 255.255.255.255" -> "10.30.30.10"
    return None

def asignar_interfaz(ips, texto, nombre_regla, fqdn):
    """Devuelve las interfaces por donde el Forti llega a las IPs."""
    interfaces = set()
    for ip in ips:
        ip = str(ip).strip().split("/")[0]   # el lookup quiere la IP sola, sin máscara
        try:
            direccion = ipaddress.ip_address(ip)
        except ValueError:
            # no es IP: puede ser objeto/grupo del Forti o un FQDN
            ip_objeto = ip_de_objeto(ip)
            resueltas = fqdn.get(ip, [])
            if ip_objeto:
                consulta = ip_objeto
            elif resueltas:
                consulta = resueltas[0]
            else:
                consulta = "8.8.8.8"
                logger.debug("Se utilizo default")
            interfaz, red = forti_api.obtener_interfaces(consulta)
            interfaces.add(interfaz)
            continue
        interfaz, red = forti_api.obtener_interfaces(ip)

        if red == "0.0.0.0/0" and any(direccion in privada for privada in REDES_PRIVADAS):
            raise ValueError(f"IP: {ip}. No tiene ruta propia, sale por la default")
        interfaces.add(interfaz)
    interfaces = sorted(interfaces)

    logger.debug(f"Interfaz {texto.capitalize()} ({', '.join(str(i) for i in ips)}): {', '.join(interfaces)}. Regla: {nombre_regla}")
    return interfaces

def a_zonas(interfaces, zonas):
    """["v_91_root", "port1"] -> ["SONDA", "port1"]"""
    return sorted({zonas.get(interfaz, interfaz) for interfaz in interfaces})

def primer_puerto(servicio, catalogo):

    info = catalogo.datos.get(servicio, {})
    for protocolo in ("tcp", "udp"):
        puertos = info.get(protocolo, [])
        if puertos:
            return protocolo, int(str(puertos[0]).split("-")[0])
    return None

def ip_para_lookup(entrada, fqdns, nombre_a_fqdn, nombre_regla):
    """La IP tal cual, una IP de la red, o la primera que resolvió el Forti. None si no se puede."""
    valor = nombre_a_fqdn.get(entrada.strip(), entrada.strip())  # nombre de objeto -> IP o fqdn
    if es_ip(valor):
        return valor
    try:
        red = ipaddress.ip_network(valor, strict=False)
        return str(red[2]) if red.num_addresses > 2 else str(red[0])
    except ValueError:
        pass      #no es una red, sigue como fqdn
    ips = fqdns.get(valor, [])
    if ips:
        return ips[0]
    logger.warning(f"{nombre_regla}: {entrada} no tiene IP (wildcard o sin resolver), no se pudo verificar")
    return None
 
# --------------------------------------------------
# 2. OBJETOS
# --------------------------------------------------
def es_ip(texto):
    try:
        ipaddress.ip_address(texto)
        return True
    except ValueError:
        return False
 
def construir_objeto(direccion):
 
    red = ipaddress.ip_network(direccion, strict=False)
 
    if red.version != 4:
        return None, f"IPV6 no soporta hasta el momento"
 
    if red.prefixlen == 32:
        nombre = "HOST_" + str(red.network_address).replace(".","_")
    else:
        nombre = (
            "NET_"
            + str(red.network_address).replace(".", "_")
            + f"_{red.prefixlen}"
        )
    objeto = {
        "name": nombre ,
        "type": "ipmask",
        "subnet": f"{red.network_address} {red.netmask}",
        "comment" : "Objeto creado mediante automatizacion"             
    }
 
    return objeto, None
 
#consumimos la subnet que llega de un objeto, para asi poder normalizar el formato (ej: 192.168.1.0 255.255.255.0)
def normalizar_subnet(subnet):
    try:
        partes = str(subnet).split()
 
        if len(partes) == 2:
            red = ipaddress.ip_network(f"{partes[0]}/{partes[1]}", strict=False)
        elif len(partes) == 1:
            red = ipaddress.ip_network(partes[0], strict=False)
        else:
            return None
        return red if red.version==4 else None
    except ValueError:
        return None
 
#devuelve la clave para buscar una direccion en el mapa:
#ip -> "10.1.1.1/32" | dominio u objeto -> en minusculas
def clave_direccion(direccion):
    try:
        return str(ipaddress.ip_network(direccion, strict=False))
    except ValueError:
        return direccion.lower()

#funcion para devolver "IP" : "Nombre" --> de cada objeto
def mapear_objetos_por_ip(objetos):
 
    mapa = {}
    for objeto in objetos:
        nombre = objeto.get("name")
        if not nombre:
            continue
 
        #objeto fqdn: se busca por su dominio
        if objeto.get("type") == "fqdn":
            mapa.setdefault(objeto.get("fqdn", "").lower(), nombre)
 
        #objeto ip o red: se busca por su red
        else:
            red = normalizar_subnet(objeto.get("subnet",""))
            if red is not None:
                mapa.setdefault(str(red), nombre)
 
        #todos (incluidos grupos) tambien se buscan por su nombre
        mapa.setdefault(nombre.lower(), nombre)
    return mapa
 
#Funcion para comparar direcciones con los nombres de objetos
def comparar_direcciones(dir_unicas,objetos):
  
    mapa = mapear_objetos_por_ip(objetos)
    faltantes = []
 
    for direccion in dir_unicas:
        #si ya esta en el mapa (por ip, dominio o nombre) no hay que crear nada
        clave = clave_direccion(direccion)
        if clave in mapa:
            continue
 
        try:
            red = ipaddress.ip_network(direccion, strict=False)
        except ValueError:
            #sin punto es un nombre de objeto que ya no existe en el forti
            if "." not in direccion:
                logger.debug(f"{direccion} -> NO EXISTE EN EL FORTI, revisar")
                continue
            #con punto es un dominio que hay que crear
            logger.debug(f"{direccion} -> OBJETO FQDN FALTANTE")
            faltantes.append(clave)
            continue
 
        if red.version != 4:
            logger.warning(f"{direccion} -> Programa no soporta IPV6 por el momento")
            continue
 
        logger.debug(f"{direccion} -> OBJETO FALTANTE")
        faltantes.append(str(red))
   
 
    return faltantes
 
def revision_objetos(unicas):
    """Baja los objetos y grupos del Forti y devuelve (objetos, faltantes)."""
    objetos = forti_api.obtener_objetos() + forti_api.obtener_grupos_objetos()
    faltantes = comparar_direcciones(unicas, objetos)
    return objetos, faltantes

def crear_objetos_faltantes(faltantes):
    if not faltantes:
        logger.info("No hay objetos por crear")
        return

 
    objetos = []
 
    for direccion in faltantes:
        objeto, error = construir_objeto(direccion)
        if error:
            logger.error(f"[ERROR]: {error}")
            continue
 
        objetos.append(objeto)
        #los de ip muestran su subnet, los fqdn su dominio
        valor = objeto.get("subnet") or objeto.get("fqdn")
        logger.debug(f"{objeto['name']} -> {valor}")
 
    if not objetos:
        logger.info("No hay objetos validos para crear")
        return
 

 
    for objeto in objetos:
        try:
            forti_api.enviar_objeto_cmb(objeto)
 
        except ERRORES_API as error:
            logger.error(f"No se pudo crear {objeto['name']}: {error}")
 
#consumimos las solicitudes del excel, para identificar las filas que compartan mismo destino y puerto, para crear 1 regla en vez de crear individualmente
def agrupar_solicitudes(solicitudes):
 
    grupos = {}
 
    for solicitud in solicitudes:
 
        if solicitud["estado"] != "VALIDADA":
            continue
 
        #la fecha de expiracion tambien va en la clave: filas con distinta
        #expiracion no pueden ir en la misma politica (solo tiene un horario)
        clave = (
            tuple(sorted(solicitud["destinos"])),
            tuple(sorted(solicitud["servicios"])),
            solicitud.get("expiracion"),
        )
        #si no existe destino o servicio en grupos, crea un nuevo grupo para trabajar
        if clave not in grupos:
            grupos[clave] = {
                #elegimos nosotros los nombres de las claves
                "filas": [],
                "origenes":[],
                "destinos": solicitud["destinos"],
                "servicios": solicitud["servicios"],
                "expiracion": solicitud.get("expiracion"),
                "advertencias" : [],
                "hacia_internet": solicitud.get("hacia_internet", False),
            }
        #aqui si ya existe destinos y servicios en el grupo se salta el if ya que ya existe este grupo y toma el grupo de la solicitud anterior.
        grupo_actual = grupos[clave]
        grupo_actual["filas"].append(str(solicitud["fila_excel"]))
 
        for origen in solicitud.get("origenes"):
            if origen not in grupo_actual["origenes"]:
                grupo_actual["origenes"].append(origen)
 
        for advertencia in solicitud.get("advertencias", []):
            if advertencia not in grupo_actual["advertencias"]:
                grupo_actual["advertencias"].append(advertencia)
    agrup_soli = []
    for grupo in grupos.values():
        soli = {
            "fila_excel": "-".join(grupo["filas"]),
            "ticket" : solicitudes[0].get("ticket", "SIN_TICKET"),
            "origenes": grupo["origenes"],
            "destinos": grupo["destinos"],
            "servicios": grupo["servicios"],
            "expiracion": grupo["expiracion"],
            "estado": "VALIDADA",
            "errores": [],
            "advertencias": grupo["advertencias"],
            "hacia_internet": grupo["hacia_internet"],
        }
        agrup_soli.append(soli)
    return agrup_soli

def fqdns_de_solicitudes(solicitudes):
    """FQDN (sin wildcard) que aparecen en las reglas validadas."""
    nombres = set()
    for solicitud in solicitudes:
        if solicitud["estado"] != "VALIDADA":
            continue
        for valor in solicitud["origenes"] + solicitud["destinos"]:
            valor = str(valor).strip()
            try:
                ipaddress.ip_network(valor, strict=False)
                continue                     # es IP, no se espera
            except ValueError:
                pass
            if not valor.startswith("*"):
                nombres.add(valor)
    return sorted(nombres)

# --------------------------------------------------
# 3. REGLAS
# --------------------------------------------------
def nombres(lista_forti):

    list_name = set()
    for nombre in lista_forti:
        list_name.add(nombre["name"])

    return (list_name)

def campo_distinto(politica, objs_origen, objs_destino, servicios):
    """Si la politica se diferencia de la fila en UN solo campo, devuelve ese campo. Si no, None."""
    fila = {"srcaddr": set(objs_origen), "dstaddr": set(objs_destino), "service": set(servicios)}
    distintos = [campo for campo in fila if nombres(politica[campo]) != fila[campo]]
    if len(distintos) == 1:
        return distintos[0]
    return None

def politicas_ampliables(politicas, intf_origen, intf_destino, objs_origen, objs_destino, servicios, horario, nat):
    """Politicas accept y activas, mismo horario y NAT, que difieren en un solo campo -> [(politica, campo)]"""
    encontradas = []
    fila_intf = {"srcintf": set(intf_origen), "dstintf": set(intf_destino)}
    for politica in politicas:
        if politica["status"] == "disable" or politica["action"] != "accept":
            continue
        if politica.get("schedule") != horario or (politica.get("nat") == "enable") != nat:
            continue
        campo = campo_distinto(politica, objs_origen, objs_destino, servicios)
        if campo is None:
            continue
        #la interfaz del lado que crece puede ser nueva (se agrega), la del otro lado tiene que estar
        lado_que_crece = INTF_DEL_CAMPO.get(campo)
        calza = True
        for lado in ("srcintf", "dstintf"):
            if lado != lado_que_crece and not fila_intf[lado] <= nombres(politica[lado]):
                calza = False
        if calza:
            encontradas.append((politica, campo))
    return encontradas

def nombres_o_futuros(direcciones, mapa):
    """Nombre del objeto en el Forti, o el que va a tener cuando se cree (HOST_x / NET_x)."""
    lista = []
    for direccion in direcciones:
        nombre = mapa.get(clave_direccion(direccion))
        if nombre is None:
            try:
                objeto, _ = construir_objeto(direccion)
                nombre = objeto["name"] if objeto else direccion
            except ValueError:      # fqdn que no existe (igual queda en REVISAR)
                nombre = direccion
        lista.append(nombre)
    return lista
def nombres_objetos(direcciones, mapa_objetos, tipo):
 
    nombres = []
 
    for direccion in direcciones:
 
        #se busca con la misma clave que el mapa (ip con /32, dominio u objeto en minusculas)
        nombre = mapa_objetos.get(clave_direccion(direccion))
 
        #validacion del objeto si no hay avisa error
        if nombre is None:
            raise ValueError(f"No existe objeto para el {tipo}: {direccion}")
 
        #la aplilamos a la lista de nombres con el formato del forti
        nombres.append({"name": nombre})
 
    return nombres
 
def nombre_horario(fecha):
    if fecha is None:
        return "always"
    return "EXP_" + fecha.strftime("%Y%m%d")
 
def comando_reglas(solicitud, mapa_objetos, origen, destino, nat=False):
 
    return {
        "name": nombre_politica(solicitud),
        "srcintf": [{"name": nombre} for nombre in origen],
        "dstintf": [{"name": nombre} for nombre in destino],
        "srcaddr": nombres_objetos(
            solicitud["origenes"], mapa_objetos, "origen"
        ),
        "dstaddr": nombres_objetos(
            solicitud["destinos"], mapa_objetos, "destino"
        ),
        "service": [{"name": nombre} for nombre in solicitud["servicios"]],
        "action": "accept",
        "schedule": nombre_horario(solicitud.get("expiracion")),
        "nat": "enable" if nat else "disable",
        "logtraffic": "all",
        "status": "enable",
        "comments": f"Ticket: {solicitud.get('ticket', 'SIN_TICKET')} | Filas Excel: {solicitud['fila_excel']} | Creado mediante automatizacion"[:1023] 
    }
 
 
#descarga las politicas del forti para no preguntar por reglas ya creadas
#se reconocen por nombre y tambien por contenido (origen + destino + servicios)
def obtener_nombres_politicas():
    try:
        politicas = forti_api.obtener_politicas()
    except ERRORES_API as error:
        logger.warning(f"No se pudieron leer las políticas del Forti: {error}")
        return None
 
    nombres = set()
    firmas = {}
    for politica in politicas:
        nombres.add(politica.get("name"))
        firma = (
            frozenset(item.get("name") for item in politica.get("srcaddr", [])),
            frozenset(item.get("name") for item in politica.get("dstaddr", [])),
            frozenset(item.get("name") for item in politica.get("service", [])),
        )
        firmas.setdefault(firma, politica.get("name") or f"ID {politica.get('policyid')}")
    return {"nombres": nombres, "firmas": firmas}
 
#quita del excel las filas que ya tienen politica en el forti (por nombre FILA-x o FILA-x-y)
def quitar_filas_creadas(solicitudes, existentes):
    if not solicitudes:
        return []
    #todas las filas son del mismo ticket, el prefijo sale de la primera
    prefijo = f"{solicitudes[0].get('ticket', 'SIN_TICKET')}-F"

    filas_creadas = set()
    for nombre in existentes["nombres"]:
        if nombre and nombre.startswith(prefijo):
            #"INC123-F6-29" -> ["6", "29"]
            for fila in nombre[len(prefijo):].split("-"):
                filas_creadas.add(fila)

    pendientes = []
    for solicitud in solicitudes:
        if str(solicitud["fila_excel"]) in filas_creadas:
            continue
        pendientes.append(solicitud)
    return pendientes
 
def nombre_politica(solicitud):
    
    ticket = solicitud.get("ticket", "SIN_TICKET")
    return f"{ticket}-F{solicitud['fila_excel']}"[:MAX_NAME_POLITICA]

def preparar_lookup(solicitudes):
    """Datos que se piden una sola vez al Forti antes de revisar las filas."""
    #nombre de objeto -> su fqdn o su ip (para hacer lookup por nombre)
    nombre_a_fqdn = {}
    for d in forti_api.obtener_objetos():
        if d.get("type") == "fqdn":
            nombre_a_fqdn[d["name"]] = d["fqdn"]
        elif d.get("type") == "ipmask":
            nombre_a_fqdn[d["name"]] = d["subnet"].split()[0]

    pendientes = [nombre_a_fqdn.get(f, f) for f in fqdns_de_solicitudes(solicitudes)]
    fqdns = forti_api.esperar_fqdns(
        [p for p in pendientes if not p.startswith("*") and not es_ip(p)]
    )

    #los servicios que se van a crear aun no estan en puerto.json: se agregan para poder hacer el lookup
    catalogo = servicios.cargar_catalogo()
    for solicitud in solicitudes:
        for nuevo in solicitud.get("servicios_nuevos", []):
            catalogo.datos.setdefault(nuevo["name"], servicios.convertir_servicio(nuevo))

    return {
        "nombre_a_fqdn": nombre_a_fqdn,
        "fqdns": fqdns,
        "catalogo": catalogo,
        "acciones": {p["policyid"]: p["action"] for p in forti_api.obtener_politicas()},
    }

def interfaz_internet():
    """Interfaz por donde el VDOM sale a Internet, o None."""
    try:
        interfaz, _ = forti_api.obtener_interfaces("8.8.8.8")
    except (KeyError, TypeError):
        return None      #el VDOM no tiene ruta default
    return interfaz

def necesita_nat(destino_inter):
    salida = interfaz_internet()
    return salida is not None and destino_inter == [salida]

def interfaces_de(solicitud, nombre_regla, fqdns):
    """Devuelve (origen_inter, destino_inter, motivo). Si motivo no es None, la fila no sirve."""
    try:
        origen_inter = asignar_interfaz(solicitud["origenes"], "origen", nombre_regla, fqdns)
        destino_inter = asignar_interfaz(solicitud["destinos"], "destino", nombre_regla, fqdns)
    except (ValueError, KeyError) + ERRORES_API as error:
        return None, None, f"error al buscar interfaz: {error}"
    # sin interfaz no se puede crear la política (ej: solo FQDN)
    if not origen_inter or not destino_inter:
        return None, None, "no se pudo deducir la interfaz"
    if origen_inter == destino_inter:
        return None, None, "interfaz origen y destino iguales"
    for interfaz in origen_inter + destino_inter:
        if interfaz.lower().startswith("mgmt"):
            return None, None, f"Sale por {interfaz} (administracion). revisar la ruta"
    return origen_inter, destino_inter, None

def revisar_lookup(solicitud, origen_inter, nombre_regla, contexto):
    """Pregunta al Forti que politica atrapa cada combinacion.
    Devuelve (denegadas, ya_permitida): ids deny, y ids que ya lo permiten (o None)."""
    fqdns = contexto["fqdns"]
    nombre_a_fqdn = contexto["nombre_a_fqdn"]

    ips_origen = [ip for e in solicitud["origenes"]
                  if (ip := ip_para_lookup(e, fqdns, nombre_a_fqdn, nombre_regla))]
    ips_destino = [ip for e in solicitud["destinos"]
                   if (ip := ip_para_lookup(e, fqdns, nombre_a_fqdn, nombre_regla))]
    sin_verificar = (len(ips_origen) < len(solicitud["origenes"])
                     or len(ips_destino) < len(solicitud["destinos"]))

    atrapados = []
    cubre = {} 
    for ip_o in ips_origen:
        #cada ip se revisa entrando por su propia interfaz
        interfaz_o, _ = forti_api.obtener_interfaces(ip_o)
        for ip_d in ips_destino:
            for servicio in solicitud["servicios"]:
                par = primer_puerto(servicio, contexto["catalogo"])
                if par:
                    protocolo, puerto = par
                    pid = forti_api.politica_que_atrapa(
                        interfaz_o, ip_o, ip_d, protocolo, puerto)
                    atrapados.append(pid)
                    cubre.setdefault(pid, set()).add(ip_d)

    # 1. Si algo de lo verificado cae en un deny, se omite siempre
    denegadas = sorted({pid for pid in atrapados if contexto["acciones"].get(pid) == "deny"})

    # 2. Si todo está verificado y ya permitido, no hace falta crearla
    ya_permitida = None
    if not sin_verificar and atrapados and all(pid != 0 for pid in atrapados):
        ya_permitida = " | ".join(
            f"{pid} ({', '.join(sorted(cubre[pid]))})" for pid in sorted(cubre))
    return denegadas, ya_permitida

def construir_reglas(solicitudes, mapa_objetos, existentes):

    contexto = preparar_lookup(solicitudes)
    zonas = forti_api.obtener_zonas()    
    reglas = []

    for solicitud in solicitudes:
        #continuan solo las validas(las revisar no se convierten en regla)
        if solicitud["estado"] != "VALIDADA":
            continue

        nombre_regla = nombre_politica(solicitud)

        #se traducen las ips a nombres de objetos (falla si falta alguno)
        try:
            nombres_objetos(solicitud["origenes"], mapa_objetos, "origen")
            nombres_objetos(solicitud["destinos"], mapa_objetos, "destino")
        except ValueError as error:
            logger.warning(f"{nombre_regla}: {error}")
            continue

        origen_inter, destino_inter, motivo = interfaces_de(solicitud, nombre_regla, contexto["fqdns"])
        if motivo:
            logger.warning(f"{nombre_regla}: {motivo}, se omite")
            continue

        denegadas, ya_permitida = revisar_lookup(solicitud, origen_inter, nombre_regla, contexto)
        if denegadas:
            logger.warning(f"{nombre_regla}: bloqueada por política(s) deny {denegadas}, se omite")
            continue
        if ya_permitida:
            logger.info(f"{nombre_regla}: ya permitida por política(s) {ya_permitida}, se omite")
            continue

        #NAT solo si seguridad dice Internet y el Forti confirma que sale por la default
        nat = solicitud.get("hacia_internet", False) and necesita_nat(destino_inter)
        if nat:
            logger.info(f"{nombre_regla}: sale a Internet por {destino_inter[0]}, NAT activado")

        try:
            reglas.append(comando_reglas(solicitud, mapa_objetos, a_zonas(origen_inter, zonas), a_zonas(destino_inter, zonas), nat))
        except (ValueError, KeyError, TypeError) as error:
            logger.warning(f"Fila {solicitud.get('fila_excel', '?')}: {error}")

    return reglas

def revisar_politicas(solicitudes):
    """Sin crear nada: qué filas no se pueden crear y cuáles ya están permitidas."""
    contexto = preparar_lookup(solicitudes)
    zonas = forti_api.obtener_zonas()
    politicas = forti_api.obtener_politicas()
    mapa = mapear_objetos_por_ip(forti_api.obtener_objetos() + forti_api.obtener_grupos_objetos())
    ampliables = {}
    problemas = {}    # nombre_regla -> motivo
    permitidas = {}   # nombre_regla -> ids de politicas que ya lo permiten
    #politica -> campo que ya le amplia otra fila de este mismo ticket
    ampliando = {}

    for solicitud in solicitudes:
        nombre_regla = nombre_politica(solicitud)

        origen_inter, destino_inter, motivo = interfaces_de(solicitud, nombre_regla, contexto["fqdns"])
        if motivo:
            problemas[nombre_regla] = motivo
            continue
        solicitud["interfaces"] = f"{', '.join(origen_inter)} -> {', '.join(destino_inter)}"   

        denegadas, ya_permitida = revisar_lookup(solicitud, origen_inter, nombre_regla, contexto)
        if denegadas:
            problemas[nombre_regla] = f"bloqueada por política(s) deny {denegadas}"
        elif ya_permitida:
            permitidas[nombre_regla] = ya_permitida
        else:
            objs_o = nombres_o_futuros(solicitud["origenes"], mapa)
            objs_d = nombres_o_futuros(solicitud["destinos"], mapa)
            horario = nombre_horario(solicitud.get("expiracion"))
            nat = solicitud.get("hacia_internet", False) and necesita_nat(destino_inter)
            candidatas = politicas_ampliables(politicas, a_zonas(origen_inter, zonas), a_zonas(destino_inter, zonas),
                                              objs_o, objs_d, solicitud["servicios"], horario, nat)
            #si otra fila ya amplia esa politica en OTRO campo no se usa:
            #crecer en dos campos abre combinaciones que nadie pidio
            libres = []
            for politica, campo in candidatas:
                campo_tomado = ampliando.get(politica["policyid"])
                if campo_tomado and campo_tomado != campo:
                    logger.info(f"{nombre_regla}: la politica {politica['policyid']} ya se amplia en "
                                f"{campo_tomado} por otra fila, se crea una politica nueva")
                    continue
                libres.append((politica, campo))
            candidatas = libres

            if len(candidatas) == 1:
                politica, campo = candidatas[0]
                #queda anotado para las filas que vienen
                ampliando[politica["policyid"]] = campo
                intf = a_zonas(origen_inter, zonas) if campo == "srcaddr" else a_zonas(destino_inter, zonas)
                ampliables[nombre_regla] = {"policyid": politica["policyid"], "name": politica["name"],
                                            "campo": campo, "interfaces": intf}
            elif len(candidatas) > 1:
                ids = [p["policyid"] for p, _ in candidatas]
                problemas[nombre_regla] = f"Hay {len(candidatas)} políticas que se podrían ampliar {ids}, revisar manualmente"
    return problemas, permitidas, ampliables


def crear_politicas(reglas):
    """Crea las politicas y devuelve cuantas fallaron."""

    #validamos si no hay reglas no se pregunta nada
    if not reglas:
        logger.info("No hay reglas para crear.")
        return 0
    
    #se crean una por una, si falla alguna avisa y sigue con las demas
    fallidas = 0
    for regla in reglas:
        try:
            forti_api.enviar_politica(regla)
        except ERRORES_API as error:
            logger.error(f"No se pudo crear {regla['name']}: {error}")
            fallidas += 1

    return fallidas

def ampliar_politicas(solicitudes, objetos):
    #Agrega a una politica existente el origen, destino o servicio que le falta. Devuelve cuantas fallaron.
    mapa = mapear_objetos_por_ip(objetos)
    fallidas = 0
    for solicitud in solicitudes:
        if solicitud.get("accion") != "ampliar_politica":
            continue
        pid = solicitud["policyid"]
        campo = solicitud["campo_ampliar"]
        try:
            if campo == "service":
                pedidos = solicitud["servicios"]
            else:
                pedidos = [o["name"] for o in nombres_objetos(solicitud[CAMPO_A_FILA[campo]], mapa, campo)]
            politica = forti_api.obtener_politicaid(pid)
            actuales = nombres(politica[campo])
            nuevos = [n for n in pedidos if n not in actuales]
            if not nuevos:
                logger.info(f"La politica {pid} ya tiene {pedidos} en {campo}")
                continue
            lista_completa = politica[campo] + [{"name": n} for n in nuevos]
            base = politica.get("comments", "").split(" | +")[0]
            comentario = (base + f" | +{','.join(nuevos)} Ticket: {solicitud.get('ticket')} F{solicitud['fila_excel']}")[:1023]
            cambios = {campo: lista_completa, "comments": comentario}
            lado = INTF_DEL_CAMPO.get(campo)
            if lado:
                faltan = [i for i in solicitud.get("intf_ampliar", []) if i not in nombres(politica[lado])]
                if faltan:
                    cambios[lado] = politica[lado] + [{"name": i} for i in faltan]
                    logger.info(f"Politica {pid}: se agrega la interfaz {faltan}")
            forti_api.actualizar_politica(pid, cambios)
            logger.info(f"Ticket {solicitud['ticket']}: politica {pid} {campo}. Antes: {sorted(actuales)}. Nuevo: {nuevos}")
        except (*ERRORES_API, ValueError) as error:
            logger.error(f"No se pudo ampliar la politica {pid}: {error}")
            fallidas += 1
    return fallidas
# --------------------------------------------------
# 4. CONSULTAR POLÍTICAS EXISTENTES
# --------------------------------------------------
 
def unir_nombres(lista):
    nombres = []
    # si la lista viene como None(la politica no tiene ese campo), se usa como lista vacia
    for item in lista or []:
        #se saca el nombre de cada elemento si esta vacia se pone ?
        nombres.append(item.get("name","?"))
    #si no habia ninguno, se muestra "-" para no dejarlo en blanco
    if not nombres:
        return "-"
    #se unen con " , " para mostrarlos en una sola linea
    return ", ".join(nombres)
 
 
def filtrar_politicas(politicas, texto=""):
 
    # Se ignoran espacios y mayúsculas: "FILA", "fila" y " Fila " buscan lo mismo
    texto = texto.strip().lower()
 
    # Sin filtro (Enter vacío): se devuelven todas
    if texto == "":
        return politicas
 
    encontradas = []
 
    for politica in politicas:
 
        # Se junta en un solo texto todo lo que se puede buscar de esta política
        donde_buscar = " ".join([
            str(politica.get("policyid", "")),
            str(politica.get("name", "")),
            unir_nombres(politica.get("srcintf")),
            unir_nombres(politica.get("dstintf")),
            unir_nombres(politica.get("srcaddr")),
            unir_nombres(politica.get("dstaddr")),
            unir_nombres(politica.get("service")),
        ]).lower()
 
        # ¿El filtro aparece en alguna parte?
        if texto in donde_buscar:
            encontradas.append(politica)
 
    return encontradas
 
 
