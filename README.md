# Automatización FortiGate

Herramienta en Python que lee solicitudes de permisos desde un Excel, las valida y crea en el FortiGate los objetos de dirección y las políticas de firewall correspondientes.

Antes de cualquier cambio en el FortiGate, el programa muestra lo que va a hacer y pide confirmación. Las políticas se crean **deshabilitadas**, para que se revisen antes de activarlas.

---

## Requisitos

- Python **3.12 o superior**
- Acceso a la API del FortiGate (solicitar las credenciales al responsable del equipo)
- Librerías:

```
pip install openpyxl requests urllib3 python-dotenv
```

---

## Estructura

```
automatizacion_forti/
├── menu.py                  # Punto de entrada: menú principal
├── entrada/
│   └── permisos.xlsx        # Excel con las solicitudes
├── salida/                  # Excel revisado generado por el programa
├── datos/
│   └── puerto.json          # Catálogo de servicios descargado del Forti
├── excel/
│   ├── validacion.py        # Lectura y validación del Excel
│   └── revision_excel.py    # Genera el Excel con correcciones
├── forti/
│   ├── forti_api.py         # Conexión con la API del FortiGate
│   └── reglas_forti.py      # Objetos, interfaces y políticas
└── reglas/
    ├── servicios.py         # Sincronización y búsqueda de servicios
    └── seguridad.py         # Evaluación de seguridad de cada solicitud
```

---

## Uso

Ejecutar **siempre desde la carpeta raíz del proyecto**:

```
py menu.py
```

### Opciones del menú

| Sección | Opción | Qué hace |
|---|---|---|
| Excel | 1. Sincronizar servicios | Descarga los servicios y grupos de servicios del Forti a `datos/puerto.json` |
| | 2. Leer y validar el Excel | Valida cada fila y muestra el detalle y un resumen |
| | 3. Generar Excel con correcciones | Crea una copia del Excel con estados, colores y comentarios |
| Forti, solo lectura | 4. Comparar direcciones | Indica qué direcciones ya tienen objeto en el Forti y cuáles faltan |
| | 5. Ver políticas | Lista las políticas del Forti, con filtro por nombre, ID, objeto, interfaz o servicio |
| Forti, cambios | 6. Crear objetos faltantes | Crea los objetos de dirección que faltan (pide confirmación) |
| | 7. Crear políticas | Crea las políticas de las filas validadas (pide confirmación) |

### Flujo recomendado

```
1 → 2 → 3 (corregir el Excel si hay filas en REVISAR) → 4 → 6 → 7 → 5
```

Si `puerto.json` no existe, las opciones que lo necesitan sincronizan los servicios automáticamente.

---

## Formato del Excel

- Hoja: **`CONFIGURADO`**
- Las solicitudes empiezan en la **fila 4**
- Las filas con origen, destino y puertos vacíos se ignoran

| Columna | Contenido |
|---|---|
| E | Origen |
| F | Destino |
| G | Puertos / servicios |

Se pueden poner varios valores en una celda, separados por espacio, coma, punto y coma o salto de línea.

### Direcciones aceptadas (columnas E y F)

| Tipo | Ejemplo |
|---|---|
| IP | `10.1.1.10` |
| Red | `192.168.10.0/24` |
| Objeto o grupo existente en el Forti | `SRV_WEB` |
| Dominio | `ejemplo.com` |
| Dominio comodín | `*.ejemplo.com` |

### Puertos y servicios aceptados (columna G)

| Formato | Ejemplo |
|---|---|
| Número de puerto | `443` |
| Puerto con protocolo | `514/udp` o `udp/514` |
| Nombre de servicio del Forti | `HTTPS`, `RDP`, `Web Access` |

Un puerto se traduce al servicio del Forti que abre **solo** ese puerto. Si hay más de un servicio posible, la fila queda en REVISAR y hay que escribir el nombre del servicio.

---

## Validación

Cada fila queda en uno de estos estados:

| Estado | Significado |
|---|---|
| **OK** (VALIDADA) | Todo correcto, se puede crear la política |
| **WARNING** | Válida, pero con una advertencia de seguridad que conviene revisar |
| **REVISAR** | Tiene errores; no se crean objetos ni políticas para esta fila |

Además de validar el formato, se evalúa la **seguridad** de cada solicitud según el sentido del tráfico (LAN, hacia Internet o desde Internet) y la categoría del servicio. Por ejemplo, RDP o bases de datos expuestos a Internet se bloquean, y SSH hacia Internet genera una advertencia.

### Excel revisado (opción 3)

Se genera en `salida/` con el nombre `<nombre>_revisado_DD_MM.xlsx`:

- **Columna N (ESTADOS):** OK (verde), WARNING (amarillo) o REVISAR (rojo)
- **Columna O (REVISION):** detalle de errores y advertencias
- Las celdas con problemas se pintan y llevan un comentario con el motivo

---

## Objetos y políticas creados

### Objetos de dirección

| Tipo | Nombre |
|---|---|
| Host | `HOST_10_1_1_10` |
| Red | `NET_192_168_10_0_24` |
| Dominio | `FQDN_ejemplo.com` |
| Dominio comodín | `FQDN_WILD_ejemplo.com` |

### Políticas

- Las filas con el **mismo destino y servicio** se agrupan en una sola política.
- Nombre: `FILA-<filas del Excel>`, por ejemplo `FILA-4-5-6`.
- Las interfaces de origen y destino se eligen por cada política durante la creación.
- Se crean con acción `accept`, NAT deshabilitado, horario `always` y **estado deshabilitado**.
- No se vuelven a crear políticas que ya existen, ya sea con el mismo nombre o con el mismo contenido (origen, destino y servicios).

---

## Limitaciones actuales

- IPv6 no está soportado.
- Los servicios que faltan en el Forti se informan, pero no se crean automáticamente.
- El nombre de las políticas tiene un máximo de 35 caracteres; si se agrupan muchas filas, el nombre se recorta.
