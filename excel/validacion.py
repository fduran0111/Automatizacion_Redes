from openpyxl import load_workbook
from forti import forti_api
import ipaddress
import re
import logging
import zipfile
from openpyxl.utils.exceptions import InvalidFileException
from datetime import date, datetime
from reglas.servicios import cargar_catalogo
from config import CREAR_SERVICIOS
from reglas.seguridad import cargar_puerto_seguridad, evaluar, ips_para_zona

logger = logging.getLogger(__name__)

# direcciones que significan "cualquier IP"
DIRECCIONES_ANY = {"all", "0.0.0.0/0", "0.0.0.0"}
CELDA_CLIENTE = "B4"
FILA_TITULOS = 3
#palabra que tiene que aparecer en el titulo de cada columna
TITULOS = {"origen": "origen", "destino": "destino", "puertos": "puerto", "expiracion": "expira"}
OBLIGATORIAS = ("origen", "destino", "puertos")

class ErrorExcel(Exception):
    """El Excel no se puede abrir: no existe, no es .xlsx, esta afectado o sin permisos."""


def revisar_excel(ruta_excel):
    try:
        libro = load_workbook(ruta_excel, read_only=True)
    except FileNotFoundError:
        raise ErrorExcel(f"No se encontro el Excel '{ruta_excel}'") from None
    except IsADirectoryError:
        raise ErrorExcel(f"'{ruta_excel}' es una carpeta, no un Excel") from None
    except PermissionError:
        raise ErrorExcel(f"No hay permiso para leer '{ruta_excel}' o esta abierto en otro programa") from None
    except InvalidFileException:
        raise ErrorExcel(f"'{ruta_excel}' no es un Excel valido, tiene que ser .xlsx") from None
    except (zipfile.BadZipFile, KeyError):
        raise ErrorExcel(f"'{ruta_excel}' esta dañado, protegido con contraseña o no es un .xlsx real") from None

    try:
        buscar_columnas(libro.worksheets[0])
    finally:
        libro.close()


def buscar_columnas(hoja):
    """Busca en la fila de titulos en que columna esta cada dato: {"origen": 5, ...}"""
    columnas = {}
    for numero, celda in enumerate(hoja[FILA_TITULOS], start=1):
        titulo = str(celda.value or "").lower()
        for clave, palabra in TITULOS.items():
            if palabra in titulo:
                if clave in columnas:
                    raise ErrorExcel(f"Hay dos columnas con '{palabra}' en la fila {FILA_TITULOS}, dejar solo una")
                columnas[clave] = numero

    faltan = [clave for clave in OBLIGATORIAS if clave not in columnas]
    if faltan:
        raise ErrorExcel(f"No se encontro la columna de {', '.join(faltan)} en la fila {FILA_TITULOS} "
                         f"de la hoja '{hoja.title}'")
    return columnas
    
def celdas_vacias(valor):
    if valor is None:
        return True
    elif str(valor).strip() == "":
        return True
    return False

def validar_dominio(texto):
    #transformamos texto a minuscula
    texto = texto.lower()
    #quitamos el "*." y se trabaja el dominio sin el
    if texto.startswith("*."):
        texto = texto[2:]

    #validamos que se divida el dominio en 2 partes
    partes = texto.split(".")
    if len(partes) < 2:
        return False

    #validamos que cada parte solo letras, numeros o guion y si estan vacias
    for parte in partes:
        if parte == "":
            return False
        #se validan las letras independientes
        for letra in parte:
            if not (letra.isalnum() or letra == "-"):
                return False

    #la ultima (com, cl, net) solo letras: asi "10.1.1" no pasa como dominio
    return partes[-1].isalpha()

#pide al forti los objetos y grupos de direccion, una sola vez
def cargar_objetos():
    objetos = {}

    #objetos sueltos (ip, red, fqdn)
    for objeto in forti_api.obtener_objetos():
        objetos[objeto["name"].lower()] = objeto

    #grupos de objetos
    for grupo in forti_api.obtener_grupos_objetos():
        objetos[grupo["name"].lower()] = grupo

    return objetos

