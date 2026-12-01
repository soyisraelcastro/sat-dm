// ---------------------------------------------------------------------------
// Pagar desde el login de la versión web cuando la prueba ya terminó.
//
// El checkout de /suscripcion vive detrás del agente del usuario, y el agente
// no se enciende sin plan: el provisioner responde 403 `motivo: "sin_plan"` y,
// para no dejar a la persona en un callejón, manda SU propia sesión de
// Supabase (`sesion_pago`) y lo que hace falta de la venta (promo). Con ese
// Bearer el login paga directo contra todoconta-apps:
//
//   - POST /api/desktop/subscribe        → URL de Stripe Checkout.
//   - POST /api/desktop/transfer-intent  → datos para transferir (solo anual).
//
// Las rutas van relativas: en app.todoconta.com el rewrite `/api/*` de
// ui/vercel.json las lleva a api.todoconta.com (mismo origen, sin tocar la CSP
// ni el CORS; sirve igual en las previews). Stripe regresa a
// app.todoconta.com/pago/{listo,cancelado}: las fija el servidor, no el
// cliente (lib/stripe/urls-regreso.ts en todoconta-apps). Al volver, la persona
// entra normal y el webhook ya le dio el plan.
//
// Sin React ni DOM salvo `fetch` y sessionStorage (pruebas: pnpm test).
// ---------------------------------------------------------------------------

import type {
  IntervaloPlan,
  PlanV3Venta,
  SubscribePlanResponse,
  TransferIntentResponse,
} from './api-client.ts';

/** Sesión de Supabase del usuario, solo para cobrar (no abre el agente). */
export interface SesionPago {
  access_token: string;
  /** Vencimiento del token (epoch en segundos) o null si no se supo. */
  expires_at: number | null;
  email: string | null;
}

export interface PromoVenta {
  codigo: string;
  porcentaje: number;
  intervalo: 'anual';
  /** Fin de la promo (ISO). */
  hasta: string;
}

export interface VentaLogin {
  planes_v3_activos?: boolean;
  promo?: PromoVenta;
}

/** Lo que el login necesita para cobrar sin agente. */
export interface PagoLogin {
  sesion: SesionPago;
  venta: VentaLogin;
}

/** Margen antes del vencimiento: un token a punto de vencer ya no sirve para pagar. */
const MARGEN_VENCIMIENTO_S = 60;

/** Lee `sesion_pago` y `venta` del cuerpo del 403 "sin_plan". Null si no vienen. */
export function pagoDeRespuesta(data: unknown): PagoLogin | null {
  if (!data || typeof data !== 'object') return null;
  const d = data as Record<string, unknown>;
  const s = d.sesion_pago as Record<string, unknown> | undefined;
  if (!s || typeof s !== 'object') return null;
  if (typeof s.access_token !== 'string' || !s.access_token) return null;
  const sesion: SesionPago = {
    access_token: s.access_token,
    expires_at: typeof s.expires_at === 'number' ? s.expires_at : null,
    email: typeof s.email === 'string' ? s.email : null,
  };
  const venta: VentaLogin = {};
  const v = d.venta as Record<string, unknown> | undefined;
  if (v && typeof v === 'object') {
    if (typeof v.planes_v3_activos === 'boolean') venta.planes_v3_activos = v.planes_v3_activos;
    const p = v.promo as Record<string, unknown> | undefined;
    if (
      p &&
      typeof p === 'object' &&
      typeof p.porcentaje === 'number' &&
      p.porcentaje > 0 &&
      p.porcentaje < 100 &&
      typeof p.hasta === 'string'
    ) {
      venta.promo = {
        codigo: typeof p.codigo === 'string' ? p.codigo : '',
        porcentaje: p.porcentaje,
        intervalo: 'anual',
        hasta: p.hasta,
      };
    }
  }
  return { sesion, venta };
}

/** True si el token todavía sirve para pagar (sin vencimiento conocido, se intenta). */
export function sesionVigente(s: SesionPago, ahoraMs: number = Date.now()): boolean {
  if (s.expires_at === null) return true;
  return s.expires_at - MARGEN_VENCIMIENTO_S > ahoraMs / 1000;
}

/** La promo vigente (p. ej. Black Friday) o null si ya pasó o no hay. */
export function promoVigente(venta: VentaLogin, ahoraMs: number = Date.now()): PromoVenta | null {
  const p = venta.promo;
  if (!p) return null;
  const hasta = Date.parse(p.hasta);
  if (Number.isNaN(hasta) || hasta <= ahoraMs) return null;
  return p;
}

