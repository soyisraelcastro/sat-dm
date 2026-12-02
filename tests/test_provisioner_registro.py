"""Registro desde la web en el provisioner (deploy/provisioner/main.py).

GoTrue, el endpoint de licencia y docker van simulados: se prueba el contrato
del provisioner (qué le pide a GoTrue, cuándo crea contenedores y qué contesta),
no los servicios externos.
"""

import base64
import hashlib
import importlib.util
import json
import logging
import sys
import types
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("fastapi")
import requests  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PROVISIONER = Path(__file__).parent.parent / "deploy" / "provisioner" / "main.py"


# `import docker` dentro del provisioner: en el repo hay una carpeta docker/ que
# le gana al SDK en sys.path, así que se inyecta un módulo mínimo con la única
# pieza que usa el código (errors.NotFound).
class _NoExiste(Exception):
    pass


docker = types.ModuleType("docker")
docker.errors = types.SimpleNamespace(NotFound=_NoExiste)
GOTRUE = "https://gotrue.test"
LICENCIA = "https://licencia.test/api/desktop/license"


# ---------------------------------------------------------------------------
# Carga del módulo con envs de prueba
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def prov(tmp_path_factory):
    envs = {
        "SAT_DM_MASTER_KEY": base64.b64encode(b"k" * 32).decode(),
        "REGISTRO_PATH": str(tmp_path_factory.mktemp("registro") / "registry.json"),
        "MAX_AGENTES": "2",
        # Sin memoria medible: cada prueba que la necesite apunta a su archivo.
        "MEMINFO_PATH": str(tmp_path_factory.mktemp("meminfo") / "no-existe"),
        # Sin el hilo de limpieza en las pruebas: se llama a mano.
        "REVISAR_AGENTES_CADA_MIN": "0",
        "EXIGIR_LICENCIA": "1",
        "LICENCIA_URL": LICENCIA,
        "TODOCONTA_SUPABASE_URL": GOTRUE,
    }
    mp = pytest.MonkeyPatch()
    for k, v in envs.items():
        mp.setenv(k, v)
    for k in ("ALERTA_WEBHOOK_URL", "DOMINIOS_DESECHABLES", "CONFIAR_X_FORWARDED_FOR"):
        mp.delenv(k, raising=False)
    spec = importlib.util.spec_from_file_location("provisioner_main_test", PROVISIONER)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["provisioner_main_test"] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop("provisioner_main_test", None)
    mp.undo()


# ---------------------------------------------------------------------------
# Dobles: requests (GoTrue + licencia + health) y docker
# ---------------------------------------------------------------------------


class Resp:
    def __init__(self, status: int, data=None):
        self.status_code = status
        self._data = data if data is not None else {}

    def json(self):
        return self._data


class FakeHttp:
    """Responde como GoTrue, la licencia y el /health del agente; registra llamadas."""

    def __init__(self):
        self.llamadas = []  # (metodo, ruta, json, params)
        self.respuestas = {}  # ruta de GoTrue -> Resp (sobrescribe el default)
        self.plan = "trial"
        # nombre de contenedor -> licencia que contesta su /auth/license
        self.licencias_agente = {}
        self.licencia_extra = {}  # campos extra de /api/desktop/license (p. ej. venta)
        self.licencia_status = 200

    def post(self, url, json=None, params=None, headers=None, timeout=None):
        ruta = url.replace(f"{GOTRUE}/auth/v1", "")
        self.llamadas.append(("POST", ruta, json, params))
        if ruta in self.respuestas:
            return self.respuestas[ruta]
        if ruta in ("/verify", "/token"):
            if (params or {}).get("grant_type") == "pkce":
                # Canje de Google: el usuario sale del auth_code de la prueba.
                correo = f"{(json or {}).get('auth_code')}@gmail.com"
            else:
                correo = (json or {}).get("email", "x@x.mx")
            return Resp(
                200,
                {
                    "access_token": f"tok-{correo}",
                    "refresh_token": "ref",
                    "user": {"id": f"user-{correo}", "email": correo},
                },
            )
        if ruta == "/signup":
            # Confirmación de correo activada (default): sin sesión.
            return Resp(200, {"id": "nuevo", "email": (json or {}).get("email")})
        return Resp(200, {})

    def get(self, url, headers=None, timeout=None):
        self.llamadas.append(("GET", url, None, None))
        if url == LICENCIA:
            return Resp(self.licencia_status, {"plan": self.plan, **self.licencia_extra})
        if url == f"{GOTRUE}/auth/v1/user":
            # con-token: GoTrue resuelve el usuario del access_token.
            token = (headers or {}).get("Authorization", "").removeprefix("Bearer ")
            correo = token.removeprefix("tok-") or "x@x.mx"
            return Resp(200, {"id": f"user-{correo}", "email": correo})
        if url.startswith("http://agente-") and "/auth/license?refresh=true" in url:
            nombre = url.split("//", 1)[1].split(":", 1)[0]
            if nombre not in self.licencias_agente:
                raise requests.ConnectionError("no contesta")
            return Resp(200, self.licencias_agente[nombre])
        if url.startswith("http://agente-") and "/health" in url:
            return Resp(200, {"status": "ok"})
        return Resp(404)

    def gotrue(self, ruta):
        return [c for c in self.llamadas if c[0] == "POST" and c[1] == ruta]