def leer_filas(ruta_excel):

    libro = load_workbook(ruta_excel, data_only=True)
    hoja = libro.worksheets[0]
    col = buscar_columnas(hoja)

    filas_con_datos = []
    for fila in range(FILA_TITULOS + 1, hoja.max_row + 1):
        origen = hoja.cell(fila, col["origen"]).value
        destino = hoja.cell(fila, col["destino"]).value
        puertos = hoja.cell(fila, col["puertos"]).value
        #la fecha es opcional: sin columna, la regla queda sin expiracion (always)
        fechas = hoja.cell(fila, col["expiracion"]).value if "expiracion" in col else None

        if celdas_vacias(origen) and celdas_vacias(destino) and celdas_vacias(puertos):
            continue
        filas_con_datos.append((fila, origen, destino, puertos, fechas))

    return filas_con_datos
# devuelve el cliente escrito en el Excel, o None si la celda está vacía
def leer_cliente(ruta_excel):
    libro = load_workbook(ruta_excel, data_only=True)
    hoja = libro.worksheets[0]
    valor = hoja[CELDA_CLIENTE].value
    if celdas_vacias(valor):
        return None
    return str(valor).strip()
    


# saca el texto de origen y destino de cada fila, sin validar ni ir al Forti
def ips_del_excel(ruta_excel):
    ips = []
    for fila, origen, destino, puerto, fechas in leer_filas(ruta_excel):
        for celda in (origen, destino):
            texto = str(celda or "").replace(",", " ").replace(";", " ")
            ips += texto.split()
    return ips


# arma las filas con IPs que no son del cliente, en el formato que usa generar_excel
def filas_ips_fuera(ruta_excel, fuera, vdom):
    solicitudes = []
    for fila, origen, destino, puertos, fechas in leer_filas(ruta_excel):
        errores = []

        for tipo, celda in (("Origen", origen), ("Destino", destino)):
            texto = str(celda or "").replace(",", " ").replace(";", " ")
            malas = []
            for ip in texto.split():
                if ip in fuera:
                    malas.append(ip)
            if malas:
                errores.append(f"{tipo}: IP no pertenece al cliente {vdom}: " + " ".join(malas))

        # solo se agregan las filas con problemas
        if errores:
            solicitudes.append({
                "fila_excel": fila,
                "estado": "REVISAR",
                "errores": errores,
                "advertencias": [],
            })
    return solicitudes


def leer_solicitudes(ruta_excel, filas_con_datos=None):

    if filas_con_datos is None:
        filas_con_datos = leer_filas(ruta_excel)

    # si el excel esta vacio se corta aqui sin procesar datos
    if not filas_con_datos:
        logger.warning("El Excel no tiene filas con datos")
        return []

    #cargamos los datos del forti
    catalogo = cargar_catalogo()
    puerto_seguridad = cargar_puerto_seguridad()
    objetos = cargar_objetos()

    solicitudes = []
    for fila,origen,destino,puertos, fechas in filas_con_datos:
        solicitud = validar_solicitud(fila, origen, destino, puertos, fechas, catalogo, puerto_seguridad,objetos)    #valida la fila
        solicitudes.append(solicitud)  #se guarda al final de la fila
    return solicitudes #devuelve la lista completa