/** Lo que se enseña con la promo. El cobro real lo decide el servidor. */
export function precioConPromo(monto: number, porcentaje: number | null | undefined): number {
  if (!porcentaje) return monto;
  return Math.round(monto * (1 - porcentaje / 100));
}

/** Error al cobrar desde el login. `sesionVencida`: hay que volver a entrar. */
export class PagoError extends Error {
  readonly status: number;
  readonly sesionVencida: boolean;

  constructor(status: number, message: string, sesionVencida = false) {
    super(message);
    this.name = 'PagoError';
    this.status = status;
    this.sesionVencida = sesionVencida;
  }
}

const MENSAJE_SESION_VENCIDA =
  'Tu sesión para pagar expiró. Vuelve a entrar y te mostramos los planes otra vez.';

/** Mensaje para la persona a partir de la respuesta de todoconta-apps. */
export function errorDePago(status: number, data: unknown): PagoError {
  if (status === 401) return new PagoError(401, MENSAJE_SESION_VENCIDA, true);
  const d = (data && typeof data === 'object' ? data : {}) as Record<string, unknown>;
  const texto = typeof d.error === 'string' && d.error.trim() ? d.error.trim() : null;
  if (texto) return new PagoError(status, texto);
  if (status === 0) return new PagoError(0, 'No pudimos conectar. Revisa tu internet e intenta de nuevo.');
  return new PagoError(status, 'No pudimos iniciar el pago. Intenta de nuevo en un momento.');
}

/** Base de los servicios. Vacía = mismo origen (rewrite de Vercel). En dev: NEXT_PUBLIC_SERVICIOS_URL. */
function baseServicios(): string {
  return (process.env.NEXT_PUBLIC_SERVICIOS_URL ?? '').replace(/\/+$/, '');
}

async function postServicios<T>(ruta: string, sesion: SesionPago, body: unknown): Promise<T> {
  if (!sesionVigente(sesion)) throw new PagoError(401, MENSAJE_SESION_VENCIDA, true);
  let res: Response;
  try {
    res = await fetch(`${baseServicios()}${ruta}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${sesion.access_token}`,
      },
      body: JSON.stringify(body),
      // Nada de cookies del dominio: la auth va solo en el Bearer.
      credentials: 'omit',
      cache: 'no-store',
    });
  } catch {
    throw errorDePago(0, null);
  }
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    // sin cuerpo JSON
  }
  if (!res.ok) throw errorDePago(res.status, data);
  return data as T;
}

/** Checkout de Stripe del plan elegido. Devuelve la URL a la que hay que ir. */
export async function suscribirDesdeLogin(
  sesion: SesionPago,
  plan: PlanV3Venta,
  intervalo: IntervaloPlan,
): Promise<string> {
  const r = await postServicios<SubscribePlanResponse>('/api/desktop/subscribe', sesion, {
    plan,
    intervalo,
  });
  if (!r?.url) {
    throw new PagoError(200, r?.message ?? 'No recibimos el enlace de pago. Intenta de nuevo.');
  }
  return r.url;
}

/** Solicitud de pago por transferencia (solo anual) con los datos bancarios. */
export function transferenciaDesdeLogin(
  sesion: SesionPago,
  plan: PlanV3Venta,
): Promise<TransferIntentResponse> {
  return postServicios<TransferIntentResponse>('/api/desktop/transfer-intent', sesion, { plan });
}

// ---------------------------------------------------------------------------
// Marca de "este pago salió del login": la vuelta de Stripe (/pago/listo y
// /pago/cancelado) llega a esta misma pestaña y, con la marca, invita a entrar
// de nuevo en lugar de hablar de la app de escritorio.
// ---------------------------------------------------------------------------

const MARCA_PAGO_LOGIN = 'todoconta.pago.desde-login';

export function marcarPagoDesdeLogin(): void {
  try {
    window.sessionStorage.setItem(MARCA_PAGO_LOGIN, '1');
  } catch {
    // sessionStorage bloqueado: la vuelta muestra la versión general.
  }
}

/** True si el pago se inició desde el login web en esta pestaña. */
export function pagoVinoDelLogin(): boolean {
  try {
    return window.sessionStorage.getItem(MARCA_PAGO_LOGIN) === '1';
  } catch {
    return false;
  }
}

/** Borra la marca al volver a entrar (la pestaña sigue su vida normal). */
export function olvidarPagoDesdeLogin(): void {
  try {
    window.sessionStorage.removeItem(MARCA_PAGO_LOGIN);
  } catch {
    // nada que borrar
  }
}
