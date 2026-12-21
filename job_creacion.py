import argparse
import json
import logging
import sys
import re
from datetime import date

from config import CARPETA_VALIDACION
from logs.registro import configurar_logs
from excel.validacion import direcciones_unicas, servicios_nuevos_unicos, ErrorExcel
from forti.forti_api import obtener_horarios, enviar_horario, ERRORES, obtener_servicios, enviar_servicio,configurar_forti
from forti.reglas_forti import (revision_objetos, crear_objetos_faltantes,
    obtener_nombres_politicas, quitar_filas_creadas, agrupar_solicitudes,
    mapear_objetos_por_ip, construir_reglas, crear_politicas, nombre_horario, agregar_servicios)
from reglas.servicios import sincronizar_servicios
from forti.ubicacion import ErrorInventario
logger = logging.getLogger(__name__)


def crear_objetos(solicitudes):
    unicas = direcciones_unicas(solicitudes)

    objetos, faltantes = revision_objetos(unicas)

    if not faltantes:
        logger.info("Todos los objetos solicitados existen en el forti")
        return objetos

    crear_objetos_faltantes(faltantes)

    #volvemos a preguntar al forti por los objetos asi verificamos si se crearon
    objetos, faltantes = revision_objetos(unicas)
    if faltantes:
        logger.error(f"No se pudieron crear: {', '.join(faltantes)}")
        return None

    logger.info("Objetos creados correctamente")
    return objetos

def crear_servicios(solicitudes):
    """Crea los servicios custom que pidio el Excel y no existian (TCP_5000, TCP_5000_5080...)."""
    nuevos = servicios_nuevos_unicos(solicitudes)
    if not nuevos:
        logger.info("No hay servicios nuevos para crear")
        return True

    #si se vuelve a correr, los que ya se crearon se saltan
    existentes = set()
    for servicio in obtener_servicios():
        existentes.add(servicio["name"])

    for servicio in nuevos:
        if servicio["name"] in existentes:
            logger.info(f"El servicio {servicio['name']} ya existe")
            continue
        try:
            enviar_servicio(servicio)
        except ERRORES as error:
            logger.error(f"No se pudo crear el servicio {servicio['name']}: {error}")
            return False

    #se actualiza puerto.json para que las politicas encuentren los servicios recien creados
    sincronizar_servicios()
    return True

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
    """Devuelve True si todo salio bien, False si algo fallo o se omitio."""
    #politicas que ya existen en el forti (por nombre y por contenido)
    existentes = obtener_nombres_politicas()
    if existentes is None:
        logger.error("No se pudieron leer las políticas del Forti")
        return False

    #se sacan las filas que ya tienen politica y se agrupan las nuevas
    pendientes = quitar_filas_creadas(solicitudes, existentes)
    grupos = agrupar_solicitudes(pendientes)
    if not grupos:
        logger.info("No hay políticas nuevas para crear")
        return True

    #tabla ip -> nombre de objeto, para usar los nombres en la politica
    mapa = mapear_objetos_por_ip(objetos)

    #arma cada politica (calcula interfaces y omite las que no puede armar)
    reglas = construir_reglas(grupos, mapa, existentes)
    omitidas = len(grupos) - len(reglas)
    fallidas = crear_politicas(reglas)
    if fallidas or omitidas:
        logger.error(f"Políticas con problema: {fallidas} fallaron, {omitidas} omitidas")
        return False
    return True