def validar_direcciones(valor, tipo, objetos):

    # Validamos si la celda esta vacia y le enviamos mensaje de lo que falta
    if celdas_vacias(valor):
        return [], [f"{tipo}: falta la direccion de {tipo.lower()}"]

    original = str(valor).strip()
    texto = original.replace(",", " ").replace(";", " ")
    candidatos = texto.split()

    direcciones = [] #Candidatos que SI son ip, red, objeto y dominio
    sobrantes = [] #Candidatos que NO lo son
    ipv6 = [] #guarda ipsv6 para despues cortarlas
    sin_mascara = []
    broadcast = []
    direccion_0 = []
    i = 0
    while i < len(candidatos):
        candidato = candidatos[i]
        try:
            if str(candidato).startswith("0."):
                direccion_0.append(candidato)
            if "/" in candidato:
                direccion = ipaddress.ip_network(candidato, strict=False)
                if direccion.prefixlen == 32:
                    direccion = direccion.network_address
            else:
                direccion = ipaddress.ip_address(candidato)
 
                if direccion.version == 4 and str(direccion).endswith(".0"):
                    sin_mascara.append(candidato)
                if direccion.version == 4 and str(direccion).endswith(".255"):
                    broadcast.append(candidato)
            if direccion.version == 6:
                ipv6.append(candidato)
            else:
                direcciones.append(str(direccion))
            i += 1
            continue
        except ValueError:
            pass

        #probamos juntando con las siguientes palabras (de la mas larga a la mas corta, hasta 4)
        encontrado = False
        for largo in range(min(4, len(candidatos) - i), 0, -1):
            junto = " ".join(candidatos[i:i + largo]).lower()
            if junto in objetos:
                direcciones.append(objetos[junto]["name"])
                i += largo
                encontrado = True
                break
        if encontrado:
            continue

        if validar_dominio(candidato):
            direcciones.append(candidato.lower())
        else:
            sobrantes.append(candidato)
        i += 1

    # 5. Hay IPs, pero sobró texto
    errores = []
    if ipv6:
        errores.append(f"{tipo}: IPv6 no soportado, solicitar por otra vía: " + " ".join(ipv6))

    if sin_mascara:
        errores.append(f"{tipo}: IP .0 sin mascara de red indicar /xx: " + "".join(sin_mascara))

    if broadcast:
        errores.append(f"{tipo}: IP Broadcast: " + "".join(broadcast))
    if direccion_0:
        errores.append(f"{tipo}: IP empieza con 0. No permitida")
    #Si ninguna IP es valida (ni IPv4 ni IPv6)
    if not direcciones and not ipv6:
        return [], [f"{tipo}: no es una IP/red reconocida, revisar si es un objeto: {original}"]

    if sobrantes:
        errores.append(f"{tipo}: Objeto/s o grupo de objeto/s faltante: " + " ".join(sobrantes))

    return direcciones,errores

# True si alguna de las direcciones significa "cualquier IP"
def es_any(direcciones):
    for direccion in direcciones:
        if direccion.lower() in DIRECCIONES_ANY:
            return True
    return False

#caso borde: origen o destino abiertos a "cualquier IP" no se crean
def revisar_any(origenes, destinos):
    advertencias = []
    if es_any(origenes):
        advertencias.append("Origen: ANY (cualquier IP) escalar para aprobación")
    if es_any(destinos):
        advertencias.append("Destino: ANY (cualquier IP) escalar para aprobación")
    return advertencias

def validar_expiracion(valor):
    #celda vacia = la rgla no expira(always)
    if celdas_vacias(valor):
            return None, []

    if isinstance(valor, datetime):
            fecha = valor.date()
    # si no, es texto: se convierte con el formato DD/MM/AAAA
    else:
        try:
            fecha = datetime.strptime(str(valor).strip(), "%d/%m/%Y").date()
        except ValueError:
            return None, ["Expiración: formato inválido, usar DD/MM/AAAA"]
    # vale para los dos casos: no se aceptan fechas pasadas
    if fecha < date.today():
        return None, ["Expiración: la fecha ya pasó"]

    return fecha, []

def validar_solicitud(fila, origen, destino, puertos, fechas, catalogo, puerto_seguridad, objetos):

    origenes, errores_origen = validar_direcciones(origen, "Origen", objetos)
    destinos, errores_destino = validar_direcciones(destino, "Destino", objetos)
    #comprobar que origen y destino se han distinto
    errores_iguales =[]
    repetidas = set(origenes) & set(destinos)
    if repetidas:
        errores_iguales.append("Origen y destino iguales: " + ",".join(sorted(repetidas)))

    servicios, sin_servicio, errores_servicios = validar_servicios(puertos, catalogo)
    expiracion, errores_fecha = validar_expiracion(fechas)
   
    errores_seguridad, advertencias = evaluar(
        ips_para_zona(origenes, objetos), ips_para_zona(destinos, objetos),
        servicios, catalogo.datos, puerto_seguridad)
    advertencias = advertencias + revisar_any(origenes, destinos)
    errores = errores_origen + errores_destino + errores_servicios + errores_seguridad + errores_iguales + errores_fecha


    if errores:
        estado = "REVISAR"
    elif advertencias:
        estado = "WARNING"
    else:
        estado = "VALIDADA"

    return {
        "fila_excel": fila,
        "origenes": origenes,
        "destinos": destinos,
        "servicios": servicios,
        "expiracion": expiracion,
        "sin_servicio": sin_servicio,
        # servicios de esta fila que no existen y job_creacion creara en el Forti
        "servicios_nuevos": [catalogo.nuevos[n] for n in servicios if n in catalogo.nuevos],
        "estado": estado,
        "errores": errores,
        "advertencias": advertencias,
    }

