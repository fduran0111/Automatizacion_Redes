from excel.validacion import cargar_objetos

try:
    grupos = cargar_objetos()

except ValueError as error:
    print(f"{error}")

for g in grupos:
    print(g)