class FakeContenedor:
    def __init__(self, nombre, status="running", labels=None, arranco="2026-11-01T10:00:00.1Z"):
        self.name = nombre
        self.status = status
        self.labels = {"todoconta.agente": "1"} if labels is None else labels
        self.arrancado = False
        self.detenido = False
        self.attrs = {
            "Config": {"Env": [f"SAT_AGENT_TOKEN=tok-{nombre}", "SAT_DM_SECRETS_KEY=x"]},
            "State": {"StartedAt": arranco},
        }

    def start(self):
        self.status = "running"
        self.arrancado = True

    def stop(self, timeout=None):
        self.status = "exited"
        self.detenido = True

    def reload(self):
        pass


class FakeContenedores:
    def __init__(self):
        self.items = {}
        self.creados = []

    def get(self, nombre):
        if nombre not in self.items:
            raise docker.errors.NotFound(f"no existe {nombre}")
        return self.items[nombre]

    def list(self, filters=None):
        filters = filters or {}
        res = list(self.items.values())
        if filters.get("status"):
            res = [c for c in res if c.status == filters["status"]]
        if filters.get("label"):
            clave, _, valor = filters["label"].partition("=")
            res = [c for c in res if c.labels.get(clave) == valor]
        return res

    def run(self, imagen, name=None, labels=None, **kwargs):
        c = FakeContenedor(name, "running", labels or {})
        self.items[name] = c
        self.creados.append(name)
        return c


class FakeColeccion:
    def __init__(self):
        self.items = set()

    def get(self, nombre):
        if nombre not in self.items:
            raise docker.errors.NotFound(f"no existe {nombre}")
        return nombre

    def create(self, nombre, **kwargs):
        self.items.add(nombre)
        return nombre


class FakeDocker:
    def __init__(self):
        self.containers = FakeContenedores()
        self.networks = FakeColeccion()
        self.volumes = FakeColeccion()


@pytest.fixture
def http(prov, monkeypatch):
    fake = FakeHttp()
    monkeypatch.setattr(
        prov,
        "requests",
        types.SimpleNamespace(
            post=fake.post,
            get=fake.get,
            RequestException=requests.RequestException,
            Response=requests.Response,
        ),
    )
    return fake


@pytest.fixture
def dk(prov, monkeypatch):
    fake = FakeDocker()
    monkeypatch.setitem(sys.modules, "docker", docker)
    monkeypatch.setattr(prov, "_docker", lambda: fake)
    return fake


@pytest.fixture
def alertas(prov, monkeypatch):
    enviadas = []
    monkeypatch.setattr(prov, "_alertar", lambda texto: enviadas.append(texto))
    return enviadas


@pytest.fixture
def client(prov, http, dk, alertas):
    prov._intentos.clear()
    with TestClient(prov.app) as c:
        yield c


def _ip(n):
    return {"X-Forwarded-For": f"10.0.0.{n}"}


def _nombre_contenedor(prov, correo):
    return f"agente-{prov._derivar(f'user-{correo}')['slug']}"


# ---------------------------------------------------------------------------
# Registro por código
# ---------------------------------------------------------------------------


def test_registro_por_codigo_crea_la_cuenta_y_su_espacio(client, http, dk, prov):
    r = client.post(
        "/provision/otp-send",
        json={"email": "ana@despacho.mx", "crear_cuenta": True, "nombre": "Ana López"},
        headers=_ip(1),
    )
    assert r.status_code == 200
    (envio,) = http.gotrue("/otp")
    assert envio[2] == {
        "email": "ana@despacho.mx",
        "create_user": True,
        "data": {"full_name": "Ana López"},
    }

    r = client.post(
        "/provision/otp-verify",
        json={"email": "ana@despacho.mx", "token": "123456"},
        headers=_ip(1),
    )
    assert r.status_code == 200
    cuerpo = r.json()
    assert "/u/" in cuerpo["base_url"]
    assert cuerpo["session"]["email"] == "ana@despacho.mx"
    (verif,) = http.gotrue("/verify")
    assert verif[2]["type"] == "email"
    # La licencia se consultó (ahí arranca la prueba) y se creó su contenedor.
    assert any(c[0] == "GET" and c[1] == LICENCIA for c in http.llamadas)
    assert dk.containers.creados == [_nombre_contenedor(prov, "ana@despacho.mx")]


def test_login_por_codigo_sigue_sin_crear_cuentas(client, http):
    r = client.post("/provision/otp-send", json={"email": "beto@despacho.mx"}, headers=_ip(2))
    assert r.status_code == 200
    (envio,) = http.gotrue("/otp")
    assert envio[2] == {"email": "beto@despacho.mx", "create_user": False}


# ---------------------------------------------------------------------------
# Registro con contraseña
# ---------------------------------------------------------------------------