def servicio_faltante(protocolo, inicio, fin, catalogo, servicios, sin_servicio, errores):
    """No hay servicio en el Forti para lo pedido: se propone crearlo, o se marca el error."""
    puertos = str(inicio) if inicio == fin else f"{inicio}-{fin}"
    pedido = f"{protocolo}/{puertos}" if protocolo else puertos

    # con protocolo se sabe que crear: TCP_5000 / TCP_5000_5080
    if CREAR_SERVICIOS and protocolo:
        nombre, error = catalogo.proponer(protocolo, inicio, fin)
        if error:
            errores.append(error)
        elif nombre not in servicios:
            servicios.append(nombre)
        return

    if pedido not in sin_servicio:
        sin_servicio.append(pedido)
    if CREAR_SERVICIOS:
        errores.append(f"Falta el servicio en el Forti para el puerto {pedido}. "
                       f"Para crearlo indicar el protocolo: tcp/{puertos} o udp/{puertos}")
    else:
        errores.append(f"Falta el servicio en el Forti para {pedido}")

def validar_servicios(valor, catalogo):

    # Validamos si la celda está vacía
    if celdas_vacias(valor):
        return [], [], ["Falta el puerto o servicio"]

    texto = str(valor).strip()
    servicios = []       # nombres de los servicios que existen en el Forti

    # Primero los nombres con espacios ("Web Access"), que el split() cortaría
    for nombre in sorted(catalogo.con_espacios, key=len, reverse=True):
        posicion = texto.upper().find(nombre.upper())    # -1 si no lo encuentra
        while posicion != -1:
            if nombre not in servicios:
                servicios.append(nombre)
            # se borra del texto para que el split() no lo vea
            texto = texto[:posicion] + " " + texto[posicion + len(nombre):]
            posicion = texto.upper().find(nombre.upper())  # ¿aparece otra vez?

    # "5000 - 5000" -> "5000-5000", y se ignora la palabra "rango"
    texto = re.sub(r"(\d+)\s*-\s*(\d+)", r"\1-\2", texto)
    texto = re.sub(r"\brango\b", " ", texto, flags=re.IGNORECASE)

    # Separar en elementos (espacios, saltos de línea, comas y punto y coma)
    texto = texto.replace(",", " ").replace(";", " ")
    elementos = texto.split()

    sin_servicio = []    # puertos sin servicio en el Forti
    errores = []

    # Revisar cada elemento: n° de puerto o nombre de servicio
    for elemento in elementos:

        # Separar número y protocolo si viene como "514/udp" o "udp/514"
        numero = elemento
        protocolo = None

        if "/" in elemento:
            partes = elemento.lower().split("/")
            if len(partes) == 2 and partes[0] in ("tcp", "udp"):
                protocolo, numero = partes          # "udp/514"
            elif len(partes) == 2 and partes[1] in ("tcp", "udp"):
                numero, protocolo = partes          # "514/udp"

        # Rango de puertos "tcp/8000-8080" (el protocolo es obligatorio)
        if "-" in numero:
            inicio, _, fin = numero.partition("-")
            if inicio.isdigit() and fin.isdigit():
                inicio, fin = int(inicio), int(fin)
                if not protocolo:
                    errores.append(f"Rango sin protocolo: {elemento}. Escribirlo como tcp/{inicio}-{fin} o udp/{inicio}-{fin}")
                    continue
                if inicio < 1 or fin > 65535 or inicio > fin:
                    errores.append(f"Rango de puertos inválido: {elemento}. Usar por ejemplo tcp/8000-8080")
                    continue
                if inicio == fin:
                    numero = str(inicio)        # rango de un solo puerto = ese puerto, sigue abajo
                else:
                    nombre, error = catalogo.por_rango(inicio, fin, protocolo)
                    if error:                          # ambiguo
                        errores.append(error)
                    elif nombre:                       # encontró el servicio
                        if nombre not in servicios:
                            servicios.append(nombre)
                    else:                              # no existe en el Forti
                        servicio_faltante(protocolo, inicio, fin, catalogo, servicios, sin_servicio, errores)
                    continue

        # Número de puerto (con o sin protocolo)
        if numero.isdigit():
            puerto = int(numero)

            if puerto < 1 or puerto > 65535:
                errores.append(f"Puerto fuera del rango 1-65535: {elemento}")
                continue

            # Preguntar al catálogo
            nombre, error = catalogo.por_puerto(puerto, protocolo)

            if error:                                  # ambiguo
                errores.append(error)
            elif nombre:                               # encontró el servicio
                if nombre not in servicios:
                    servicios.append(nombre)
            else:                                      # no existe en el Forti
                servicio_faltante(protocolo, puerto, puerto, catalogo, servicios, sin_servicio, errores)

            continue

        # Nombre de servicio (ej. "RDP"); por_nombre ignora mayúsculas
        nombre = catalogo.por_nombre(elemento)

        if nombre:
            if nombre not in servicios:
                servicios.append(nombre)
        else:
            errores.append(f"El servicio no existe en el Forti: {elemento}")

    # el mismo error puede salir dos veces (ej. "5000 5000"), se deja uno
    errores = list(dict.fromkeys(errores))
    return servicios, sin_servicio, errores


