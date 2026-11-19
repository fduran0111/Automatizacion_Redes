from excel.validacion import (leer_cliente, CELDA_CLIENTE, ips_del_excel,filas_ips_fuera, leer_solicitudes, registrar_resultados, direcciones_unicas)
from forti.forti_api import (obtener_vdoms,ips_fuera_del_vdom,usar_vdom, obtener_objetos, obtener_grupos_objetos)
from forti.reglas_forti import (comparar_direcciones, crear_objetos_faltantes,
    obtener_nombres_politicas, quitar_filas_creadas, agrupar_solicitudes,
    mapear_objetos_por_ip, construir_reglas, crear_politicas)
from excel.revision_excel import (marcar_cliente, generar_excel)
import logging
from config import (RUTA_SERVICIOS)
from reglas.servicios import (sincronizar_servicios)
logger = logging.getLogger(__name__)
from registro import configurar_logs; from config import EXCEL
from datetime import date
from forti.forti_api import obtener_horarios, enviar_horario, ERRORES
from forti.reglas_forti import nombre_horario


# - Busqueda de las vdom por el nombre del cliente - 
def elegir_vdom(vdoms, cliente):
    for vdom in vdoms:
        if vdom.upper() == cliente.strip().upper():
            return vdom
    return None

def validar_cliente(excel):
    
    #al no tener el apartado cliente se agrega error al jsonl
    cliente = leer_cliente(excel)
    if not cliente:
        mensaje = "Falta el cliente"
        salida = marcar_cliente(excel, CELDA_CLIENTE,mensaje)
        logger.error(f"{mensaje}. Excel: {salida}")
        return None
    
    #al no encontrar el vdom por nombre se agrega error al jsonl
    vdom = elegir_vdom(obtener_vdoms(), cliente)
    if not vdom:
        mensaje = f"El cliente {cliente} NO EXISTE en el forti"    
        salida = marcar_cliente(excel, CELDA_CLIENTE, mensaje)
        logger.error(f"{mensaje}. Excel: {salida}")
        return None
    #al no ser una ip del cliente se envia un error al json
    ips_ajenas, total_revisadas= ips_fuera_del_vdom(ips_del_excel(excel), vdom)
    if total_revisadas== 0:
        mensaje = f"El Excel no trae IPs privadas para confirmar que el cliente sea {vdom}"
        salida = marcar_cliente(excel, CELDA_CLIENTE,mensaje)
        logger.error(f"{mensaje}. Excel: {salida}")
        return None
    
    if ips_ajenas:
        mensaje = f"IPs que no pertenecen al cliente {vdom}: {', '.join(ips_ajenas)}"
        salida =  generar_excel(excel, filas_ips_fuera(excel,ips_ajenas,vdom))
        logger.error(f"{mensaje}. Excel: {salida}")
        return None
    #si todo esta correcto se envia el vdom correspondiente
    usar_vdom(vdom)
    logger.info(f"Todas las IPs privadas pertenecen a {vdom}")
    return vdom


def validar_filas(excel):
    #validamos si existe el puerto.json para sincronizarlo 
    if not RUTA_SERVICIOS.exists() or RUTA_SERVICIOS.stat().st_size == 0:
        logger.info("No existe puertos.json, se iniciara proceso de sincronizacion automatica")
        sincronizar_servicios()

    solicitudes = leer_solicitudes(excel)
    registrar_resultados(solicitudes)
    salida = generar_excel(excel, solicitudes)
    logger.info(f"El Excel fue revisado: {salida}")
    problemas = 0 
    for solicitud in solicitudes:
        if solicitud["estado"] != "VALIDADA":
            problemas += 1

    if problemas > 0:
        logger.warning(f"{problemas} filas con REVISAR o WARNING, NO se creara nada")
        return None
    return solicitudes

def revision_objetos(unicas):
    objetos = obtener_objetos() + obtener_grupos_objetos()
    faltantes = comparar_direcciones(unicas, objetos)
    return objetos, faltantes

def crear_objetos(solicitudes):
    unicas = direcciones_unicas(solicitudes)

    objetos, faltantes = revision_objetos(unicas)

    if not faltantes:
        logger.info(f"Todos los objetos solicitados existen en el forti")
        return objetos

    crear_objetos_faltantes(faltantes)

    #volvemos a preguntar al forti por los objetos asi verificamos si se crearon
    objetos, faltantes = revision_objetos(unicas)
    if faltantes:
        logger.error(f"No se pudieron crear: {', '.join(faltantes)}")
        return None

    logger.info("Objetos creados correctamente")
    return objetos

def crear_horarios(solicitudes):
    #fechas de expiracion distintas (las vacias usan always y no necesitan horario)
    fechas = set()
    for solicitud in solicitudes:
        if solicitud["expiracion"] is not None:
            fechas.add(solicitud["expiracion"])

    if not fechas:
        logger.info("Ninguna fila tiene expiración, se usa always")
        return True

    #nombres de los horarios que ya existen en el forti
    existentes = set()
    for horario in obtener_horarios():
        existentes.add(horario["name"])

    for fecha in sorted(fechas):
        nombre = nombre_horario(fecha)
        if nombre in existentes:
            logger.info(f"El horario {nombre} ya existe")
            continue

        horario = {
            "name": nombre,
            "start": date.today().strftime("00:00 %Y/%m/%d"),   #desde hoy
            "end": fecha.strftime("23:59 %Y/%m/%d"),            #hasta el ultimo minuto del dia
        }
        try:
            enviar_horario(horario)
        except ERRORES as error:
            logger.error(f"No se pudo crear el horario {nombre}: {error}")
            return False

    return True


def crear_politicas_ciclo(solicitudes, objetos):
    #politicas que ya existen en el forti (por nombre y por contenido)
    existentes = obtener_nombres_politicas()
    if existentes is None:
        logger.error("No se pudieron leer las políticas del Forti")
        return

    #se sacan las filas que ya tienen politica y se agrupan las nuevas
    pendientes = quitar_filas_creadas(solicitudes, existentes)
    grupos = agrupar_solicitudes(pendientes)
    if not grupos:
        logger.info("No hay políticas nuevas para crear")
        return

    #tabla ip -> nombre de objeto, para usar los nombres en la politica
    mapa = mapear_objetos_por_ip(objetos)

    #arma cada politica (calcula interfaces y omite las que no puede armar)
    reglas = construir_reglas(grupos, mapa, existentes)
    if len(reglas) < len(grupos):
        logger.warning(f"Se omitieron {len(grupos) - len(reglas)} políticas, revisar el log")

    crear_politicas(reglas)


     
if __name__ == "__main__":
    configurar_logs()

    # paso 1: cliente
    vdom = validar_cliente(EXCEL)
    if vdom:
        # paso 2: filas
        solicitudes = validar_filas(EXCEL)
        if solicitudes:
            # paso 3: objetos
            objetos = crear_objetos(solicitudes)
            if objetos:
                # paso 4: horarios de expiración
                if crear_horarios(solicitudes):
                    # paso 5: políticas
                    crear_politicas_ciclo(solicitudes, objetos)

        else:
            print("Hay filas para corregir")