def test_registro_con_contrasena_confirma_con_codigo(client, http, dk):
    r = client.post(
        "/provision/signup",
        json={"email": "carla@despacho.mx", "password": "secreta123", "nombre": "Carla"},
        headers=_ip(3),
    )
    assert r.status_code == 200
    assert r.json() == {"ok": True, "requiere_confirmacion": True}
    (alta,) = http.gotrue("/signup")
    assert alta[2] == {
        "email": "carla@despacho.mx",
        "password": "secreta123",
        "data": {"full_name": "Carla"},
    }
    # Todavía no hay espacio: se crea al confirmar el correo.
    assert dk.containers.creados == []

    r = client.post(
        "/provision/otp-verify",
        json={"email": "carla@despacho.mx", "token": "654321", "tipo": "signup"},
        headers=_ip(3),
    )
    assert r.status_code == 200
    (verif,) = http.gotrue("/verify")
    assert verif[2]["type"] == "signup"
    assert len(dk.containers.creados) == 1


def test_registro_sin_confirmacion_abre_el_espacio_de_una_vez(client, http, dk):
    http.respuestas["/signup"] = Resp(
        200,
        {
            "access_token": "tok-dani",
            "refresh_token": "ref",
            "user": {"id": "user-dani@despacho.mx", "email": "dani@despacho.mx"},
        },
    )
    r = client.post(
        "/provision/signup",
        json={"email": "dani@despacho.mx", "password": "secreta123"},
        headers=_ip(4),
    )
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["requiere_confirmacion"] is False
    assert "/u/" in cuerpo["base_url"]
    assert len(dk.containers.creados) == 1


def test_registro_contrasena_corta_no_llega_a_gotrue(client, http):
    r = client.post(
        "/provision/signup",
        json={"email": "eva@despacho.mx", "password": "corta"},
        headers=_ip(5),
    )
    assert r.status_code == 400
    assert http.gotrue("/signup") == []


def test_registro_de_correo_existente_no_lo_revela(client, http):
    http.respuestas["/signup"] = Resp(
        422, {"error_code": "user_already_exists", "msg": "User already registered"}
    )
    r = client.post(
        "/provision/signup",
        json={"email": "fer@despacho.mx", "password": "secreta123"},
        headers=_ip(6),
    )
    assert r.status_code == 200
    assert r.json() == {"ok": True, "requiere_confirmacion": True}


def test_reenviar_confirmacion_no_revela_si_hay_registro(client, http):
    http.respuestas["/resend"] = Resp(400, {"error_code": "user_not_found"})
    r = client.post(
        "/provision/otp-send",
        json={"email": "gabo@despacho.mx", "tipo": "signup"},
        headers=_ip(7),
    )
    assert r.status_code == 200
    (reenvio,) = http.gotrue("/resend")
    assert reenvio[2] == {"type": "signup", "email": "gabo@despacho.mx"}


def test_reenviar_confirmacion_si_informa_el_limite(client, http):
    http.respuestas["/resend"] = Resp(429, {"error_code": "over_email_send_rate_limit"})
    r = client.post(
        "/provision/otp-send",
        json={"email": "gabo@despacho.mx", "tipo": "signup"},
        headers=_ip(8),
    )
    assert r.status_code == 429


def test_tipo_de_verificacion_invalido(client, http):
    r = client.post(
        "/provision/otp-verify",
        json={"email": "hugo@despacho.mx", "token": "123456", "tipo": "magiclink"},
        headers=_ip(9),
    )
    assert r.status_code == 400
    assert http.gotrue("/verify") == []


# ---------------------------------------------------------------------------
# Antiabuso
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("correo", ["x@mailinator.com", "y@alias.yopmail.com"])
def test_correo_desechable_no_puede_registrarse(client, http, correo):
    r = client.post(
        "/provision/signup",
        json={"email": correo, "password": "secreta123"},
        headers=_ip(10),
    )
    assert r.status_code == 400
    assert "temporales" in r.json()["detail"]
    r = client.post(
        "/provision/otp-send",
        json={"email": correo, "crear_cuenta": True},
        headers=_ip(11),
    )
    assert r.status_code == 400
    assert http.gotrue("/signup") == [] and http.gotrue("/otp") == []


def test_correo_desechable_si_puede_pedir_codigo_de_login(client, http):
    # El bloqueo es solo para registrar: el login no cambia.
    r = client.post(
        "/provision/otp-send", json={"email": "viejo@mailinator.com"}, headers=_ip(12)
    )
    assert r.status_code == 200


def test_limite_por_correo_aunque_cambie_de_ip(client, prov):
    correo = "ines@despacho.mx"
    for i in range(prov._RATE_MAX_CORREO):
        r = client.post(
            "/provision/otp-send",
            json={"email": correo, "crear_cuenta": True},
            headers=_ip(100 + i),
        )
        assert r.status_code == 200
    r = client.post(
        "/provision/otp-send",
        json={"email": correo.upper(), "crear_cuenta": True},
        headers=_ip(200),
    )
    assert r.status_code == 429
    # Otro correo no se ve afectado.
    r = client.post(
        "/provision/otp-send",
        json={"email": "otra@despacho.mx", "crear_cuenta": True},
        headers=_ip(201),
    )
    assert r.status_code == 200


