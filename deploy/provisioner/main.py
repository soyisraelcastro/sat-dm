"""
Provisioner de la versión online (agente.todoconta.com/provision/*).

Resuelve el "primer login" de la web: el navegador todavía no conoce su agente,
así que este servicio (a) autentica las credenciales contra Supabase (GoTrue),
(b) valida que la cuenta tenga plan vigente contra todoconta-apps, (c) crea o
arranca el contenedor personal del usuario (docker SDK) y (d) devuelve
`{base_url, token, session}` para que la UI conecte y le entregue la sesión al
agente vía POST /auth/adopt-session.

También registra cuentas nuevas desde la web (por código o con contraseña): la
prueba de 15 días la arranca sola `/api/desktop/license` en la primera
validación, igual que en la desktop. Sin plan (prueba terminada) responde 403
con `motivo: "sin_plan"` y la sesión del usuario para que el login de la web
cobre directo contra todoconta-apps: el checkout de /suscripcion vive detrás
del agente, que no se enciende sin plan. Antiabuso: límite por IP y por correo,
dominios de correo desechables bloqueados y un freno para espacios NUEVOS: la
memoria disponible del host (`MIN_MEMORIA_LIBRE_MB`) y un techo de contenedores
(`MAX_AGENTES`). Quien ya tiene su espacio siempre entra, y quien ya paga
(premium o fundador) también aunque el host esté lleno.

Acceso a la web: manda `capacidades.web` de la licencia (planes v3), que ya trae
las excepciones por cuenta (`plan_overrides`, se editan desde el CRM). Así un
fundador sin plan pagado usa solo la app de escritorio. Una licencia sin
`capacidades` (backend viejo) usa la regla de antes por `plan`.

Limpieza: cada `REVISAR_AGENTES_CADA_MIN` se detienen los espacios de cuentas que
ya no tienen plan (prueba vencida o sesión cerrada) para que no ocupen lugar en
el tope. Se detienen, no se borran: si la cuenta vuelve con plan, su espacio
arranca igual que antes, con sus datos.

Acceso con Google en la web (PKCE): `/provision/oauth/start` arma la URL de
`/authorize` de GoTrue con un redirect FIJO por env (`OAUTH_REDIRECT_WEB`,
nunca el que mande el cliente) y devuelve el `code_verifier`, que el navegador
guarda en sessionStorage; `/provision/oauth/callback` canjea el `auth_code` y
sigue el mismo camino que un login (licencia + contenedor). El navegador no
puede hablar con Supabase directo (CSP), por eso el canje vive aquí.

Derivación determinista (sin base de datos): slug, token del agente y clave de
secretos salen de HMAC(SAT_DM_MASTER_KEY, user_id) — un login desde otro
navegador recupera exactamente el mismo contenedor, y recrearlo (upgrade de
imagen) conserva el acceso a `secretos.enc`. `registry.json` es solo
bookkeeping (email, fechas), no estado crítico.

⚠️ Rotar SAT_DM_MASTER_KEY invalida los secretos de TODOS los usuarios
(recapturarían contraseñas FIEL/CIEC). Ver deploy/vps/README.md.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("provisioner")

# ---------------------------------------------------------------------------
# Config (env)
# ---------------------------------------------------------------------------

SUPABASE_URL = os.environ.get(
    "TODOCONTA_SUPABASE_URL", "https://pyyyzvicjpffohwjsmzi.supabase.co"
).rstrip("/")
# La anon key es pública (la misma que trae el agente desktop).
SUPABASE_ANON_KEY = os.environ.get(
    "TODOCONTA_SUPABASE_ANON_KEY",
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InB5eXl6dmljanBmZm9od2pzbXppIiwicm9sZSI6"
    "ImFub24iLCJpYXQiOjE3NjgxNjAyNjIsImV4cCI6MjA4MzczNjI2Mn0."
    "kkOVRZu-u1Iyn6jOqoA7ti5crKJFqgCulsGtOodrLQQ",
)

# Directo al dominio de servicios (api.todoconta.com), sin pasar por el proxy
# del espejo — app.todoconta.com solo debe importar como origen CORS.
LICENCIA_URL = os.environ.get(
    "LICENCIA_URL", "https://api.todoconta.com/api/desktop/license"
)
# Kill switch para la beta: con "0" cualquier cuenta autenticada entra.
EXIGIR_LICENCIA = os.environ.get("EXIGIR_LICENCIA", "1") != "0"
# Allow-list de correos (beta cerrada / soporte): brincan la validación de plan.
ALLOWLIST_EMAILS = {
    e.strip().lower()
    for e in os.environ.get("ALLOWLIST_EMAILS", "").split(",")
    if e.strip()
}

AGENTE_IMAGEN = os.environ.get("AGENTE_IMAGEN", "todoconta/agente:dev")
PUBLIC_BASE = os.environ.get("PUBLIC_BASE", "https://agente.todoconta.com").rstrip("/")
DOMINIO = PUBLIC_BASE.split("://", 1)[-1]
RED_AGENTES = os.environ.get("RED_AGENTES", "agentes")
CORS_WEB = [
    o.strip()
    for o in os.environ.get("CORS_ORIGINS", "https://app.todoconta.com").split(",")
    if o.strip()
]
REGISTRO_PATH = Path(os.environ.get("REGISTRO_PATH", "/registro/registry.json"))

# A dónde regresa Google (vía Supabase) en la web. Fijo por env: el cliente NO
# elige el redirect, así nadie puede mandar el `auth_code` a otro dominio. Debe
# estar en "Redirect URLs" de Supabase Auth. Va fuera de /auth/*, que Vercel
# reescribe al producto viejo (ui/vercel.json).
OAUTH_REDIRECT_WEB = os.environ.get(
    "OAUTH_REDIRECT_WEB", "https://app.todoconta.com/acceso/google"
).strip()

# Freno para abrir espacios NUEVOS (no aplica a quien ya tiene contenedor: ese
# siempre entra). Lo que de verdad se acaba es la memoria: un agente inactivo usa
# ~40 MB, pero cada trabajo con Chromium puede llegar a 1 GB. Por eso el freno
# principal es la memoria disponible del host (MemAvailable de /proc/meminfo, que
# dentro del contenedor es la del host): por debajo de `MIN_MEMORIA_LIBRE_MB` no
# se abren espacios nuevos (0 = no medir). `MAX_AGENTES` queda como techo duro de
# contenedores corriendo (0 = sin techo). Ver deploy/vps/README.md.
MIN_MEMORIA_LIBRE_MB = int(os.environ.get("MIN_MEMORIA_LIBRE_MB", "1536"))
MEMINFO_PATH = Path(os.environ.get("MEMINFO_PATH", "/proc/meminfo"))
MAX_AGENTES = int(os.environ.get("MAX_AGENTES", "100"))
# Cada cuántos minutos se detienen los espacios de cuentas sin plan (0 = nunca).
# La primera revisión corre a los pocos minutos de arrancar el provisioner.
REVISAR_AGENTES_CADA_MIN = int(os.environ.get("REVISAR_AGENTES_CADA_MIN", "360"))
# Webhook opcional (Slack/Discord o similar) para avisar que se llenó el tope.
ALERTA_WEBHOOK_URL = os.environ.get("ALERTA_WEBHOOK_URL", "").strip()
# El provisioner solo es alcanzable detrás de Traefik: la IP del cliente viene
# en X-Forwarded-For. Sin esto, todos los intentos comparten la IP de Traefik y
# el límite por IP se vuelve global. "0" = usar la IP de la conexión.
CONFIAR_X_FORWARDED_FOR = os.environ.get("CONFIAR_X_FORWARDED_FOR", "1") != "0"
# Dominios de correo temporales que no pueden registrar cuentas. Con la env
# DOMINIOS_DESECHABLES (separados por coma) se reemplaza esta lista.
_DESECHABLES_DEFAULT = (
    "mailinator.com",
    "guerrillamail.com",
    "sharklasers.com",
    "10minutemail.com",
    "temp-mail.org",
    "tempmail.com",
    "yopmail.com",
    "trashmail.com",
    "getnada.com",
    "maildrop.cc",
    "dispostable.com",
    "throwawaymail.com",
)
DOMINIOS_DESECHABLES = {
    d.strip().lower()
    for d in os.environ.get("DOMINIOS_DESECHABLES", ",".join(_DESECHABLES_DEFAULT)).split(",")
    if d.strip()
}

_TIMEOUT = 15


def _master_key() -> bytes:
    raw = os.environ.get("SAT_DM_MASTER_KEY", "")
    if not raw:
        raise RuntimeError("SAT_DM_MASTER_KEY no está configurada")
    clave = base64.b64decode(raw)
    if len(clave) < 32:
        raise RuntimeError("SAT_DM_MASTER_KEY debe ser >= 32 bytes en base64")
    return clave


# ---------------------------------------------------------------------------
# Derivación determinista por usuario
# ---------------------------------------------------------------------------


def _derivar(user_id: str) -> dict:
    master = _master_key()

    def _hmac(etiqueta: str) -> bytes:
        return hmac.new(master, f"{etiqueta}:{user_id}".encode(), hashlib.sha256).digest()

    return {
        "slug": _hmac("slug").hex()[:12],
        "token": _hmac("token").hex(),
        # 32 bytes exactos → clave AES-256 de secretos.enc del agente.
        "secrets_key": base64.b64encode(_hmac("secretos")).decode(),
    }


# ---------------------------------------------------------------------------
# GoTrue (Supabase) — mismas llamadas REST que el agente desktop
# ---------------------------------------------------------------------------

_MENSAJES = {
    "invalid_credentials": "Correo o contraseña incorrectos.",
    "email_not_confirmed": "Tu correo aún no está confirmado. Entra con un código de acceso.",
    "otp_expired": "El código expiró o no es válido. Pide uno nuevo.",
    "otp_disabled": "No encontramos una cuenta con ese correo.",
    "over_email_send_rate_limit": "Demasiados intentos. Espera un minuto y vuelve a intentar.",
    "over_request_rate_limit": "Demasiados intentos. Espera un momento y vuelve a intentar.",
    "weak_password": "Esa contraseña es muy débil. Usa al menos 8 caracteres, con letras y números.",
    "email_address_invalid": "Escribe un correo válido.",
    "signup_disabled": "Por ahora no estamos creando cuentas nuevas. Intenta más tarde.",
    # Acceso con Google (PKCE): el code o el verifier no cuadran, o el flujo expiró.
    "bad_code_verifier": "No pudimos completar el acceso con Google. Intenta de nuevo.",
    "bad_oauth_state": "No pudimos completar el acceso con Google. Intenta de nuevo.",
    "bad_oauth_callback": "No pudimos completar el acceso con Google. Intenta de nuevo.",
    "flow_state_not_found": "El acceso con Google expiró. Vuelve a intentarlo.",
    "flow_state_expired": "El acceso con Google expiró. Vuelve a intentarlo.",
    "provider_disabled": "El acceso con Google no está disponible por el momento.",
}

# Códigos de GoTrue que dicen "ese correo ya tiene cuenta". En el registro se
# contestan igual que un registro nuevo para no revelar qué correos existen.
_CODIGOS_CORREO_EXISTE = ("user_already_exists", "email_exists")
_CODIGOS_LIMITE = ("over_email_send_rate_limit", "over_request_rate_limit")
# Errores del canje de Google que ya traen su propio mensaje; cualquier otro se
# contesta con el genérico de Google (nunca "Correo o contraseña incorrectos").
_CODIGOS_OAUTH = (
    "bad_code_verifier",
    "bad_oauth_state",
    "bad_oauth_callback",
    "flow_state_not_found",
    "flow_state_expired",
    "provider_disabled",
)
_PROVIDERS_OAUTH = {"google"}


class ErrorGotrue(HTTPException):
    """HTTPException con el código original de GoTrue (para decidir qué contestar)."""

    def __init__(self, status_code: int, detail: str, codigo: str):
        super().__init__(status_code=status_code, detail=detail)
        self.codigo = codigo


class ErrorProvision(HTTPException):
    """Error con `motivo` legible por la UI (p. ej. "capacidad" o "sin_plan").

    `extra` son campos adicionales del cuerpo (p. ej. la sesión para pagar del
    403 sin plan). Nunca se loguean: pueden traer el token del usuario.
    """

    def __init__(self, status_code: int, detail: str, motivo: str, extra: Optional[dict] = None):
        super().__init__(status_code=status_code, detail=detail)
        self.motivo = motivo
        self.extra = extra or {}

    def __repr__(self) -> str:  # sin `extra`: no filtrar el token a un log por accidente
        return f"ErrorProvision(status_code={self.status_code}, motivo={self.motivo!r})"


def _error_gotrue(resp: requests.Response) -> ErrorGotrue:
    try:
        data = resp.json()
    except ValueError:
        data = {}
    code = data.get("error_code") or data.get("error") or ""
    msg = data.get("msg") or data.get("error_description") or ""
    if code == "invalid_grant" or "Invalid login credentials" in str(msg):
        code = "invalid_credentials"
    detalle = _MENSAJES.get(code, "No pudimos completar la operación. Intenta de nuevo.")
    status = resp.status_code if 400 <= resp.status_code < 500 else 502
    return ErrorGotrue(status_code=status, detail=detalle, codigo=str(code))


def _gotrue_post(path: str, payload: dict, params: Optional[dict] = None) -> dict:
    try:
        resp = requests.post(
            f"{SUPABASE_URL}/auth/v1{path}",
            json=payload,
            params=params,
            headers={"apikey": SUPABASE_ANON_KEY},
            timeout=_TIMEOUT,
        )
    except requests.RequestException:
        raise HTTPException(status_code=502, detail="No pudimos conectar con el servicio de cuentas.")
    if resp.status_code >= 400:
        raise _error_gotrue(resp)
    try:
        return resp.json()
    except ValueError:
        return {}


def _gotrue_user(access_token: str) -> dict:
    try:
        resp = requests.get(
            f"{SUPABASE_URL}/auth/v1/user",
            headers={"apikey": SUPABASE_ANON_KEY, "Authorization": f"Bearer {access_token}"},
            timeout=_TIMEOUT,
        )
    except requests.RequestException:
        raise HTTPException(status_code=502, detail="No pudimos conectar con el servicio de cuentas.")
    if resp.status_code != 200:
        raise HTTPException(status_code=401, detail="La sesión no es válida. Vuelve a iniciar sesión.")
    return resp.json()


def _sesion_de(data: dict) -> dict:
    user = data.get("user") or {}
    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token"),
        "user_id": user.get("id", ""),
        "email": user.get("email"),
    }


# ---------------------------------------------------------------------------
# Licencia (todoconta-apps)
# ---------------------------------------------------------------------------


# Planes que abren la versión web. Los calcula `getDesktopLicense`
# (todoconta-apps, apps/web/src/lib/desktop/auth.ts): free | trial | premium |
# founder. El trial entra: son los 15 días que promete el producto.
PLANES_CON_ACCESO = ("trial", "premium", "founder")


def _plan_da_acceso(lic: dict) -> bool:
    """True si la licencia que devolvió /api/desktop/license abre la web.

    Manda `capacidades.web` (planes v3): ya resuelve fundadores solo escritorio,
    planes pagados y las excepciones por cuenta (`plan_overrides`, desde el CRM).

    Sin ese campo (backend viejo) se usa la regla de antes: `plan`,
    `is_founder` y `premium_features_unlocked`, NO `subscription_active` ni
    `subscription_status`. Mirar esos dos dejaba muerta la rama del trial: quien
    estaba dentro de sus 15 días rebotaba con el mismo 403 que una cuenta sin
    plan, y como el checkout vive detrás del agente, no tenía por dónde salir.
    """
    caps = lic.get("capacidades")
    if isinstance(caps, dict) and isinstance(caps.get("web"), bool):
        return caps["web"]
    return bool(
        lic.get("plan") in PLANES_CON_ACCESO
        or lic.get("is_founder")
        or lic.get("premium_features_unlocked")
    )


# Planes de pago: abren espacio aunque el tope `MAX_AGENTES` esté lleno. El
# trial no entra aquí: son cuentas nuevas, justo lo que el tope regula.
PLANES_PAGADOS = ("premium", "founder")


def _plan_pagado(lic: dict) -> bool:
    """True si la licencia es de una cuenta que paga (o fundador)."""
    return bool(lic.get("plan") in PLANES_PAGADOS or lic.get("is_founder"))


MENSAJE_SIN_PLAN = (
    "Tu prueba de TodoConta terminó o tu plan no está activo. "
    "Elige tu plan para seguir en la web."
)
# Fundador sin plan que dé web: su licencia es de la app de escritorio.
MENSAJE_SOLO_ESCRITORIO = (
    "Tu licencia de fundador es para la app de escritorio. "
    "Para usar TodoConta en la web, elige un plan."
)


def _expira_jwt(access_token: str) -> Optional[int]:
    """`exp` (epoch, segundos) del JWT de Supabase, o None si no se puede leer.

    Solo informa a la UI cuándo deja de servir el token para pagar; no valida
    la firma (eso lo hace quien lo recibe, todoconta-apps).
    """
    try:
        carga = access_token.split(".")[1]
        carga += "=" * (-len(carga) % 4)
        exp = json.loads(base64.urlsafe_b64decode(carga)).get("exp")
    except (IndexError, ValueError, TypeError, AttributeError):
        return None
    return int(exp) if isinstance(exp, (int, float)) else None


def _venta_de(lic: dict) -> dict:
    """Lo que la UI necesita de `venta` para cobrar: interruptor v3 y promo."""
    venta = lic.get("venta")
    if not isinstance(venta, dict):
        return {}
    return {k: venta[k] for k in ("planes_v3_activos", "promo") if k in venta}


def _error_sin_plan(sesion: dict, lic: dict) -> ErrorProvision:
    """403 "sin_plan" con lo necesario para pagar desde el login.

    El checkout vive detrás del agente y el agente no se enciende sin plan, así
    que la UI paga directo contra todoconta-apps (/api/desktop/subscribe y
    /transfer-intent) con el Bearer del propio usuario. El usuario acaba de
    autenticarse: devolverle SU token es lo mismo que el 200 de un login. Nunca
    se loguea.
    """
    token = sesion["access_token"]
    extra: dict = {
        "sesion_pago": {
            "access_token": token,
            "expires_at": _expira_jwt(token),
            "email": sesion.get("email"),
        }
    }
    venta = _venta_de(lic)
    if venta:
        extra["venta"] = venta
    mensaje = MENSAJE_SOLO_ESCRITORIO if lic.get("is_founder") else MENSAJE_SIN_PLAN
    return ErrorProvision(status_code=403, detail=mensaje, motivo="sin_plan", extra=extra)


def _validar_licencia(sesion: dict) -> dict:
    """403 "sin_plan" si la cuenta no tiene plan que dé acceso a la versión web.

    Devuelve la licencia (vacía si no se consultó: allow-list o kill switch).
    """
    access_token = sesion["access_token"]
    email = sesion.get("email")
    if email and email.lower() in ALLOWLIST_EMAILS:
        return {}
    if not EXIGIR_LICENCIA:
        return {}
    try:
        resp = requests.get(
            LICENCIA_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=_TIMEOUT,
        )
    except requests.RequestException:
        raise HTTPException(status_code=502, detail="No pudimos validar tu plan. Intenta más tarde.")
    if resp.status_code == 401:
        raise HTTPException(status_code=401, detail="La sesión no es válida. Vuelve a iniciar sesión.")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="No pudimos validar tu plan. Intenta más tarde.")
    try:
        lic = resp.json()
    except ValueError:
        raise HTTPException(status_code=502, detail="No pudimos validar tu plan. Intenta más tarde.")
    if not isinstance(lic, dict):
        raise HTTPException(status_code=502, detail="No pudimos validar tu plan. Intenta más tarde.")
    if not _plan_da_acceso(lic):
        raise _error_sin_plan(sesion, lic)
    return lic


# ---------------------------------------------------------------------------
# Docker: asegurar el contenedor del usuario
# ---------------------------------------------------------------------------

_docker_lock = threading.Lock()


def _docker():
    import docker

    return docker.from_env()


def _labels_traefik(slug: str) -> dict:
    r = f"agente-{slug}"
    return {
        "traefik.enable": "true",
        f"traefik.http.routers.{r}.rule": f"Host(`{DOMINIO}`) && PathPrefix(`/u/{slug}`)",
        f"traefik.http.routers.{r}.entrypoints": "websecure",
        f"traefik.http.routers.{r}.tls.certresolver": "letsencrypt",
        f"traefik.http.middlewares.{r}-strip.stripprefix.prefixes": f"/u/{slug}",
        f"traefik.http.routers.{r}.middlewares": f"{r}-strip",
        f"traefik.http.services.{r}.loadbalancer.server.port": "8787",
        "traefik.docker.network": RED_AGENTES,
        # Marca propia para poder listar/administrar los agentes.
        "todoconta.agente": "1",
    }


MENSAJE_SIN_CAPACIDAD = (
    "Estamos preparando más espacio para cuentas nuevas. "
    "Vuelve a intentarlo en unos minutos."
)

_ALERTA_CADA_S = 600
_ultima_alerta = 0.0
_alerta_lock = threading.Lock()


def _alertar(texto: str) -> None:
    """Avisa por webhook (si hay) sin frenar la respuesta; máximo una cada 10 min."""
    global _ultima_alerta
    if not ALERTA_WEBHOOK_URL:
        return
    with _alerta_lock:
        ahora = time.monotonic()
        if _ultima_alerta and ahora - _ultima_alerta < _ALERTA_CADA_S:
            return
        _ultima_alerta = ahora

    def _enviar() -> None:
        try:
            # "text" lo leen Slack y similares; "content", Discord.
            requests.post(
                ALERTA_WEBHOOK_URL, json={"text": texto, "content": texto}, timeout=5
            )
        except requests.RequestException:
            logger.warning("no se pudo enviar la alerta al webhook", exc_info=True)

    threading.Thread(target=_enviar, daemon=True).start()


def _agentes_corriendo(cli) -> int:
    """Contenedores de agente creados por el provisioner que están corriendo."""
    return len(
        cli.containers.list(filters={"label": "todoconta.agente=1", "status": "running"})
    )


def _memoria_disponible_mb() -> Optional[int]:
    """MemAvailable del host en MB, o None si no se puede leer (no frena)."""
    try:
        for linea in MEMINFO_PATH.read_text().splitlines():
            if linea.startswith("MemAvailable:"):
                return int(linea.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        logger.warning("no se pudo leer la memoria disponible de %s", MEMINFO_PATH, exc_info=True)
    return None


def _motivo_sin_lugar(cli) -> Optional[str]:
    """Por qué no cabe un espacio NUEVO (texto para logs y alerta), o None si cabe."""
    if MIN_MEMORIA_LIBRE_MB > 0:
        libre = _memoria_disponible_mb()
        if libre is not None and libre < MIN_MEMORIA_LIBRE_MB:
            return f"memoria disponible {libre} MB (mínimo {MIN_MEMORIA_LIBRE_MB} MB)"
    if MAX_AGENTES > 0:
        corriendo = _agentes_corriendo(cli)
        if corriendo >= MAX_AGENTES:
            return f"{corriendo}/{MAX_AGENTES} agentes corriendo"
    return None


def _verificar_capacidad(cli) -> None:
    """503 (motivo "capacidad") si ya no caben espacios NUEVOS en el host."""
    motivo = _motivo_sin_lugar(cli)
    if motivo is None:
        return
    logger.warning("capacidad llena: %s; una cuenta nueva quedó en espera", motivo)
    _alertar(
        f"TodoConta: capacidad llena ({motivo}). "
        "Una cuenta nueva no pudo abrir su espacio en la web."
    )
    raise ErrorProvision(status_code=503, detail=MENSAJE_SIN_CAPACIDAD, motivo="capacidad")


def _asegurar_agente(user_id: str, pagado: bool = False) -> dict:
    """Crea (o arranca) el contenedor del usuario. Devuelve la derivación.

    El freno de capacidad (memoria y `MAX_AGENTES`) solo aplica a contenedores
    NUEVOS: si el usuario ya tiene el suyo (corriendo o detenido), siempre
    entra. Una cuenta que paga (`pagado`) tampoco se frena: el freno es para
    cuentas de prueba, y un cliente que acaba de pagar no puede quedarse afuera.
    """
    import docker as docker_sdk

    d = _derivar(user_id)
    slug = d["slug"]
    nombre = f"agente-{slug}"

    with _docker_lock:
        cli = _docker()
        try:
            cont = cli.containers.get(nombre)
        except docker_sdk.errors.NotFound:
            cont = None

        # Antes de crear red o volumen: si no cabe, no se deja basura a medias.
        if cont is None:
            if pagado:
                motivo = _motivo_sin_lugar(cli)
                if motivo is not None:
                    logger.warning("capacidad llena (%s), pero la cuenta paga: se abre su espacio", motivo)
            else:
                _verificar_capacidad(cli)

        try:
            cli.networks.get(RED_AGENTES)
        except docker_sdk.errors.NotFound:
            cli.networks.create(RED_AGENTES, driver="bridge")

        try:
            cli.volumes.get(f"agente-datos-{slug}")
        except docker_sdk.errors.NotFound:
            cli.volumes.create(f"agente-datos-{slug}")

        if cont is not None:
            if cont.status != "running":
                cont.start()
        else:
            cli.containers.run(
                AGENTE_IMAGEN,
                name=nombre,
                detach=True,
                network=RED_AGENTES,
                mem_limit="1g",
                restart_policy={"Name": "unless-stopped"},
                volumes={f"agente-datos-{slug}": {"bind": "/data", "mode": "rw"}},
                environment={
                    "SAT_AGENT_TOKEN": d["token"],
                    "SAT_DM_SECRETS_KEY": d["secrets_key"],
                    "SAT_DM_CORS_ORIGINS": ",".join(CORS_WEB),
                },
                labels=_labels_traefik(slug),
                log_config={"type": "json-file", "config": {"max-size": "10m", "max-file": "3"}},
            )
            logger.info("contenedor %s creado", nombre)

    # Esperar a que el agente responda (primer arranque tarda unos segundos).
    # El provisioner comparte la red `agentes`: resuelve por nombre de contenedor.
    limite = time.monotonic() + 45
    url = f"http://{nombre}:8787/health?token={d['token']}"
    while time.monotonic() < limite:
        try:
            if requests.get(url, timeout=3).status_code == 200:
                return d
        except requests.RequestException:
            pass
        time.sleep(1.5)
    raise HTTPException(
        status_code=503,
        detail="Tu espacio está arrancando; intenta de nuevo en unos segundos.",
    )


# ---------------------------------------------------------------------------
# Limpieza: detener los espacios de cuentas sin plan
# ---------------------------------------------------------------------------

# El piloto (fase 1, compose propio) no lo maneja el provisioner.
_NO_DETENER = {"agente-piloto"}
# Un espacio recién arrancado todavía no recibe la sesión del usuario
# (adopt-session) y contestaría "sin sesión": se deja en paz un rato.
_GRACIA_ARRANQUE_S = 30 * 60
_PRIMERA_REVISION_S = 5 * 60


def _token_de(cont) -> Optional[str]:
    """`SAT_AGENT_TOKEN` del contenedor (el provisioner lo puso al crearlo)."""
    for par in (cont.attrs.get("Config") or {}).get("Env") or []:
        if par.startswith("SAT_AGENT_TOKEN="):
            return par.split("=", 1)[1]
    return None


def _arranco_hace_poco(cont, ahora: datetime) -> bool:
    """True si el contenedor arrancó hace menos de `_GRACIA_ARRANQUE_S`."""
    inicio = ((cont.attrs.get("State") or {}).get("StartedAt") or "")[:19]
    try:
        arranco = datetime.strptime(inicio, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return True  # sin fecha legible: mejor no tocarlo
    return (ahora - arranco).total_seconds() < _GRACIA_ARRANQUE_S


def _cuenta_sin_plan(nombre: str, token: str) -> Optional[bool]:
    """¿La cuenta de este espacio ya no tiene plan? None si no se pudo saber.

    Le pregunta al propio agente (`/auth/license?refresh=true`): tiene la
    sesión del usuario y la misma lógica de licencia que la app, incluidos los
    miembros de un equipo que heredan el plan del dueño. Ante cualquier duda
    (agente que no contesta, licencia que no se pudo refrescar) devuelve None
    y el espacio se queda como está.
    """
    try:
        resp = requests.get(
            f"http://{nombre}:8787/auth/license?refresh=true",
            headers={"X-Agent-Token": token},
            timeout=_TIMEOUT,
        )
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    try:
        lic = resp.json()
    except ValueError:
        return None
    if not isinstance(lic, dict):
        return None
    if lic.get("authenticated") is False:
        # Sin sesión (cerró sesión o le venció): el espacio no puede hacer
        # nada en segundo plano. Al volver a entrar, el login lo arranca.
        return True
    if lic.get("stale") or lic.get("offline"):
        return None
    return not _plan_da_acceso(lic)


def revisar_agentes() -> list:
    """Detiene los espacios corriendo cuya cuenta ya no tiene plan.

    Detener no borra nada: el volumen y las claves siguen ahí, y el siguiente
    login con plan lo vuelve a arrancar (`_asegurar_agente`). Devuelve los
    nombres de los contenedores detenidos.
    """
    if not EXIGIR_LICENCIA:
        return []  # beta abierta: sin plan también se entra, no hay qué limpiar
    cli = _docker()
    with _docker_lock:
        corriendo = cli.containers.list(
            filters={"label": "todoconta.agente=1", "status": "running"}
        )
    ahora = datetime.now(timezone.utc)
    detenidos = []
    for cont in corriendo:
        nombre = cont.name
        if nombre in _NO_DETENER or _arranco_hace_poco(cont, ahora):
            continue
        token = _token_de(cont)
        if not token or _cuenta_sin_plan(nombre, token) is not True:
            continue
        with _docker_lock:
            try:
                cont.reload()
                if cont.status != "running":
                    continue
                cont.stop(timeout=20)
            except Exception:  # noqa: BLE001 — un contenedor no frena la revisión
                logger.warning("no se pudo detener %s", nombre, exc_info=True)
                continue
        detenidos.append(nombre)
    if detenidos:
        logger.info(
            "revisión de espacios: %s detenidos por cuenta sin plan (%s)",
            len(detenidos),
            ", ".join(detenidos),
        )
    return detenidos


def _bucle_revision() -> None:
    time.sleep(_PRIMERA_REVISION_S)
    while True:
        try:
            revisar_agentes()
        except Exception:  # noqa: BLE001 — el hilo no debe morir
            logger.exception("falló la revisión de espacios")
        time.sleep(REVISAR_AGENTES_CADA_MIN * 60)


# ---------------------------------------------------------------------------
# Registro (bookkeeping, no estado crítico)
# ---------------------------------------------------------------------------

_registro_lock = threading.Lock()


def _registrar_login(user_id: str, email: Optional[str], slug: str) -> None:
    try:
        with _registro_lock:
            datos = {}
            if REGISTRO_PATH.exists():
                try:
                    datos = json.loads(REGISTRO_PATH.read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    datos = {}
            ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
            entrada = datos.get(user_id) or {"creado_en": ahora}
            entrada.update({"email": email, "slug": slug, "ultimo_login": ahora})
            datos[user_id] = entrada
            REGISTRO_PATH.parent.mkdir(parents=True, exist_ok=True)
            REGISTRO_PATH.write_text(
                json.dumps(datos, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            os.chmod(REGISTRO_PATH, 0o600)
    except OSError:
        logger.warning("no se pudo escribir registry.json", exc_info=True)


# ---------------------------------------------------------------------------
# Rate limit simple (en memoria, por IP y por correo)
# ---------------------------------------------------------------------------

_intentos: dict = {}
_intentos_lock = threading.Lock()
_RATE_MAX = 8
_RATE_VENTANA_S = 300
# Por correo: frena que alguien use el registro para bombardear un buzón
# ajeno aunque cambie de IP. Cubre envío, reenvío y verificación del código.
_RATE_MAX_CORREO = int(os.environ.get("RATE_MAX_CORREO", "8"))
_RATE_VENTANA_CORREO_S = 600
_MENSAJE_LIMITE = "Demasiados intentos. Espera unos minutos y vuelve a intentar."


def _ip_cliente(request: Request) -> str:
    if CONFIAR_X_FORWARDED_FOR:
        primera = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if primera:
            return primera
    return (request.client.host if request.client else "?") or "?"


def _consumir_intento(clave: str, maximo: int, ventana_s: float, ahora: float) -> None:
    """Registra un intento para `clave`; 429 si ya se agotó su ventana."""
    marcas = [t for t in _intentos.get(clave, []) if ahora - t < ventana_s]
    if len(marcas) >= maximo:
        raise HTTPException(status_code=429, detail=_MENSAJE_LIMITE)
    marcas.append(ahora)
    _intentos[clave] = marcas


def _rate_limit(request: Request, email: Optional[str] = None) -> None:
    ahora = time.monotonic()
    with _intentos_lock:
        _consumir_intento(f"ip:{_ip_cliente(request)}", _RATE_MAX, _RATE_VENTANA_S, ahora)
        correo = (email or "").strip().lower()
        if correo:
            _consumir_intento(
                f"correo:{correo}", _RATE_MAX_CORREO, _RATE_VENTANA_CORREO_S, ahora
            )


# ---------------------------------------------------------------------------
# Registro de cuentas nuevas: validación del correo
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validar_correo_registro(email: str) -> None:
    """400 si el correo no sirve para abrir una cuenta (formato o desechable)."""
    correo = email.strip().lower()
    if not _EMAIL_RE.match(correo):
        raise HTTPException(status_code=400, detail="Escribe un correo válido.")
    dominio = correo.rsplit("@", 1)[-1]
    if dominio in DOMINIOS_DESECHABLES or any(
        dominio.endswith(f".{d}") for d in DOMINIOS_DESECHABLES
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "Usa un correo permanente, de tu despacho o personal. "
                "No aceptamos correos temporales."
            ),
        )


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

@asynccontextmanager
async def _ciclo_de_vida(_app):
    if REVISAR_AGENTES_CADA_MIN > 0:
        threading.Thread(target=_bucle_revision, name="revision-espacios", daemon=True).start()
    yield


app = FastAPI(
    title="TodoConta — Provisioner", docs_url=None, redoc_url=None, lifespan=_ciclo_de_vida
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_WEB,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ErrorProvision)
async def _manejar_error_provision(request: Request, exc: ErrorProvision):
    # Mismo {"detail"} de siempre + `motivo`, para que la UI ofrezca la salida
    # correcta (p. ej. con capacidad llena: usar la app de escritorio).
    # Con `sin_plan` va además la sesión para pagar desde el login (ver
    # `_error_sin_plan`). `no-store`: que nada en medio guarde el token.
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "motivo": exc.motivo, **exc.extra},
        headers={"Cache-Control": "no-store"},
    )


class LoginPasswordRequest(BaseModel):
    email: str
    password: str


class OtpSendRequest(BaseModel):
    email: str
    # Registro por código: el mismo código crea la cuenta (con `nombre`).
    crear_cuenta: bool = False
    nombre: str = ""
    # "signup": reenviar la confirmación de un registro con contraseña.
    tipo: Optional[str] = None


class OtpVerifyRequest(BaseModel):
    email: str
    token: str
    # "email": login o registro por código · "signup": confirmar registro con contraseña.
    tipo: str = "email"


class SignupRequest(BaseModel):
    email: str
    password: str
    nombre: str = ""


class ConTokenRequest(BaseModel):
    access_token: str
    refresh_token: Optional[str] = None


class OauthStartRequest(BaseModel):
    provider: str = "google"


class OauthCallbackRequest(BaseModel):
    code: str
    verifier: str


def _aprovisionar(sesion: dict) -> dict:
    """Valida licencia + asegura contenedor. Devuelve el payload para la UI."""
    user_id = sesion["user_id"]
    if not user_id:
        raise HTTPException(status_code=401, detail="La sesión no es válida.")
    lic = _validar_licencia(sesion)
    d = _asegurar_agente(user_id, pagado=_plan_pagado(lic))
    _registrar_login(user_id, sesion.get("email"), d["slug"])
    return {
        "base_url": f"{PUBLIC_BASE}/u/{d['slug']}",
        "token": d["token"],
        "session": sesion,
    }


@app.get("/provision/health")
def health():
    return {"status": "ok", "servicio": "provisioner"}


@app.post("/provision/login-password")
def login_password(req: LoginPasswordRequest, request: Request):
    _rate_limit(request, req.email)
    data = _gotrue_post(
        "/token",
        {"email": req.email.strip(), "password": req.password},
        params={"grant_type": "password"},
    )
    return _aprovisionar(_sesion_de(data))


@app.post("/provision/otp-send")
def otp_send(req: OtpSendRequest, request: Request):
    correo = req.email.strip()
    _rate_limit(request, correo)

    if req.tipo == "signup":
        # Reenvío de la confirmación de un registro con contraseña. Si el
        # correo no tiene registro pendiente se contesta igual (no revelamos
        # qué correos existen); solo el límite de envíos se informa.
        try:
            _gotrue_post("/resend", {"type": "signup", "email": correo})
        except ErrorGotrue as e:
            if e.codigo in _CODIGOS_LIMITE:
                raise
            logger.info("resend signup sin efecto (%s)", e.codigo or e.status_code)
        return {"ok": True}

    if req.crear_cuenta:
        # Registro por código: el código confirma el correo y crea la cuenta.
        # Si el correo ya tiene cuenta, GoTrue manda un código de acceso normal.
        _validar_correo_registro(correo)
        payload: dict = {"email": correo, "create_user": True}
        nombre = req.nombre.strip()
        if nombre:
            payload["data"] = {"full_name": nombre}
        _gotrue_post("/otp", payload)
        return {"ok": True}

    # Login por código: create_user=False, así un typo no crea cuentas fantasma.
    _gotrue_post("/otp", {"email": correo, "create_user": False})
    return {"ok": True}


@app.post("/provision/signup")
def signup(req: SignupRequest, request: Request):
    """Registro con correo + contraseña desde la web.

    Con confirmación de correo (default de Supabase) no hay sesión inmediata:
    GoTrue manda un código y la UI lo verifica en /provision/otp-verify con
    tipo "signup". Si el correo ya existe, la respuesta es la misma que la de
    un registro nuevo (el código simplemente no llega).
    """
    correo = req.email.strip()
    _rate_limit(request, correo)
    _validar_correo_registro(correo)
    if len(req.password) < 8:
        raise HTTPException(
            status_code=400, detail="La contraseña debe tener mínimo 8 caracteres."
        )
    payload: dict = {"email": correo, "password": req.password}
    nombre = req.nombre.strip()
    if nombre:
        payload["data"] = {"full_name": nombre}
    try:
        data = _gotrue_post("/signup", payload)
    except ErrorGotrue as e:
        if e.codigo in _CODIGOS_CORREO_EXISTE:
            return {"ok": True, "requiere_confirmacion": True}
        raise
    if data.get("access_token"):
        # Proyecto sin confirmación de correo: la cuenta ya tiene sesión.
        return {**_aprovisionar(_sesion_de(data)), "requiere_confirmacion": False}
    return {"ok": True, "requiere_confirmacion": True}


@app.post("/provision/otp-verify")
def otp_verify(req: OtpVerifyRequest, request: Request):
    correo = req.email.strip()
    _rate_limit(request, correo)
    if req.tipo not in ("email", "signup"):
        raise HTTPException(status_code=400, detail="Tipo de verificación no válido.")
    data = _gotrue_post(
        "/verify",
        {"type": req.tipo, "email": correo, "token": req.token.strip()},
    )
    return _aprovisionar(_sesion_de(data))


@app.post("/provision/con-token")
def con_token(req: ConTokenRequest, request: Request):
    """OAuth (Google) y magic links: tokens ya emitidos por Supabase."""
    _rate_limit(request)
    user = _gotrue_user(req.access_token.strip())
    sesion = {
        "access_token": req.access_token.strip(),
        "refresh_token": req.refresh_token,
        "user_id": user.get("id", ""),
        "email": user.get("email"),
    }
    return _aprovisionar(sesion)


# ---------------------------------------------------------------------------
# Acceso con Google en la web (OAuth con PKCE)
# ---------------------------------------------------------------------------


def _code_verifier() -> str:
    """code_verifier PKCE: base64url sin padding (~43 caracteres)."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