def registrar_resultados(solicitudes):

    validadas = 0
    con_warnings = 0
    por_revisar = 0

    # Detalle de cada fila (queda en el log, una línea por fila)
    for s in solicitudes:

        logger.info(
            f"Fila {s['fila_excel']} -> {s['estado']} | Origen: {s['origenes']} "
            f"| Destino: {s['destinos']} | Servicios: {s['servicios']}"
        )

        # errores y advertencias van al log, con la fila para saber de dónde vienen
        for error in s["errores"]:
            logger.warning(f"Fila {s['fila_excel']}: {error}")

        for advertencia in s["advertencias"]:
            logger.warning(f"Fila {s['fila_excel']}: {advertencia}")

        # Contadores
        if s["estado"] == "VALIDADA":
            validadas += 1
        elif s["estado"] == "WARNING":
            con_warnings += 1
        else:
            por_revisar += 1

    # Resumen final en una sola línea
    total = len(solicitudes)
    logger.info(
        f"Solicitudes: {total} | Validadas: {validadas} | Por revisar: {por_revisar} "
        f"| Con warnings (no se crean): {con_warnings}"
    )

    # Resumen de puertos que faltan en el Forti
    mostrar_servicios_faltantes(solicitudes)

def mostrar_servicios_faltantes(solicitudes):

    # Juntar las filas de cada puerto: {"1433": ["4", "5", ...], "587": ["9"]}
    faltantes = {}

    for aux in solicitudes:
        for pedido in aux["sin_servicio"]:
            if pedido not in faltantes:
                faltantes[pedido] = []
            faltantes[pedido].append(str(aux["fila_excel"]))

    # Si no falta ningún servicio, no se muestra nada
    if not faltantes:
        return

    for pedido in faltantes:
        filas = ", ".join(faltantes[pedido])
        logger.warning(f"Falta servicio en el Forti: puerto {pedido} -> filas {filas}")

def direcciones_unicas(solicitudes):
    direcciones = set()

    for aux in solicitudes:

        # Solo las validadas: no tiene sentido crear objetos para filas en REVISAR
        if aux["estado"] != "VALIDADA":
            continue

        direcciones.update(aux["origenes"])
        direcciones.update(aux["destinos"])

    return sorted(direcciones)

def servicios_nuevos_unicos(solicitudes):
    """Servicios que hay que crear en el Forti (solo de filas validadas), sin repetir."""
    nuevos = {}
    for aux in solicitudes:
        # igual que los objetos: las filas en REVISAR o ya permitidas (AVISO) no crean nada
        if aux["estado"] != "VALIDADA" and aux.get("accion") != "agregar_servicio":
            continue
        for servicio in aux.get("servicios_nuevos", []):
            nuevos[servicio["name"]] = servicio
    return list(nuevos.values())