def test_limite_por_ip_usa_la_ip_real_detras_de_traefik(client, prov):
    for i in range(prov._RATE_MAX):
        r = client.post(
            "/provision/otp-send", json={"email": f"u{i}@despacho.mx"}, headers=_ip(50)
        )
        assert r.status_code == 200
    r = client.post("/provision/otp-send", json={"email": "u99@despacho.mx"}, headers=_ip(50))
    assert r.status_code == 429
    # Otro cliente (otra IP en X-Forwarded-For) sigue entrando.
    r = client.post("/provision/otp-send", json={"email": "u98@despacho.mx"}, headers=_ip(51))
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Guarda de capacidad
# ---------------------------------------------------------------------------


def test_capacidad_llena_frena_espacios_nuevos(client, dk, alertas):
    for n in ("agente-aaa", "agente-bbb"):
        dk.containers.items[n] = FakeContenedor(n)
    r = client.post(
        "/provision/otp-verify",
        json={"email": "juan@despacho.mx", "token": "123456"},
        headers=_ip(60),
    )
    assert r.status_code == 503
    assert r.json()["motivo"] == "capacidad"
    assert "más espacio" in r.json()["detail"]
    assert dk.containers.creados == []
    # No deja volumen huérfano y avisa.
    assert dk.volumes.items == set()
    assert len(alertas) == 1


def test_capacidad_llena_no_frena_a_quien_ya_tiene_espacio(client, dk, prov, alertas):
    for n in ("agente-aaa", "agente-bbb"):
        dk.containers.items[n] = FakeContenedor(n)
    propio = _nombre_contenedor(prov, "karla@despacho.mx")
    dk.containers.items[propio] = FakeContenedor(propio, status="exited")
    r = client.post(
        "/provision/login-password",
        json={"email": "karla@despacho.mx", "password": "secreta123"},
        headers=_ip(61),
    )
    assert r.status_code == 200
    assert dk.containers.items[propio].arrancado is True
    assert dk.containers.creados == []
    assert alertas == []


def test_los_contenedores_sin_marca_no_cuentan(client, dk):
    # Solo cuentan los agentes creados por el provisioner (label todoconta.agente).
    dk.containers.items["traefik"] = FakeContenedor("traefik", labels={})
    dk.containers.items["agente-aaa"] = FakeContenedor("agente-aaa")
    r = client.post(
        "/provision/otp-verify",
        json={"email": "leo@despacho.mx", "token": "123456"},
        headers=_ip(62),
    )
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Lo que no cambia
# ---------------------------------------------------------------------------


def test_login_con_contrasena_sigue_igual(client, http, dk):
    r = client.post(
        "/provision/login-password",
        json={"email": "mar@despacho.mx", "password": "secreta123"},
        headers=_ip(70),
    )
    assert r.status_code == 200
    (token,) = http.gotrue("/token")
    assert token[3] == {"grant_type": "password"}
    assert len(dk.containers.creados) == 1


def test_sin_plan_sigue_en_403(client, http, dk):
    http.plan = "free"
    r = client.post(
        "/provision/otp-verify",
        json={"email": "nora@despacho.mx", "token": "123456"},
        headers=_ip(71),
    )
    assert r.status_code == 403
    assert dk.containers.creados == []


# ---------------------------------------------------------------------------
# Sin plan: el 403 trae la sesión para pagar desde el login de la web
# ---------------------------------------------------------------------------


def _jwt(exp):
    """JWT de prueba (firma falsa): al provisioner solo le importa `exp`."""
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    return f"{b64({'alg': 'HS256'})}.{b64({'sub': 'u', 'exp': exp})}.firma"


# Cada camino de login que pasa por la licencia: (ruta, cuerpo, correo).
_CAMINOS_LOGIN = [
    ("/provision/login-password", {"email": "pia@despacho.mx", "password": "secreta123"}, "pia@despacho.mx"),
    ("/provision/otp-verify", {"email": "pia@despacho.mx", "token": "123456"}, "pia@despacho.mx"),
    ("/provision/otp-verify", {"email": "pia@despacho.mx", "token": "123456", "tipo": "signup"}, "pia@despacho.mx"),
    ("/provision/con-token", {"access_token": "tok-pia@despacho.mx"}, "pia@despacho.mx"),
    ("/provision/oauth/callback", {"code": "pia", "verifier": "v" * 43}, "pia@gmail.com"),
]


@pytest.mark.parametrize("ruta, cuerpo, correo", _CAMINOS_LOGIN)
def test_sin_plan_devuelve_la_sesion_para_pagar(client, http, dk, ruta, cuerpo, correo):
    http.plan = "free"
    r = client.post(ruta, json=cuerpo, headers=_ip(90))
    assert r.status_code == 403
    datos = r.json()
    assert datos["motivo"] == "sin_plan"
    # Ya no manda a todoconta.com/planes (ahí solo hay "Empieza gratis").
    assert "todoconta.com/planes" not in datos["detail"]
    assert "Elige tu plan" in datos["detail"]
    assert datos["sesion_pago"] == {
        "access_token": f"tok-{correo}",
        "expires_at": None,  # el token de prueba no es JWT
        "email": correo,
    }
    assert r.headers["cache-control"] == "no-store"
    assert dk.containers.creados == []


