<p align="center">
  <img src="assets/banner.png" alt="SAT Descarga Masiva" width="600">
</p>


# sat-descarga-masiva

[![Tests](https://github.com/soyisraelcastro/sat-dm/actions/workflows/tests.yml/badge.svg)](https://github.com/soyisraelcastro/sat-dm/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)

Cliente Python para el **Web Service oficial de Descarga Masiva de CFDIs del SAT** (México),
versión 1.5. Usa la e.firma (FIEL) para solicitar, verificar y descargar los XML o la
metadata de tus comprobantes emitidos y recibidos.

Incluye además:

- Descarga por el portal del SAT con CIEC o e.firma: CFDIs, Constancia de Situación Fiscal,
  Opinión 32-D, declaraciones y DIOT presentadas.
- Validación del estatus de un CFDI ante el SAT (Vigente, Cancelado, No Encontrado).
- Lectura de metadata y organización de XML (carpetas, renombrado, duplicados).
- Procesador de comprobantes (CFDI, nómina y pagos) a SQLite, con exportación a Excel y CSV.
- DIOT: prellenado desde los CFDIs y TXT de carga masiva.
- Calculadoras: ISR de salarios, SBC, carga patronal, aguinaldo, finiquito, liquidación y PTU.
- Listas negras del SAT (Art. 69 y 69-B): EFOS y EDOS con los listados públicos, descargados
  directo del SAT.
- Lectura de la Constancia de Situación Fiscal y de la Opinión de Cumplimiento 32-D en PDF.
- Generación de requerimientos de e.firma y de solicitudes de CSD.
- CLI `sat-dm` multi-empresa.

> **v3.0.0 (diciembre de 2026):** el repositorio quedó solo con la librería y su CLI. La
> app de escritorio y el servidor pasaron a un proyecto aparte. Ver
> [Novedades de la v3](#novedades-de-la-v3).

## Requisitos

- Python 3.10+
- E.firma vigente (`.cer` + `.key` + contraseña)

Todavía no está en PyPI. Se instala desde GitHub:

```bash
pip install "git+https://github.com/soyisraelcastro/sat-dm.git"
# o con uv
uv pip install "git+https://github.com/soyisraelcastro/sat-dm.git"
```

La descarga por portal usa Playwright (extra `ciec`):

```bash
pip install "sat-descarga-masiva[ciec] @ git+https://github.com/soyisraelcastro/sat-dm.git"
playwright install chromium
```

Para desarrollar:

```bash
git clone https://github.com/soyisraelcastro/sat-dm.git
cd sat-dm
pip install -e ".[dev]"
```

## La e.firma

```python
from sat_descarga import FIEL

fiel = FIEL("mi_fiel.cer", "mi_fiel.key", "mi_contraseña")
print(fiel.rfc, fiel.legal_name)
print(fiel.vigente, fiel.not_valid_after, fiel.numero_serie)
```

Todas las funciones que reciben `cer_path`, `key_path` y `password` cargan la e.firma por ti.

## Descargar CFDIs

```python
from datetime import date
from sat_descarga import descargar_cfdi

descargar_cfdi(
    cer_path="mi_fiel.cer",
    key_path="mi_fiel.key",
    password="mi_contraseña",
    fecha_inicio=date(2025, 1, 1),
    fecha_fin=date(2025, 12, 31),
    tipo_comprobante="E",              # "E" = emitidos | "R" = recibidos
    estado_comprobante="Vigente",      # "Vigente", "Cancelado" o "Todos"
    directorio_salida="./cfdi/",
)
```

### Retomar una solicitud interrumpida

El SAT puede tardar hasta 72 horas. Si el proceso se cortó durante la verificación:

```python
from sat_descarga import verificar_solicitud_existente

verificar_solicitud_existente(
    cer_path="mi_fiel.cer",
    key_path="mi_fiel.key",
    password="mi_contraseña",
    id_solicitud="el-request-id-anterior",
    directorio_salida="./cfdi/",
    poll=True,
)
```

### Descargar por UUID

```python
from sat_descarga.webservice.client import descargar_por_uuid

descargar_por_uuid(
    cer_path="mi_fiel.cer",
    key_path="mi_fiel.key",
    password="mi_contraseña",
    uuids=["UUID-1111-...", "UUID-2222-..."],
    directorio_salida="./cfdi/",
)
```

## Metadata (sin descargar XML)

La metadata es un resumen de tus CFDIs (UUID, RFC, monto, estatus) que el SAT procesa en
segundos o minutos.

| | Descarga CFDI | Descarga Metadata |
|---|---|---|
| Contenido | XML completos | CSV con resumen |
| Límite | 200,000 por solicitud | 1,000,000 por solicitud |
| Tiempo SAT | 24-72 horas | Segundos a minutos |

```python
from datetime import date
from sat_descarga.webservice.client import descargar_metadata

registros = descargar_metadata(
    cer_path="mi_fiel.cer",
    key_path="mi_fiel.key",
    password="mi_contraseña",
    fecha_inicio=date(2025, 1, 1),
    fecha_fin=date(2025, 12, 31),
    tipo_comprobante="R",
)
```

## Portal del SAT (CIEC o e.firma)

Para lo que el Web Service no cubre. Corre un navegador sin ventana; con CIEC aparece una
mini-ventana para teclear el captcha. Requiere el extra `ciec`.

```python
from datetime import date
from sat_descarga import (
    descargar_cfdi_ciec,
    descargar_constancia_fiel,
    descargar_opinion_fiel,
    descargar_declaraciones_fiel,
)

descargar_cfdi_ciec(
    rfc="AAA010101AAA",
    ciec="mi_contraseña_ciec",
    fecha_inicio=date(2026, 1, 1),
    fecha_fin=date(2026, 1, 31),
    tipo_comprobante="RE",            # "E", "R" o "RE"
    directorio_salida="./cfdi/",
)

descargar_constancia_fiel("mi_fiel.cer", "mi_fiel.key", "mi_contraseña", "./constancia/")
descargar_opinion_fiel("mi_fiel.cer", "mi_fiel.key", "mi_contraseña", "./opinion/")
descargar_declaraciones_fiel("mi_fiel.cer", "mi_fiel.key", "mi_contraseña", desde="2026-01")
```

## Validar el estatus de CFDIs

Consulta pública del SAT, no requiere e.firma.

```python
from sat_descarga.utils.validacion import validar_cfdi, validar_masivo

resultado = validar_cfdi(
    uuid="AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
    emisor_rfc="AAA010101AAA",
    receptor_rfc="BBB020202BBB",
    total=1160.00,
)
print(resultado.estado)  # "Vigente", "Cancelado" o "No Encontrado"

cfdis = [{"uuid": "...", "emisor_rfc": "...", "receptor_rfc": "...", "total": 1000.0}]
resultados = validar_masivo(cfdis, concurrency=10)
```

## Organizar XML

```python
from sat_descarga.utils.organizador import organizar, renombrar, eliminar_duplicados

organizar("./descargas/", "./organizado/", estructura="rfc_emisor/anio/mes", copiar=True)
renombrar("./organizado/", patron="emisor_fecha_total")
eliminar_duplicados("./organizado/", dry_run=True)
```

Estructuras: `rfc_emisor/anio/mes`, `rfc_emisor/anio`, `anio/mes/rfc_emisor`, `anio/mes`,
`anio/mes/dia`, `tipo/anio/mes`, `rfc_emisor/tipo/anio/mes`, `rfc_receptor/anio/mes`, `plano`.

## Procesador de comprobantes

Lee los XML (CFDI 3.3 y 4.0, nómina 1.2 y complemento de pagos 2.0), los guarda en SQLite
y exporta el reporte a Excel o CSV.

```python
from pathlib import Path
from sat_descarga.procesador import abrir_db, parse_cfdi
from sat_descarga.procesador.exportar import to_xlsx

db = abrir_db(Path("./procesador.db"))
cfdis = [parse_cfdi(p.read_bytes(), p.name) for p in Path("./cfdi/").rglob("*.xml")]
db.agregar(cfdis, mi_rfc="AAA010101AAA")

Path("reporte.xlsx").write_bytes(to_xlsx(db))
```

## DIOT

Prellena la DIOT del periodo con los CFDIs del procesador y genera el TXT de carga masiva.

```python
from sat_descarga import prellenar_diot, validar_filas_diot, exportar_diot_txt

diot = prellenar_diot(mi_rfc="AAA010101AAA", periodo="2026-01", db=db)
validar_filas_diot(diot["filas"])
Path("diot_2026-01.txt").write_bytes(exportar_diot_txt(diot["filas"]))
```

## Calculadoras

Cálculo puro, con las tablas y la UMA de cada año.

```python
from datetime import date
from sat_descarga import calcular_isr_periodo, calcular_aguinaldo, AguinaldoInput

calcular_isr_periodo(25_000, anio=2026, periodicidad="mensual")
calcular_aguinaldo(AguinaldoInput(salario=500, tipo_salario="diario",
                                  fecha_ingreso=date(2024, 3, 1)))
```

También: `calcular_sbc`, `calcular_carga_patronal`, `calcular_finiquito`,
`calcular_liquidacion` y `calcular_ptu`.

## Listas negras del SAT (69 y 69-B)

Baja los listados públicos del SAT (69-B completo; firmes, exigibles, no localizados,
cancelados y sentencias del Art. 69), los guarda en `~/.sat-descarga/listas` y cruza contra
ellos. La primera vez descarga unos 45 MB; después se renuevan cada 7 días.

```python
from sat_descarga import consultar_rfcs, detectar_edos

matches, meta = consultar_rfcs(["AAA010101AAA", "BBB020202BBB"])
for m in matches:
    print(m.rfc, m.risk_level, m.situacion_69b, m.supuestos_69)

# EDOS: CFDIs recibidos cuyo emisor está en 69-B como Presunto o Definitivo
edos, _ = detectar_edos([("uuid-1", "AAA010101AAA"), ("uuid-2", "BBB020202BBB")])
```

`risk_level` es `alto` (69-B Presunto o Definitivo, o cualquier supuesto del 69), `medio`
(69-B Desvirtuado o Sentencia Favorable) o `limpio`. Los RFC genéricos (`XAXX010101000`,
`XEXX010101000`) nunca se marcan.

## CLI

```bash
sat-dm empresas add --cer mi_fiel.cer --key mi_fiel.key --nombre "Mi empresa"
sat-dm descargar cfdi --rfc AAA010101AAA --desde 2026-01-01 --hasta 2026-01-31 --tipo A
sat-dm descargar opinion --metodo fiel --cer mi_fiel.cer --key mi_fiel.key
sat-dm validar --help
sat-dm listas-negras --archivo rfcs.txt -o resultado.csv
sat-dm diot generar --rfc AAA010101AAA --periodo 2026-01
```

Las contraseñas se guardan en el llavero del sistema (Keychain, Credential Manager o Secret
Service), nunca en texto plano.

## Constancia de Situación Fiscal y Opinión 32-D

```python
from sat_descarga import parsear_csf, parsear_opinion

csf = parsear_csf("constancia.pdf")
print(csf.rfc, csf.nombre)

opinion = parsear_opinion("opinion.pdf")
```

## Requerimientos de e.firma y CSD

Genera los mismos archivos que la app Certifica del SAT, en Python puro. Cada función
escribe la llave nueva (`.key`) y el requerimiento, y regresa sus rutas.

```python
from sat_descarga import (
    FIEL,
    generar_requerimiento_fiel,     # e.firma nueva: .key + .req
    generar_renovacion_fiel,        # renovación de persona física: .key + .ren
    generar_renovacion_fiel_moral,  # renovación de persona moral con su representante legal
    generar_solicitud_csd,          # Certificado de Sello Digital: .key + .sdg
)

fiel = FIEL("mi_fiel.cer", "mi_fiel.key", "mi_contraseña")

rutas = generar_renovacion_fiel(fiel, password="NuevaContraseña", salida_dir="./renovacion/")
csd = generar_solicitud_csd(fiel, sucursal="MATRIZ", password="ContraseñaDelSello", salida_dir="./csd/")
```

Los archivos se suben en el portal del SAT (renovación y CSD) o se llevan a la cita
(e.firma nueva).

## Flujo del Web Service

```
1. SolicitaDescarga  -> IdSolicitud
2. VerificaSolicitud -> IdsPaquetes   (polling hasta CodEstado = 3)
3. DescargaMasiva    -> ZIP con los XML
```

| CodEstado | Significado |
|---|---|
| 1 | En cola |
| 2 | Procesando |
| **3** | **Lista para descargar** |
| 4 | Error en el SAT |
| 5 | Rechazada |

| Parámetro | Valor | Descripción |
|---|---|---|
| `tipo_solicitud` | `"CFDI"` / `"Metadata"` | XML completos o solo metadatos |
| `tipo_comprobante` | `"E"` / `"R"` | Emitidos o recibidos |
| `estado_comprobante` | `"Vigente"` / `"Cancelado"` / `"Todos"` | Para recibidos con CFDI, el SAT solo acepta `"Vigente"` (error 301) |

## Problemas conocidos del SAT y cómo se resuelven

| Problema | Solución |
|---|---|
| SSL/TLS inestable | TLSv1.2 y reintentos con backoff |
| El token expira en ~5 min | Se renueva antes de descargar |
| ZIP grandes rompen el parser XML | `lxml` con `huge_tree=True` y parser seguro (sin XXE) |
| Procesamiento asíncrono | Polling con backoff exponencial |
| "Solicitudes agotadas de por vida" (5002) | El SAT limita por rango exacto de fechas; se varían los segundos y se reintenta |
| Recibidos requiere `RfcReceptor` | Se incluye automáticamente |

## Endpoints

| Servicio | URL |
|---|---|
| Autenticación | `https://cfdidescargamasivasolicitud.clouda.sat.gob.mx/Autenticacion/Autenticacion.svc` |
| SolicitaDescarga | `https://cfdidescargamasivasolicitud.clouda.sat.gob.mx/SolicitaDescargaService.svc` |
| VerificaSolicitud | `https://cfdidescargamasivasolicitud.clouda.sat.gob.mx/VerificaSolicitudDescargaService.svc` |
| DescargaMasiva | `https://cfdidescargamasiva.clouda.sat.gob.mx/DescargaMasivaService.svc` |

## Tests

```bash
pip install -e ".[dev]"
pytest -v
```

## Novedades de la v3

La v3.0.0 separa la librería del producto que se construyó encima de ella.

**Se queda:** el Web Service de Descarga Masiva, el portal (CIEC y e.firma), la e.firma, la
validación de estatus, la metadata, el organizador, el procesador, la DIOT, las
calculadoras, la lectura de CSF y Opinión 32-D, `certifica` y el CLI `sat-dm`.

**Cambia:** las listas negras ya no necesitan cuenta ni servidor. Se bajan directo del SAT
a un caché local (`consultar_rfcs` y `detectar_edos` conservan su firma).

**Sale del paquete:** el servidor FastAPI (`sat_descarga.api`), el modo de demostración y la
telemetría. Si tu código importaba `sat_descarga.api`, ese módulo ya no existe.

## Proyectos relacionados

- [leyes-mx](https://github.com/soyisraelcastro/leyes-mx): leyes fiscales y laborales de
  México en Markdown, un archivo por artículo, con servidor MCP para que los asistentes con
  IA las consulten en local.

## Créditos

La generación de requerimientos (`sat_descarga/certifica`) está portada de
[satcfdi](https://github.com/SAT-CFDI/python-satcfdi) (`satcfdi.certifica`, MIT).

## Notas

- Solo hay acceso a los últimos 5 ejercicios fiscales (versión 1.5 del servicio, desde mayo de 2025).
- Los RFC, nombres y certificados de los tests son ficticios.

## Licencia

[MIT](LICENSE)