def leer_resultado(ticket):
    ruta = CARPETA_VALIDACION / f"validacion_{ticket}.json"
    if not ruta.exists():
        logger.error(f"No existe {ruta}, primero hay que correr job_validacion")
        return None

    #si el json esta vacio, mal escrito o no es texto se avisa claro
    try:
        with open(ruta, encoding="utf-8") as archivo:
            resultado = json.load(archivo)
    except (json.JSONDecodeError, UnicodeDecodeError):
        logger.error(f"{ruta.name} esta vacio o dañado, hay que volver a correr job_validacion")
        return None

    #tiene que tener la forma que deja job_validacion
    if not isinstance(resultado, dict) or not isinstance(resultado.get("solicitudes"), list):
        logger.error(f"{ruta.name} no trae la lista de solicitudes, hay que volver a correr job_validacion")
        return None

    problemas = []
    for numero, solicitud in enumerate(resultado["solicitudes"], start=1):
        #cada fila tiene que decir en que forti y vdom se crea
        if not isinstance(solicitud, dict):
            problemas.append(f"la solicitud {numero} esta mal escrita")
            continue
        #se usa la fila del excel para que el mensaje se pueda buscar ahi
        fila = solicitud.get("fila_excel", f"#{numero}")
        faltan = [campo for campo in ("fortinet", "host", "vdom") if not solicitud.get(campo)]
        faltan += [campo for campo in ("origenes", "destinos", "servicios") if campo not in solicitud]
        if faltan:
            problemas.append(f"a la fila {fila} le falta {', '.join(faltan)}")

        #la expiracion se guardo como texto ("2026-12-31"), se vuelve a fecha
        if solicitud.get("expiracion"):
            try:
                solicitud["expiracion"] = date.fromisoformat(str(solicitud["expiracion"])[:10])
            except ValueError:
                problemas.append(f"la fila {fila} tiene expiracion invalida ({solicitud['expiracion']})")

    #se muestran todos los problemas juntos para arreglarlos de una vez
    if problemas:
        for problema in problemas:
            logger.error(f"{ruta.name}: {problema}")
        return None
    return resultado

def agrupar_por_vdom(solicitudes):
    """(fortinet, host, vdom) -> filas que van a ese VDOM."""
    grupos = {}
    for solicitud in solicitudes:
        ubicacion = (solicitud["fortinet"], solicitud["host"], solicitud["vdom"])
        if ubicacion not in grupos:
            grupos[ubicacion] = []
        grupos[ubicacion].append(solicitud)
    return grupos


def crear_en_vdom(ubicacion, solicitudes):
    """Crea todo lo de UN VDOM. Devuelve True si salio bien."""
    fw, host, vdom = ubicacion
    configurar_forti(fw, host, vdom)
    sincronizar_servicios()     # puerto.json de ESTE VDOM, lo usan las politicas

    objetos = crear_objetos(solicitudes)
    if not objetos:
        return False
    if not crear_servicios(solicitudes):
        return False
    if not crear_horarios(solicitudes):
        return False
    if not crear_politicas_ciclo(solicitudes, objetos):
        return False
    if agregar_servicios(solicitudes) > 0:
        return False
    return True



def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ticket", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.ticket):
        logger.error(f"Ticket '{args.ticket}' no valido: solo letras, numeros, - y _")
        sys.exit(1)    
    resultado = leer_resultado(args.ticket)
    if not resultado:
        sys.exit(1)

    grupos = agrupar_por_vdom(resultado["solicitudes"])
    vdoms_con_error = []
    for ubicacion, solicitudes in grupos.items():
        if not crear_en_vdom(ubicacion, solicitudes):
            logger.error(f"Creacion con errores en el VDOM {ubicacion[2]}, se sigue con los demas")
            vdoms_con_error.append(ubicacion[2])

    if vdoms_con_error:
        logger.error(f"Ticket {args.ticket} con errores en: {', '.join(vdoms_con_error)}")
        sys.exit(2)

    ruta_json = CARPETA_VALIDACION / f"validacion_{args.ticket}.json"
    if ruta_json.exists():
        ruta_json.unlink()
        logger.info(f"JSON de validacion eliminado: {ruta_json}")
    logger.info(f"Creacion terminada para el ticket {args.ticket}")

    sys.exit(0)
    
if __name__ == "__main__":
    try:    
        configurar_logs()
        main()
    except ErrorExcel as error:
        logger.error(error)
        sys.exit(1)
    except ErrorInventario as error:
        logger.error(error)
        sys.exit(1)
    except ERRORES as error:
        logger.error(f"El Forti no respondio o devolvio error, se detuvo la validacion: {error}")
        sys.exit(2)
    except KeyboardInterrupt:
        logger.error("Validacion interrumpida")
        sys.exit(3)
    except (KeyError, json.JSONDecodeError) as error:
        logger.error(f"El JSON de validacion esta incompleto o es de una version antigua ({error}), vuelve a correr la validacion del ticket")
        sys.exit(1)
    except Exception as error:
        logger.error(f"Error inesperado ({type(error).__name__}): {error}")
        logger.debug("Detalle del error", exc_info=True)
        sys.exit(4)