def test_registro_sin_confirmacion_sin_plan_tambien_trae_la_sesion(client, http, dk):
    http.plan = "free"
    http.respuestas["/signup"] = Resp(
        200,
        {"access_token": "tok-rosa@despacho.mx", "user": {"id": "user-rosa", "email": "rosa@despacho.mx"}},
    )
    r = client.post(
        "/provision/signup",
        json={"email": "rosa@despacho.mx", "password": "secreta123"},
        headers=_ip(91),
    )
    assert r.status_code == 403
    assert r.json()["motivo"] == "sin_plan"
    assert r.json()["sesion_pago"]["access_token"] == "tok-rosa@despacho.mx"
    assert dk.containers.creados == []


def test_sin_plan_informa_cuando_vence_el_token(client, http):
    http.plan = "free"
    token = _jwt(1_900_000_000)
    http.respuestas["/token"] = Resp(
        200, {"access_token": token, "user": {"id": "user-sol", "email": "sol@despacho.mx"}}
    )
    r = client.post(
        "/provision/login-password",
        json={"email": "sol@despacho.mx", "password": "secreta123"},
        headers=_ip(92),
    )
    assert r.status_code == 403
    assert r.json()["sesion_pago"]["access_token"] == token
    assert r.json()["sesion_pago"]["expires_at"] == 1_900_000_000


def test_sin_plan_pasa_la_venta_de_la_licencia(client, http):
    http.plan = "free"
    promo = {"codigo": "black_friday_2026", "porcentaje": 50, "intervalo": "anual", "hasta": "2026-12-02T06:00:00Z"}
    http.licencia_extra = {
        "venta": {
            "planes_v3_activos": True,
            "planes_v3_desde": "2026-11-27",
            "precio_anterior_hasta": None,
            "promo": promo,
        }
    }
    r = client.post(
        "/provision/otp-verify",
        json={"email": "tere@despacho.mx", "token": "123456"},
        headers=_ip(93),
    )
    assert r.status_code == 403
    # Solo lo que la UI usa para cobrar.
    assert r.json()["venta"] == {"planes_v3_activos": True, "promo": promo}


def test_sin_plan_nunca_loguea_el_token(client, http, caplog):
    http.plan = "free"
    with caplog.at_level(logging.DEBUG):
        r = client.post(
            "/provision/otp-verify",
            json={"email": "uma@despacho.mx", "token": "123456"},
            headers=_ip(94),
        )
    assert r.status_code == 403
    assert "tok-uma@despacho.mx" not in caplog.text


def test_el_token_no_sale_en_el_repr_del_error(prov):
    e = prov._error_sin_plan({"access_token": "tok-secreto", "email": "a@b.mx"}, {})
    assert "tok-secreto" not in repr(e)
    assert "tok-secreto" not in str(e)


@pytest.mark.parametrize("status, esperado", [(401, 401), (500, 502)])
def test_otros_fallos_de_licencia_no_devuelven_la_sesion(client, http, dk, status, esperado):
    http.licencia_status = status
    r = client.post(
        "/provision/otp-verify",
        json={"email": "vero@despacho.mx", "token": "123456"},
        headers=_ip(95),
    )
    assert r.status_code == esperado
    assert "sesion_pago" not in r.json()
    assert "motivo" not in r.json()
    assert dk.containers.creados == []


def test_con_plan_no_cambia_el_login(client, http, dk):
    http.plan = "premium"
    r = client.post(
        "/provision/otp-verify",
        json={"email": "wen@despacho.mx", "token": "123456"},
        headers=_ip(96),
    )
    assert r.status_code == 200
    assert "sesion_pago" not in r.json()
    assert len(dk.containers.creados) == 1


@pytest.mark.parametrize("token", ["no-es-jwt", "a.b", "a.!!!.c", _jwt("mañana")])
def test_expira_jwt_tolera_tokens_raros(prov, token):
    assert prov._expira_jwt(token) is None


# ---------------------------------------------------------------------------
# Acceso con Google en la web (PKCE)
# ---------------------------------------------------------------------------


def _params_de(url):
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