def _code_challenge(verifier: str) -> str:
    """code_challenge S256 del verifier (base64url sin padding)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@app.post("/provision/oauth/start")
def oauth_start(req: OauthStartRequest, request: Request):
    """URL de `/authorize` de GoTrue + el verifier que el navegador guarda.

    El redirect sale de `OAUTH_REDIRECT_WEB`: cualquier `redirect_to` que mande
    el cliente se ignora (el modelo no tiene ese campo).
    """
    _rate_limit(request)
    if req.provider not in _PROVIDERS_OAUTH:
        raise HTTPException(status_code=400, detail=_MENSAJES["provider_disabled"])
    verifier = _code_verifier()
    params = {
        "provider": req.provider,
        "redirect_to": OAUTH_REDIRECT_WEB,
        "code_challenge": _code_challenge(verifier),
        "code_challenge_method": "s256",
    }
    return {
        "url": f"{SUPABASE_URL}/auth/v1/authorize?{urlencode(params)}",
        "verifier": verifier,
    }


@app.post("/provision/oauth/callback")
def oauth_callback(req: OauthCallbackRequest, request: Request):
    """Canjea el `auth_code` de Google y abre el espacio, como un login.

    Mismo camino que `con-token`: valida la licencia (en una cuenta nueva la
    prueba arranca sola) y aplica la guarda de capacidad a espacios nuevos. Si
    el correo ya tenía cuenta (por código o contraseña), Supabase vincula la
    identidad de Google al mismo usuario: mismo user_id, mismo contenedor.
    """
    _rate_limit(request)
    code = req.code.strip()
    verifier = req.verifier.strip()
    if not code or not verifier:
        raise HTTPException(status_code=400, detail=_MENSAJES["flow_state_expired"])
    try:
        data = _gotrue_post(
            "/token",
            {"auth_code": code, "code_verifier": verifier},
            params={"grant_type": "pkce"},
        )
    except ErrorGotrue as e:
        if e.codigo in _CODIGOS_LIMITE or e.codigo in _CODIGOS_OAUTH:
            raise
        logger.warning("canje de Google rechazado por GoTrue (%s)", e.codigo or e.status_code)
        raise ErrorGotrue(
            status_code=e.status_code, detail=_MENSAJES["bad_code_verifier"], codigo=e.codigo
        )
    return _aprovisionar(_sesion_de(data))
