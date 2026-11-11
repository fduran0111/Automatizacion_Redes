from config import EXCEL, RUTA_SERVICIOS
from excel.revision_excel import generar_excel
from excel.validacion import direcciones_unicas, leer_filas, leer_solicitudes, mostrar_resultados
from forti import forti_api
from forti.reglas_forti import (
    ERRORES_API,
    obtener_lista_interfaces,
    obtener_nombres_politicas,
    quitar_filas_creadas,
    agrupar_solicitudes,
    comparar_direcciones,
    construir_reglas,
    crear_politicas,
    mapear_objetos_por_ip,
    mostrar_advertencias,
)
from reglas.servicios import sincronizar_servicios
import argparse
import sys

# Datos compartidos entre las opciones del menú
estado = {
    "solicitudes": None,
    "objetos": None,
    "faltantes": None,  # direcciones sin objeto en el Forti
    "reglas": None,
}
#esta funcion borra lo que se calculo desde el excel anterior, para que no se use por error
def borrar_resultados_viejos():
    estado["faltantes"] = None
    estado["reglas"] = None


# --------------------------------------------------
# Pasos
# --------------------------------------------------

#descarga los servicios que vienen desde el forti a puerto.json
def paso_sincronizar():

    # se conecta al forti y guarda los servicios
    try:
        sincronizar_servicios()
    except ERRORES_API as error:
        #sin conexcion, token malo, etc...
        print(f"[ERROR] {error}")
        return False

    # Con otro catálogo, la validación anterior ya no sirve
    estado["solicitudes"] = None
    borrar_resultados_viejos()
    return True

# se lee el excel y valida cada fila(ips, servicios y seguridad)
def paso_validar():
    #sin puerto.json no se pueden traducir los puertos
    if not RUTA_SERVICIOS.exists() or RUTA_SERVICIOS.stat().st_size == 0:
        #avisa que se tiene que sincronizar primero
        print("[INFO] No existe puerto.json, se sincroniza primero.")
        if not paso_sincronizar():
            return
    # se lee y valida el excel, y se guarda para las demas opciones
    estado["solicitudes"] = leer_solicitudes(EXCEL)
    if not estado["solicitudes"]:
        print("[Error]: El Excel no tiene no tiene informacion, no tiene nada que validar...")
        return
    #muestra el detalle de cada fila y el resumen
    mostrar_resultados(estado["solicitudes"])
    borrar_resultados_viejos()


def paso_comparar():
    # si todavia no se leyo el excel, se lee sin imprimir todos los detalles
    if estado["solicitudes"] is None:

        # validamos que el puerto.json exista y que no pese 0 bytes
        if not RUTA_SERVICIOS.exists() or RUTA_SERVICIOS.stat().st_size == 0:
            if not paso_sincronizar():
                return
        print("[INFO] Leyendo el Excel...")
        estado["solicitudes"] = leer_solicitudes(EXCEL)
    if not estado["solicitudes"]:
        print("[INFO] El Excel no tiene información, no hay nada que comparar.")
        return
    #ips de las filas validadas sin repetir
    unicas = direcciones_unicas(estado["solicitudes"])
    print("\nDirecciones únicas:", len(unicas))

    #le pedimos al forti todos sus objetos de direccion
    try:
        #objetos sueltos + grupos, para reconocer tambien los nombres de grupo
        estado["objetos"] = forti_api.obtener_objetos() + forti_api.obtener_grupos_objetos()
        
    except ERRORES_API as error:
        print(f"[ERROR] {error}")
        estado["faltantes"] = None
        return

    #compraramos cuales ips ya tienen objetos y cuales faltan
    estado["faltantes"] = comparar_direcciones(unicas, estado["objetos"])

#crear las politicas del forti y pide confirmacion
def paso_crear_politicas():
    # si todavia no se comparo con el forti se compara primero
    if estado["faltantes"] is None:
        paso_comparar()

    #si falla la comparacion, no deja seguir
    if estado["faltantes"] is None:
        return

    # Una regla no puede usar un objeto que no existe: hay que crearlos a mano en el Forti
    if estado["faltantes"]:
        print(f"\n[ERROR] Faltan {len(estado['faltantes'])} objetos en el Forti. Créalos manualmente y vuelve a comparar.")
        return

    #nombres y contenido de las politicas que ya estan en el forti
    existentes = obtener_nombres_politicas()
    if existentes is None:
        return

    #se sacan las filas ya creadas, y se agrupan solo las nuevas
    pendientes = quitar_filas_creadas(estado["solicitudes"], existentes)
    grupos = agrupar_solicitudes(pendientes)
    print("\nReglas después de agrupar:", len(grupos))

    #warnings antes de elegir interfaces, por si cambian la decision
    mostrar_advertencias(grupos)

    # sirve para que cada regla use el nombre del objeto en vez de la IP
    mapa = mapear_objetos_por_ip(estado["objetos"])

    lista_interf = obtener_lista_interfaces()
    if not lista_interf :
        print("[INFO] No hay interfaces disponibles, se cancela la creación de reglas")
        return

    #arma las reglas en el formato de la api (pide interfaces por cada regla nueva)
    estado["reglas"] = construir_reglas(grupos, mapa, lista_interf, existentes)

    #muestra las reglas, pide confirmacion y las envia al forti
    crear_politicas(estado["reglas"])


