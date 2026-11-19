import ipaddress
from forti import forti_api
from reglas import servicios
from config import ESTADO_POLICY
import logging

logger = logging.getLogger(__name__)
#definimos la cantidad de caracteres que puede tomar el nombre de la politica
MAX_NAME_POLITICA = 35
#interfaces que no se ofrecen al usuario
EXCLUIDAS = {"fortilink", "mgmt1", "mgmt2", "modem"}
ERRORES_API = forti_api.ERRORES
REDES_PRIVADAS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
]
# --------------------------------------------------
# 1. INTERFACES
# --------------------------------------------------
 
def asignar_interfaz(ips, texto, nombre_regla, fqdn):
    """Devuelve las interfaces por donde el Forti llega a las IPs."""
    interfaces = set()
    for ip in ips:
        ip = str(ip).strip().split("/")[0]   # el lookup quiere la IP sola, sin máscara
        try:
            direccion = ipaddress.ip_address(ip)
        except ValueError:
            resueltas = fqdn.get(ip, [])
            if resueltas:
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

    logger.info(f"{texto.capitalize()}: {', '.join(interfaces)}. Regla: {nombre_regla}")
    return interfaces

def primer_puerto(servicio, catalogo):

    info = catalogo.datos.get(servicio, {})
    for protocolo in ("tcp", "udp"):
        puertos = info.get(protocolo, [])
        if puertos:
            return protocolo, int(str(puertos[0]).split("-")[0])
    return None
def ip_para_lookup(entrada, fqdns, nombre_a_fqdn, nombre_regla):
    """La IP tal cual, o la primera IP que resolvió el Forti. None si no se puede."""
    entrada = entrada.strip()
    try:
        ipaddress.ip_address(entrada)
        return entrada
    except ValueError:
        fqdn = nombre_a_fqdn.get(entrada, entrada)  # nombre de objeto -> fqdn real
        ips = fqdns.get(fqdn, [])
        if ips:
            return ips[0]
        logger.warning(f"{nombre_regla}: {entrada} no tiene IP (wildcard o sin resolver), no se pudo verificar")
        return None
 
# --------------------------------------------------
# 2. OBJETOS
# --------------------------------------------------
 
def construir_objeto(direccion):
 
    try:
        red = ipaddress.ip_network(direccion, strict=False)
    except ValueError:
        #no es ip: es un dominio, se crea objeto fqdn
        if direccion.startswith("*."):
            nombre = "FQDN_WILD_" + direccion[2:]
        else:
            nombre = "FQDN_" + direccion
        objeto = {
            "name": nombre[:79],     #el forti acepta nombres de hasta 79 caracteres
            "type": "fqdn",
            "fqdn": direccion,
            "comment": "Objeto creado mediante automatizacion"
        }
        return objeto, None
 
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
            logger.info(f"{direccion} YA EXISTE EN EL DISPOSITIVO (objeto: {mapa[clave]})")
            continue
 
        try:
            red = ipaddress.ip_network(direccion, strict=False)
        except ValueError:
            #sin punto es un nombre de objeto que ya no existe en el forti
            if "." not in direccion:
                logger.warning(f"{direccion} -> NO EXISTE EN EL FORTI, revisar")
                continue
            #con punto es un dominio que hay que crear
            logger.info(f"{direccion} -> OBJETO FQDN FALTANTE")
            faltantes.append(clave)
            continue
 
        if red.version != 4:
            print(f"{direccion} -> Programa no soporta IPV6 por el momento")
            continue
 
        logger.info(f"{direccion} -> OBJETO FALTANTE")
        faltantes.append(str(red))
    print(f"[INFO] Objetos en el Forti: {len(mapa)}")
    logger.info(f"Objetos faltantes por crear: {len(faltantes)}")
 
    return faltantes
 
