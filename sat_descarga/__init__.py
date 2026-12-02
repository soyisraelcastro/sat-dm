"""
sat_descarga — Cliente Python para el Web Service de Descarga Masiva de CFDIs del SAT (México).

Módulos:
- ``webservice/`` : Web Service oficial (e.firma/SOAP, asíncrono): autenticación,
                    solicitud, verificación y descarga de paquetes.
- ``core/``       : base compartida (configuración, e.firma, cliente HTTP, XML seguro).
- ``utils/``      : lectura de XML, metadata, organización de archivos, validación de
                    estatus y parsers de la Constancia de Situación Fiscal y la Opinión 32-D.
- ``certifica/``  : generación de requerimientos de e.firma y CSD.

API pública:
    from sat_descarga import descargar_cfdi, FIEL
    from sat_descarga import obtener_token, solicitar_descarga, verificar_solicitud
    from sat_descarga import descargar_paquete, descargar_todos
    from sat_descarga import parsear_csf, parsear_opinion
"""

from .webservice.client import descargar_cfdi, verificar_solicitud_existente
from .core.fiel import FIEL
from .webservice.auth import obtener_token
from .webservice.solicitud import solicitar_descarga
from .webservice.verificacion import verificar_solicitud
from .webservice.descarga import descargar_paquete, descargar_todos

from .utils.csf_parser import DatosCsf, parsear_csf
from .utils.opinion_parser import DatosOpinion, parsear_opinion

from .certifica import (
    generar_requerimiento_fiel,
    generar_renovacion_fiel,
    generar_renovacion_fiel_moral,
    generar_solicitud_csd,
)

__version__ = "3.0.0"

__all__ = [
    "descargar_cfdi",
    "verificar_solicitud_existente",
    "FIEL",
    "obtener_token",
    "solicitar_descarga",
    "verificar_solicitud",
    "descargar_paquete",
    "descargar_todos",
    "DatosCsf",
    "parsear_csf",
    "DatosOpinion",
    "parsear_opinion",
    "generar_requerimiento_fiel",
    "generar_renovacion_fiel",
    "generar_renovacion_fiel_moral",
    "generar_solicitud_csd",
]