# genera una copia del excel con lo que hay que corregir
def paso_excel_revision():

    #validamos si existe el puerto json y se sincroniza primero
    if not RUTA_SERVICIOS.exists() or RUTA_SERVICIOS.stat().st_size == 0:
        print("[INFO] No existe puerto.json, se sincroniza primero.")
        if not paso_sincronizar():
            return

    # Se relee el Excel por si el usuario lo corrigió desde la última validación
    estado["solicitudes"] = leer_solicitudes(EXCEL)
    borrar_resultados_viejos()

    #genera la copia del excel con las correciones correspondientes
    salida = generar_excel(EXCEL, estado["solicitudes"])
    if not estado["solicitudes"]:
        print(f"\n[INFO] El Excel no tiene información. Se generó: {salida}")
        return


    # Contar cuántas filas quedaron en REVISAR
    revisar = 0
    for solicitud in estado["solicitudes"]:
        if solicitud["estado"] != "VALIDADA":
            revisar += 1

    print(f"\n[OK] Excel generado: {salida}")
    print(f"[INFO] Filas por revisar: {revisar} de {len(estado['solicitudes'])}")


# --------------------------------------------------
# Menú
# --------------------------------------------------

# número de opción: (texto que se muestra, función que se ejecuta)
OPCIONES = {
    "1": ("Sincronizar servicios del Forti -> puerto.json", paso_sincronizar),
    "2": ("Leer y validar el Excel", paso_validar),
    "3": ("Generar Excel con las correcciones", paso_excel_revision),
    "4": ("Comparar direcciones con el Forti", paso_comparar),
    "5": ("Crear políticas", paso_crear_politicas),
}

# Cómo se agrupan en pantalla: (título de la sección, opciones que incluye)
SECCIONES = [
    ("EXCEL", ["1", "2", "3"]),
    ("FORTI - SOLO LECTURA", ["4"]),
    ("FORTI - CAMBIOS (piden confirmación)", ["5"]),
]

def elegir_vdom(vdoms, vdom_argum=None):
    
    if vdom_argum is None:
        vdom_elegir = input("ingrese el vdom del cliente: ").strip().upper()
    else:
        vdom_elegir = vdom_argum.strip().upper()
    elegido = None
    for v in vdoms:
        if v.upper() == vdom_elegir:
            elegido = v
            
                
    if elegido:
        print(f"su vdom es: {elegido}")
        return elegido
    print("El vdom ingresado es INCORRECTO")
    raise ValueError(f"El VDOM {vdom_argum} no existe. Opciones: {', '.join(vdoms)}")

def mostrar_menu():

    print("\n" + "=" * 50)
    print(f"  AUTOMATIZACIÓN FORTIGATE  |  VDOM: {forti_api.vdom_actual()}")
    print("=" * 50)

    # Cada sección con su título y sus opciones debajo
    for titulo, claves in SECCIONES:
        print(f" {titulo}")
        for clave in claves:
            texto, funcion = OPCIONES[clave]
            print(f"  {clave}. {texto}")
        print()

    print("-" * 50)
    print("  0. Salir")
    print("=" * 50)


def menu():

    while True:

        mostrar_menu()
        eleccion = input("Elige una opción: ").strip()

        # 0 = salir del menú
        if eleccion == "0":
            print("Hasta luego.")
            break

        # Opción que no existe: se avisa y se vuelve a mostrar el menú
        if eleccion not in OPCIONES:
            print("[ERROR] Opción no válida.")
            continue

        # Se busca la función de la opción elegida y se ejecuta.
        # Si falla, se muestra el error y el programa sigue funcionando
        try:
            texto, funcion = OPCIONES[eleccion]
            funcion()
        except (OSError, ValueError, KeyError, forti_api.FortiError) as error:
            print(f"[ERROR] {error}")

        input("\nPresiona Enter para volver al menú...")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--vdom", help="VDOM del cliente (si no se indica, se detecta por las IPs)")
    args = parser.parse_args()
    if not leer_filas(EXCEL):
        salida = generar_excel(EXCEL, [])
        print(f"[INFO] El Excel no tiene información. Se generó: {salida}")
        sys.exit()
    # si el Forti no responde o el token es malo, se avisa y se cierra sin traceback
    try:
        vdoms = forti_api.obtener_vdoms()
    except forti_api.ERRORES as error:
        print(f"[ERROR] No se pudo conectar al Forti: {error}")
        sys.exit()
    vdom_elegido = None

    if args.vdom:
        vdom_elegido = elegir_vdom(vdoms, args.vdom)
    else:
        print("[INFO] Detectando el VDOM por las IPs del Excel...")
        estado["solicitudes"] = leer_solicitudes(EXCEL)
        ips = direcciones_unicas(estado["solicitudes"])
        vdom_elegido = forti_api.detectar_vdom(ips, vdoms)
        if vdom_elegido:
            print(f"[OK] VDOM detectado: {vdom_elegido}")
        else:
            vdom_elegido = elegir_vdom(vdoms)

    forti_api.usar_vdom(vdom_elegido)
    menu()
