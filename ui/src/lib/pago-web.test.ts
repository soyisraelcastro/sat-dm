// Pruebas del pago desde el login web (403 "sin_plan"). pnpm test.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  PagoError,
  errorDePago,
  pagoDeRespuesta,
  precioConPromo,
  promoVigente,
  sesionVigente,
  suscribirDesdeLogin,
  transferenciaDesdeLogin,
  type SesionPago,
} from './pago-web.ts';

const AHORA = Date.parse('2026-12-01T18:00:00Z');
const SESION: SesionPago = { access_token: 'jwt-de-prueba', expires_at: null, email: 'ana@despacho.mx' };

test('pagoDeRespuesta lee la sesión y la venta del 403', () => {
  const pago = pagoDeRespuesta({
    detail: 'Tu prueba terminó',
    motivo: 'sin_plan',
    sesion_pago: { access_token: 'abc', expires_at: 1_900_000_000, email: 'ana@despacho.mx' },
    venta: {
      planes_v3_activos: true,
      promo: { codigo: 'black_friday_2026', porcentaje: 50, intervalo: 'anual', hasta: '2026-12-02T06:00:00Z' },
    },
  });
  assert.deepEqual(pago, {
    sesion: { access_token: 'abc', expires_at: 1_900_000_000, email: 'ana@despacho.mx' },
    venta: {
      planes_v3_activos: true,
      promo: { codigo: 'black_friday_2026', porcentaje: 50, intervalo: 'anual', hasta: '2026-12-02T06:00:00Z' },
    },
  });
});

test('pagoDeRespuesta sin sesión (provisioner viejo) da null', () => {
  assert.equal(pagoDeRespuesta({ detail: 'x', motivo: 'sin_plan' }), null);
  assert.equal(pagoDeRespuesta({ sesion_pago: { access_token: '' } }), null);
  assert.equal(pagoDeRespuesta(null), null);
  assert.equal(pagoDeRespuesta('texto'), null);
});

test('pagoDeRespuesta tolera campos faltantes o raros', () => {
  const pago = pagoDeRespuesta({
    sesion_pago: { access_token: 'abc', expires_at: 'mañana' },
    venta: { promo: { porcentaje: 150, hasta: '2026-12-02' } },
  });
  assert.deepEqual(pago, { sesion: { access_token: 'abc', expires_at: null, email: null }, venta: {} });
});

test('sesionVigente respeta el margen de un minuto', () => {
  const ahoraS = AHORA / 1000;
  assert.equal(sesionVigente({ ...SESION, expires_at: ahoraS + 3600 }, AHORA), true);
  assert.equal(sesionVigente({ ...SESION, expires_at: ahoraS + 30 }, AHORA), false);
  assert.equal(sesionVigente({ ...SESION, expires_at: ahoraS - 10 }, AHORA), false);
  // Sin vencimiento conocido se intenta (el servidor dirá 401 si ya no sirve).
  assert.equal(sesionVigente(SESION, AHORA), true);
});

test('promoVigente solo hasta su fecha', () => {
  const promo = { codigo: 'bf', porcentaje: 50, intervalo: 'anual' as const, hasta: '2026-12-02T06:00:00Z' };
  assert.equal(promoVigente({ promo }, AHORA), promo);
  assert.equal(promoVigente({ promo }, Date.parse('2026-12-03T00:00:00Z')), null);
  assert.equal(promoVigente({}, AHORA), null);
});

test('precioConPromo redondea como /suscripcion', () => {
  assert.equal(precioConPromo(6990, 50), 3495);
  assert.equal(precioConPromo(3490, null), 3490);
  assert.equal(precioConPromo(14990, 0), 14990);
});

test('errorDePago: 401 pide volver a entrar; si no, el texto del servidor', () => {
  const vencida = errorDePago(401, { error: 'Bearer token inválido o ausente' });
  assert.equal(vencida.sesionVencida, true);
  assert.match(vencida.message, /Vuelve a entrar/);
  const ocupada = errorDePago(409, { error: 'Ya tienes una suscripción activa.', codigo: 'ya_suscrito' });
  assert.equal(ocupada.sesionVencida, false);
  assert.equal(ocupada.message, 'Ya tienes una suscripción activa.');
  assert.match(errorDePago(500, null).message, /No pudimos iniciar el pago/);
  assert.match(errorDePago(0, null).message, /internet/);
});

/** Reemplaza fetch y registra la llamada. */
function conFetch(status: number, body: unknown) {
  const llamadas: { url: string; init: RequestInit }[] = [];
  const original = globalThis.fetch;
  globalThis.fetch = (async (url: string, init: RequestInit) => {
    llamadas.push({ url, init });
    return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  }) as typeof fetch;
  return { llamadas, restaurar: () => (globalThis.fetch = original) };
}

test('suscribirDesdeLogin manda el Bearer y el plan, y devuelve la URL de Stripe', async () => {
  const f = conFetch(200, { url: 'https://checkout.stripe.com/c/pay/cs_test', session_id: 'cs_test' });
  try {
    const url = await suscribirDesdeLogin(SESION, 'pro', 'mensual');
    assert.equal(url, 'https://checkout.stripe.com/c/pay/cs_test');
    assert.equal(f.llamadas.length, 1);
    const { url: ruta, init } = f.llamadas[0];
    assert.equal(ruta, '/api/desktop/subscribe');
    assert.equal(init.method, 'POST');
    assert.equal((init.headers as Record<string, string>).Authorization, 'Bearer jwt-de-prueba');
    assert.equal(init.credentials, 'omit');
    assert.deepEqual(JSON.parse(String(init.body)), { plan: 'pro', intervalo: 'mensual' });
  } finally {
    f.restaurar();
  }
});

test('suscribirDesdeLogin con 401 avisa que la sesión venció', async () => {
  const f = conFetch(401, { error: 'Bearer token inválido o ausente' });
  try {
    await assert.rejects(suscribirDesdeLogin(SESION, 'esencial', 'anual'), (e: unknown) => {
      assert.ok(e instanceof PagoError);
      assert.equal(e.sesionVencida, true);
      return true;
    });
  } finally {
    f.restaurar();
  }
});

test('con el token vencido no se llama al servidor', async () => {
  const f = conFetch(200, { url: 'x' });
  try {
    await assert.rejects(suscribirDesdeLogin({ ...SESION, expires_at: 1 }, 'pro', 'anual'), PagoError);
    assert.equal(f.llamadas.length, 0);
  } finally {
    f.restaurar();
  }
});

test('transferenciaDesdeLogin pide el plan (solo anual) y devuelve los datos', async () => {
  const datos = {
    ok: true,
    amount_mxn: 3495,
    promo: false,
    plan: 'pro',
    banco: { banco: 'Banco', clabe: '012345678901234567', beneficiario: 'TodoConta', referencia: 'REF' },
  };
  const f = conFetch(200, datos);
  try {
    const r = await transferenciaDesdeLogin(SESION, 'pro');
    assert.deepEqual(r, datos);
    assert.equal(f.llamadas[0].url, '/api/desktop/transfer-intent');
    assert.deepEqual(JSON.parse(String(f.llamadas[0].init.body)), { plan: 'pro' });
  } finally {
    f.restaurar();
  }
});