def test_google_start_arma_la_url_con_pkce_y_redirect_fijo(client, prov):
    r = client.post("/provision/oauth/start", json={"provider": "google"}, headers=_ip(80))
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["url"].startswith(f"{GOTRUE}/auth/v1/authorize?")
    params = _params_de(cuerpo["url"])
    esperado = (
        base64.urlsafe_b64encode(hashlib.sha256(cuerpo["verifier"].encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    assert params == {
        "provider": "google",
        "redirect_to": "https://app.todoconta.com/acceso/google",
        "code_challenge": esperado,
        "code_challenge_method": "s256",
    }
    assert len(cuerpo["verifier"]) >= 43


def test_google_start_ignora_el_redirect_del_cliente(client, prov, monkeypatch):
    monkeypatch.setattr(prov, "OAUTH_REDIRECT_WEB", "https://preview.todoconta.com/acceso/google")
    r = client.post(
        "/provision/oauth/start",
        json={"provider": "google", "redirect_to": "https://evil.example/robar"},
        headers=_ip(81),
    )
    assert r.status_code == 200
    params = _params_de(r.json()["url"])
    assert params["redirect_to"] == "https://preview.todoconta.com/acceso/google"
    assert "evil" not in r.json()["url"]


def test_google_start_solo_acepta_google(client):
    r = client.post("/provision/oauth/start", json={"provider": "github"}, headers=_ip(82))
    assert r.status_code == 400
    assert "Google" in r.json()["detail"]


def test_google_start_cada_verifier_es_nuevo(client):
    a = client.post("/provision/oauth/start", json={}, headers=_ip(83)).json()["verifier"]
    b = client.post("/provision/oauth/start", json={}, headers=_ip(84)).json()["verifier"]
    assert a != b


def test_google_callback_canjea_y_abre_el_espacio(client, http, dk, prov):
    r = client.post(
        "/provision/oauth/callback",
        json={"code": "olga", "verifier": "v" * 43},
        headers=_ip(85),
    )
    assert r.status_code == 200
    cuerpo = r.json()
    assert "/u/" in cuerpo["base_url"]
    assert cuerpo["session"]["email"] == "olga@gmail.com"
    (canje,) = http.gotrue("/token")
    assert canje[2] == {"auth_code": "olga", "code_verifier": "v" * 43}
    assert canje[3] == {"grant_type": "pkce"}
    # Pasa por la licencia (ahí arranca la prueba) y crea su contenedor.
    assert any(c[0] == "GET" and c[1] == LICENCIA for c in http.llamadas)
    assert dk.containers.creados == [_nombre_contenedor(prov, "olga@gmail.com")]


def test_google_callback_sin_verifier_no_llega_a_gotrue(client, http):
    r = client.post(
        "/provision/oauth/callback", json={"code": "pepe", "verifier": "  "}, headers=_ip(86)
    )
    assert r.status_code == 400
    assert "expiró" in r.json()["detail"]
    assert http.gotrue("/token") == []


@pytest.mark.parametrize(
    "respuesta, estado, mensaje",
    [
        (Resp(404, {"error_code": "flow_state_not_found"}), 404, "El acceso con Google expiró"),
        (Resp(400, {"error_code": "flow_state_expired"}), 400, "El acceso con Google expiró"),
        (Resp(400, {"error_code": "bad_code_verifier"}), 400, "No pudimos completar el acceso con Google"),
        (Resp(400, {"error_code": "provider_disabled"}), 400, "no está disponible"),
        # El formato OAuth de /token: nunca debe decir "Correo o contraseña".
        (Resp(400, {"error": "invalid_grant", "error_description": "x"}), 400, "No pudimos completar el acceso con Google"),
        (Resp(422, {"error_code": "algo_nuevo"}), 422, "No pudimos completar el acceso con Google"),
    ],
)
def test_google_callback_traduce_errores(client, http, dk, respuesta, estado, mensaje):
    http.respuestas["/token"] = respuesta
    r = client.post(
        "/provision/oauth/callback", json={"code": "quique", "verifier": "v" * 43}, headers=_ip(87)
    )
    assert r.status_code == estado
    assert mensaje in r.json()["detail"]
    assert dk.containers.creados == []


def test_google_callback_informa_el_limite_de_gotrue(client, http):
    http.respuestas["/token"] = Resp(429, {"error_code": "over_request_rate_limit"})
    r = client.post(
        "/provision/oauth/callback", json={"code": "rita", "verifier": "v" * 43}, headers=_ip(88)
    )
    assert r.status_code == 429


def test_google_callback_capacidad_llena_frena_espacio_nuevo(client, dk, alertas):
    for n in ("agente-aaa", "agente-bbb"):
        dk.containers.items[n] = FakeContenedor(n)
    r = client.post(
        "/provision/oauth/callback", json={"code": "susy", "verifier": "v" * 43}, headers=_ip(89)
    )
    assert r.status_code == 503
    assert r.json()["motivo"] == "capacidad"
    assert dk.containers.creados == []
    assert len(alertas) == 1


def test_google_callback_cuenta_vinculada_entra_a_su_espacio(client, dk, prov, alertas):
    # Una cuenta creada antes por código o contraseña que ahora entra con Google:
    # Supabase vincula la identidad al mismo usuario, así que es el mismo
    # user_id y el mismo contenedor, aunque la capacidad esté llena.
    for n in ("agente-aaa", "agente-bbb"):
        dk.containers.items[n] = FakeContenedor(n)
    propio = _nombre_contenedor(prov, "tere@gmail.com")
    dk.containers.items[propio] = FakeContenedor(propio, status="exited")
    r = client.post(
        "/provision/oauth/callback", json={"code": "tere", "verifier": "v" * 43}, headers=_ip(90)
    )
    assert r.status_code == 200
    assert dk.containers.items[propio].arrancado is True
    assert dk.containers.creados == []
    assert alertas == []


def test_google_sin_plan_sigue_en_403(client, http, dk):
    http.plan = "free"
    r = client.post(
        "/provision/oauth/callback", json={"code": "ulises", "verifier": "v" * 43}, headers=_ip(91)
    )
    assert r.status_code == 403
    assert dk.containers.creados == []


def test_google_tiene_limite_por_ip(client, prov):
    for i in range(prov._RATE_MAX):
        r = client.post("/provision/oauth/start", json={}, headers=_ip(92))
        assert r.status_code == 200
    r = client.post("/provision/oauth/start", json={}, headers=_ip(92))
    assert r.status_code == 429
    r = client.post(
        "/provision/oauth/callback", json={"code": "vale", "verifier": "v" * 43}, headers=_ip(92)
    )
    assert r.status_code == 429



# ---------------------------------------------------------------------------
# Cuentas que pagan: el tope no las frena
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("plan", ["premium", "founder"])
def test_capacidad_llena_no_frena_a_quien_paga(client, dk, http, alertas, plan):
    for n in ("agente-aaa", "agente-bbb"):
        dk.containers.items[n] = FakeContenedor(n)
    http.plan = plan
    r = client.post(
        "/provision/otp-verify",
        json={"email": f"pago-{plan}@despacho.mx", "token": "123456"},
        headers=_ip(70),
    )
    assert r.status_code == 200
    assert len(dk.containers.creados) == 1
    # No es una cuenta en espera: no se avisa de capacidad llena.
    assert alertas == []


def test_capacidad_llena_sigue_frenando_la_prueba(client, dk, http, alertas):
    for n in ("agente-aaa", "agente-bbb"):
        dk.containers.items[n] = FakeContenedor(n)
    http.plan = "trial"
    r = client.post(
        "/provision/otp-verify",
        json={"email": "prueba@despacho.mx", "token": "123456"},
        headers=_ip(71),
    )
    assert r.status_code == 503
    assert r.json()["motivo"] == "capacidad"


# ---------------------------------------------------------------------------
# Limpieza: detener espacios de cuentas sin plan
# ---------------------------------------------------------------------------


def test_revisar_detiene_solo_cuentas_sin_plan(prov, dk, http):
    casos = {
        "agente-vencida": {"authenticated": True, "plan": "free"},
        "agente-sin-sesion": {"authenticated": False},
        "agente-paga": {"authenticated": True, "plan": "premium"},
        "agente-prueba": {"authenticated": True, "plan": "trial"},
        "agente-equipo": {"authenticated": True, "plan": "free", "premium_features_unlocked": True},
        # No pudo refrescar contra todoconta-apps: no se sabe, no se toca.
        "agente-offline": {"authenticated": True, "plan": "free", "stale": True, "offline": True},
    }
    for nombre, lic in casos.items():
        dk.containers.items[nombre] = FakeContenedor(nombre)
        http.licencias_agente[nombre] = lic
    # Un agente que no contesta tampoco se toca.
    dk.containers.items["agente-mudo"] = FakeContenedor("agente-mudo")

    detenidos = prov.revisar_agentes()

    assert sorted(detenidos) == ["agente-sin-sesion", "agente-vencida"]
    for nombre, cont in dk.containers.items.items():
        assert cont.detenido is (nombre in detenidos), nombre


def test_revisar_respeta_piloto_recien_arrancados_y_ajenos(prov, dk, http):
    sin_plan = {"authenticated": True, "plan": "free"}
    dk.containers.items["agente-piloto"] = FakeContenedor("agente-piloto")
    # Recién creado: todavía no recibe la sesión (adopt-session).
    dk.containers.items["agente-nuevo"] = FakeContenedor(
        "agente-nuevo", arranco="2999-01-01T00:00:00.0Z"
    )
    dk.containers.items["traefik"] = FakeContenedor("traefik", labels={})
    dk.containers.items["agente-parado"] = FakeContenedor("agente-parado", status="exited")
    for nombre in dk.containers.items:
        http.licencias_agente[nombre] = sin_plan

    assert prov.revisar_agentes() == []
    assert not any(c.detenido for c in dk.containers.items.values())


def test_revisar_no_hace_nada_sin_exigir_licencia(prov, dk, http, monkeypatch):
    monkeypatch.setattr(prov, "EXIGIR_LICENCIA", False)
    dk.containers.items["agente-vencida"] = FakeContenedor("agente-vencida")
    http.licencias_agente["agente-vencida"] = {"authenticated": True, "plan": "free"}
    assert prov.revisar_agentes() == []


def test_detenido_por_la_limpieza_vuelve_a_entrar_al_pagar(prov, client, dk, http, alertas):
    # Tope lleno + su espacio detenido por la limpieza: al volver con plan entra.
    for n in ("agente-aaa", "agente-bbb"):
        dk.containers.items[n] = FakeContenedor(n)
    propio = _nombre_contenedor(prov, "regresa@despacho.mx")
    dk.containers.items[propio] = FakeContenedor(propio, status="exited")
    http.plan = "premium"
    r = client.post(
        "/provision/login-password",
        json={"email": "regresa@despacho.mx", "password": "secreta123"},
        headers=_ip(72),
    )
    assert r.status_code == 200
    assert dk.containers.items[propio].arrancado is True
    assert dk.containers.creados == []


# ---------------------------------------------------------------------------
# Freno por memoria disponible del host
# ---------------------------------------------------------------------------


@pytest.fixture
def meminfo(prov, tmp_path, monkeypatch):
    """Escribe un /proc/meminfo falso con MemAvailable en MB."""
    ruta = tmp_path / "meminfo"
    monkeypatch.setattr(prov, "MEMINFO_PATH", ruta)
    monkeypatch.setattr(prov, "MIN_MEMORIA_LIBRE_MB", 1536)

    def poner(mb: int) -> None:
        ruta.write_text(
            f"MemTotal:        8000000 kB\nMemFree:          100000 kB\nMemAvailable:   {mb * 1024} kB\n"
        )

    return poner


def test_poca_memoria_frena_espacios_nuevos(client, dk, alertas, meminfo):
    meminfo(1000)
    r = client.post(
        "/provision/otp-verify",
        json={"email": "poca@despacho.mx", "token": "123456"},
        headers=_ip(80),
    )
    assert r.status_code == 503
    assert r.json()["motivo"] == "capacidad"
    assert dk.containers.creados == []
    assert len(alertas) == 1 and "memoria" in alertas[0]


def test_con_memoria_entran_aunque_haya_muchos_espacios(client, dk, alertas, meminfo, prov, monkeypatch):
    # El conteo ya no es el freno principal: sin techo, solo cuenta la memoria.
    monkeypatch.setattr(prov, "MAX_AGENTES", 0)
    for n in range(30):
        dk.containers.items[f"agente-{n}"] = FakeContenedor(f"agente-{n}")
    meminfo(3000)
    r = client.post(
        "/provision/otp-verify",
        json={"email": "holgada@despacho.mx", "token": "123456"},
        headers=_ip(81),
    )
    assert r.status_code == 200
    assert len(dk.containers.creados) == 1
    assert alertas == []


def test_poca_memoria_no_frena_a_quien_paga(client, dk, http, alertas, meminfo):
    meminfo(500)
    http.plan = "premium"
    r = client.post(
        "/provision/otp-verify",
        json={"email": "paga-poca@despacho.mx", "token": "123456"},
        headers=_ip(82),
    )
    assert r.status_code == 200
    assert len(dk.containers.creados) == 1
    assert alertas == []


def test_meminfo_ilegible_no_frena(prov, dk, monkeypatch, tmp_path):
    ruta = tmp_path / "meminfo"
    ruta.write_text("basura\n")
    monkeypatch.setattr(prov, "MEMINFO_PATH", ruta)
    assert prov._memoria_disponible_mb() is None
    assert prov._motivo_sin_lugar(dk) is None


# ---------------------------------------------------------------------------
# Acceso web por capacidades.web (fundadores solo escritorio)
# ---------------------------------------------------------------------------


def test_fundador_sin_web_recibe_aviso_de_escritorio(client, dk, http):
    http.plan = "founder"
    http.licencia_extra = {"is_founder": True, "capacidades": {"web": False}}
    r = client.post(
        "/provision/otp-verify",
        json={"email": "fundador@despacho.mx", "token": "123456"},
        headers=_ip(83),
    )
    assert r.status_code == 403
    cuerpo = r.json()
    assert cuerpo["motivo"] == "sin_plan"
    assert "escritorio" in cuerpo["detail"]
    # Puede elegir un plan desde el login, igual que una prueba vencida.
    assert cuerpo["sesion_pago"]["access_token"]
    assert dk.containers.creados == []


def test_excepcion_web_abre_aunque_el_plan_no_la_traiga(client, dk, http):
    # plan_overrides.capacidades.web = true (desde el CRM) ya viene resuelto.
    http.plan = "founder"
    http.licencia_extra = {"is_founder": True, "capacidades": {"web": True}}
    r = client.post(
        "/provision/otp-verify",
        json={"email": "daniel@despacho.mx", "token": "123456"},
        headers=_ip(84),
    )
    assert r.status_code == 200


def test_licencia_sin_capacidades_usa_la_regla_de_antes(prov):
    assert prov._plan_da_acceso({"plan": "founder", "is_founder": True}) is True
    assert prov._plan_da_acceso({"plan": "free"}) is False
    assert prov._plan_da_acceso({"plan": "free", "capacidades": {"exportar": True}}) is False
    assert prov._plan_da_acceso({"plan": "trial", "capacidades": {"web": "si"}}) is True


def test_revisar_detiene_fundador_sin_web(prov, dk, http):
    casos = {
        "agente-fundador": {"authenticated": True, "plan": "founder", "is_founder": True,
                            "capacidades": {"web": False}},
        "agente-fundador-ia": {"authenticated": True, "plan": "founder", "is_founder": True,
                               "capacidades": {"web": True}},
    }
    for nombre, lic in casos.items():
        dk.containers.items[nombre] = FakeContenedor(nombre)
        http.licencias_agente[nombre] = lic
    assert prov.revisar_agentes() == ["agente-fundador"]