def crear_objetos_faltantes(faltantes):
    if not faltantes:
        logger.info("No hay objetos por crear")
        return
    print("\n---OBJETOS PENDIENTES POR CREAR ---")
 
    objetos = []
 
    for direccion in faltantes:
        objeto, error = construir_objeto(direccion)
        if error:
            print(f"[ERROR]: {error}")
            continue
 
        objetos.append(objeto)
        #los de ip muestran su subnet, los fqdn su dominio
        valor = objeto.get("subnet") or objeto.get("fqdn")
        print(f"{objeto['name']} -> {valor}")
 
    if not objetos:
        logger.info("No hay objetos validos para crear")
        return
 
    confirmacion = input(f"\n¿Desea crear {len(objetos)} objetos en el FortiGate? (si/no): ").strip().lower() #transforma la repuesta en minisculas.
 
    if confirmacion != "si":
        print("[INFO] Procedimiento cancelado")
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
 
        clave = (
            tuple(sorted(solicitud["destinos"])),
            tuple(sorted(solicitud["servicios"]))
        )
        #si no existe destino o servicio en grupos, crea un nuevo grupo para trabajar
        if clave not in grupos:
            grupos[clave] = {
                #elegimos nosotros los nombres de las claves
                "filas": [],
                "origenes":[],
                "destinos": solicitud["destinos"],
                "servicios": solicitud["servicios"],
                "advertencias" : []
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
            "origenes": grupo["origenes"],
            "destinos": grupo["destinos"],
            "servicios": grupo["servicios"],
            "estado": "VALIDADA",
            "errores": [],
            "advertencias": grupo["advertencias"],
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
 
 
def comando_reglas(solicitud, mapa_objetos, origen, destino):
 
    return {
        "name": f"FILA-{solicitud['fila_excel']}"[:MAX_NAME_POLITICA],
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
        "schedule": "always",
        "nat": "disable",
        "status": ESTADO_POLICY,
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
    filas_creadas = set()
    for nombre in existentes["nombres"]:
        if nombre and nombre.startswith("FILA-"):
            #"FILA-6-29" -> ["6", "29"]
            for fila in nombre[len("FILA-"):].split("-"):
                filas_creadas.add(fila)
 
    pendientes = []
    for solicitud in solicitudes:
        if str(solicitud["fila_excel"]) in filas_creadas:
            logger.info(f"FILA-{solicitud['fila_excel']} ya existe en el Forti, se omite")
            continue
        pendientes.append(solicitud)
    return pendientes
 
def construir_reglas(solicitudes, mapa_objetos, existentes):

    nombre_a_fqdn = {
        d["name"]: d["fqdn"]
        for d in forti_api.obtener_objetos()
        if d.get("type") == "fqdn"
    }    
    fqdns = forti_api.esperar_fqdns(
        [nombre_a_fqdn.get(f, f) for f in fqdns_de_solicitudes(solicitudes) if not nombre_a_fqdn.get(f,f).startswith("*")]
    )
    catalogo = servicios.cargar_catalogo()
    acciones = {p["policyid"]: p["action"] for p in forti_api.obtener_politicas()}
    reglas = []

    for solicitud in solicitudes:
        #continuan solo las validas(las revisar no se convierten en regla)
        if solicitud["estado"] != "VALIDADA":
            continue
 
        nombre_regla = f"FILA-{solicitud['fila_excel']}"[:MAX_NAME_POLITICA]
 
        #si ya existe una politica con ese nombre, no se pregunta por ella
        if nombre_regla in existentes["nombres"]:
            logger.info(f"{nombre_regla} ya existe en el Forti, se omite")
            continue
 
        #se traducen las ips a nombres de objetos (falla si falta alguno)
        try:
            origenes = nombres_objetos(solicitud["origenes"], mapa_objetos, "origen")
            destinos = nombres_objetos(solicitud["destinos"], mapa_objetos, "destino")
        except ValueError as error:
            logger.warning(f"{nombre_regla}: {error}")
            continue
 
        #mostramos la regla para que el usuario sepa que interfaces elegir
        print(f"\n=== {nombre_regla} ===")
        print(f"  Origen:    {', '.join(solicitud['origenes'])}")
        print(f"  Destino:   {', '.join(solicitud['destinos'])}")
        print(f"  Servicios: {', '.join(solicitud['servicios'])}")

        try:
            origen_inter = asignar_interfaz(solicitud["origenes"], "origen", nombre_regla, fqdns)
            destino_inter = asignar_interfaz(solicitud["destinos"], "destino", nombre_regla, fqdns)
        except (ValueError, KeyError) + ERRORES_API as error:
            logger.warning(f"{nombre_regla} {error}, se omite")
            continue
        if origen_inter == destino_inter:
            logger.warning(f"{nombre_regla} interfaz origen y destino iguales")
            continue
        # sin interfaz no se puede crear la política (ej: solo FQDN)
        if not origen_inter or not destino_inter:
            logger.warning(f"{nombre_regla}: no se pudo deducir la interfaz, se omite")
            continue
        ips_origen = [ip for e in solicitud["origenes"]
                      if (ip := ip_para_lookup(e, fqdns, nombre_a_fqdn, nombre_regla))]
        ips_destino = [ip for e in solicitud["destinos"]
                       if (ip := ip_para_lookup(e, fqdns, nombre_a_fqdn, nombre_regla))]

        atrapados = []
        for ip_o in ips_origen:
            for ip_d in ips_destino:
                for servicio in solicitud["servicios"]:
                    par = primer_puerto(servicio, catalogo)
                    if par:
                        protocolo, puerto = par
                        atrapados.append(forti_api.politica_que_atrapa(
                            origen_inter[0], ip_o, ip_d, protocolo, puerto))
                        
        if atrapados and all(pid != 0 for pid in atrapados):
            denegadas = sorted({pid for pid in atrapados if acciones.get(pid) == "deny"})
            if denegadas:
                logger.warning(f"{nombre_regla}: bloqueada por política(s) deny {denegadas}, se omite")
            else:
                logger.info(f"{nombre_regla}: ya permitida por política(s) {sorted(set(atrapados))}, se omite")
            continue
        try:
            reglas.append(comando_reglas(solicitud, mapa_objetos, origen_inter, destino_inter))
        except (ValueError, KeyError, TypeError) as error:
            logger.warning(f"Fila {solicitud.get('fila_excel', '?')}: {error}")

    return reglas

 
 
def mostrar_advertencias(grupos):
 
    # Quedarse solo con los grupos que tienen advertencias
    con_warnings = []
    for grupo in grupos:
        if grupo.get("advertencias"):
            con_warnings.append(grupo)
 
    # Si ninguno tiene, no se muestra nada
    if not con_warnings:
        return
 
    print("\n--- WARNINGS DE SEGURIDAD (revisar antes de crear) ---")
 
    # Cada regla con sus warnings debajo
    for grupo in con_warnings:
        print(f"\nFILA-{grupo['fila_excel']}")
        for advertencia in grupo["advertencias"]:
            print(f"  WARNING - {advertencia}")
 
def crear_politicas(reglas):
 
    #validamos si no hay reglas no se pregunta nada
    if not reglas:
        logger.info("No hay reglas para crear.")
        return
 
    #imprimimos lo que se va a crear para que el usuario confirme
    #(las que ya existian se omitieron antes, en construir_reglas)
    print("\n--- POLÍTICAS A CREAR ---")
    for regla in reglas:
        print(f"  {regla['name']}: {regla['srcintf'][0]['name']} -> {regla['dstintf'][0]['name']}")
 
    #confirmamos que el usuario quiere crear las reglas "SI" cualquier otra cosa se cancela
    confirmacion = input(f"\n¿Crear {len(reglas)} políticas (quedan deshabilitadas)? (si/no): ").strip().lower()
 
    if confirmacion != "si":
        print("[INFO] Creación de políticas cancelada.")
        return
 
    #se crean una por una, si falla alguna avisa y sigue con las demas
    for regla in reglas:
        try:
            forti_api.enviar_politica(regla)
 
        except ERRORES_API as error:
            logger.error(f"[ERROR] No se pudo crear {regla['name']}: {error}")
 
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
 
 
def mostrar_politicas(politicas):
 
    print("\n--- POLÍTICAS EN EL FORTI ---")
    #validamos si hay politicas
    if not politicas:
        print("[INFO] No hay políticas que mostrar.")
        return
    activas = 0
 
    for politica in politicas:
        if politica.get("status", "enable") == "enable":
            estado = "ACTIVO"
            activas += 1
        else:
            estado = "DESHABILITADO"
 
        # Encabezado: [ID] nombre -> acción / estado
        politica_id = politica.get("policyid", "?")
        nombre = politica.get("name") or "(sin nombre)"
        accion = politica.get("action", "?").upper()
        print(f"\n[{politica_id}] {nombre}  ->  {accion} / {estado}")
 
        # Detalle, usando unir_nombres para que se lea fácil
        print(f"  Interfaces: {unir_nombres(politica.get('srcintf'))} -> {unir_nombres(politica.get('dstintf'))}")
        print(f"  Origen:     {unir_nombres(politica.get('srcaddr'))}")
        print(f"  Destino:    {unir_nombres(politica.get('dstaddr'))}")
        print(f"  Servicios:  {unir_nombres(politica.get('service'))}")
 
        # El comentario solo se muestra si existe
        if politica.get("comments"):
            print(f"  Comentario: {politica['comments']}")
 
    # Resumen final
    total = len(politicas)
    print(f"\n[INFO] Políticas mostradas: {total} ({activas} activas, {total - activas} deshabilitadas)")
