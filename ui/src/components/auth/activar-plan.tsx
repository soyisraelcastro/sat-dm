'use client';

import { useState } from 'react';
import { toast } from 'sonner';

import type { IntervaloPlan, PlanV3Venta, TransferIntentResponse } from '@/lib/api-client';
import { formatPesosEnteros } from '@/lib/formatting';
import {
  PagoError,
  marcarPagoDesdeLogin,
  precioConPromo,
  promoVigente,
  suscribirDesdeLogin,
  transferenciaDesdeLogin,
  type PagoLogin,
} from '@/lib/pago-web';
import {
  CATALOGO_V3,
  empresasTexto,
  planDelCatalogo,
  precioDe,
  sufijoIntervalo,
  usuariosTexto,
} from '@/lib/planes-v3';
import { cn } from '@/lib/utils';
import { BrandMark } from '@/components/layout/brand-mark';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/ui/icon';
import { DatosTransferencia, EstadoBadge, SelectorIntervalo } from '@/components/suscripcion/piezas';

// ---------------------------------------------------------------------------
// "Activa tu plan" en el login de la versión web (403 "sin_plan").
//
// Quien terminó su prueba no puede entrar a /suscripcion: esa pantalla vive
// detrás del agente y el agente no se enciende sin plan. Aquí se elige plan e
// intervalo (mismo catálogo de /suscripcion, lib/planes-v3.ts) y se paga con la
// sesión que mandó el provisioner: tarjeta → Stripe Checkout en esta pestaña;
// transferencia (solo anual) → datos bancarios aquí mismo. Al volver de Stripe
// la persona entra normal: el webhook ya le dio el plan. Solo web; la desktop
// paga desde /suscripcion con su agente local.
// ---------------------------------------------------------------------------

/** Descarga de la app de escritorio (la página resuelve el sistema operativo). */
const URL_DESCARGAR = 'https://todoconta.com/descargar';

/** Lo que tenían en la prueba (mismo criterio que /suscripcion). */
const PLAN_DE_LA_PRUEBA: PlanV3Venta = 'pro';

export function ActivarPlan({
  pago,
  onVolver,
  conMarca = true,
}: {
  pago: PagoLogin;
  onVolver: () => void;
  /** El logo arriba; /acceso/google ya trae el suyo. */
  conMarca?: boolean;
}) {
  const promo = promoVigente(pago.venta);
  const [intervalo, setIntervalo] = useState<IntervaloPlan>('anual');
  const [elegido, setElegido] = useState<PlanV3Venta>(PLAN_DE_LA_PRUEBA);
  const [cargando, setCargando] = useState<'tarjeta' | 'transferencia' | null>(null);
  const [transfer, setTransfer] = useState<TransferIntentResponse | null>(null);
  const [error, setError] = useState<{ mensaje: string; vencida: boolean } | null>(null);

  const plan = planDelCatalogo(elegido) ?? CATALOGO_V3[0];
  const pctPromo = promo && intervalo === 'anual' ? promo.porcentaje : null;
  const total = precioConPromo(precioDe(plan, intervalo), pctPromo);

  function fallo(e: unknown) {
    if (e instanceof PagoError) setError({ mensaje: e.message, vencida: e.sesionVencida });
    else setError({ mensaje: 'No pudimos iniciar el pago. Intenta de nuevo en un momento.', vencida: false });
  }

  function cambiarIntervalo(i: IntervaloPlan) {
    setIntervalo(i);
    setError(null);
    // La transferencia es solo anual: en mensual se esconden sus datos.
    if (i === 'mensual') setTransfer(null);
  }

  function elegir(p: PlanV3Venta) {
    setElegido(p);
    setError(null);
    // El monto cambió: los datos de la transferencia se vuelven a pedir.
    setTransfer(null);
  }

  async function pagarConTarjeta() {
    if (cargando) return;
    setError(null);
    setCargando('tarjeta');
    try {
      const url = await suscribirDesdeLogin(pago.sesion, plan.codigo, intervalo);
      marcarPagoDesdeLogin();
      // Misma pestaña: Stripe regresa a /pago/listo o /pago/cancelado.
      window.location.assign(url);
    } catch (e) {
      fallo(e);
      setCargando(null);
    }
  }

  async function pedirTransferencia() {
    if (cargando || intervalo !== 'anual') return;
    setError(null);
    setCargando('transferencia');
    try {
      setTransfer(await transferenciaDesdeLogin(pago.sesion, plan.codigo));
    } catch (e) {
      fallo(e);
    } finally {
      setCargando(null);
    }
  }

  async function copiar(texto: string, etiqueta: string) {
    try {
      await navigator.clipboard.writeText(texto);
      toast.success(`${etiqueta} copiada`);
    } catch {
      toast.error('No se pudo copiar');
    }
  }

  return (
    <div className="animate-in fade-in slide-in-from-bottom-1 duration-200">
      {conMarca && (
        <div className="mb-6 flex justify-center">
          <BrandMark size={46} wordmarkSize={24} priority iconClassName="rounded-xl shadow-sm" />
        </div>
      )}
      <h1 className="mb-6 text-center">
        <span className="block text-[26px] font-bold leading-[1.22] tracking-[-0.02em] text-foreground">
          Activa tu plan
        </span>
        <span className="mt-2 block text-[15px] font-medium leading-relaxed text-muted-foreground">
          Tu prueba terminó. Elige tu plan para seguir en la web.
          {pago.sesion.email && (
            <>
              <br />
              <span className="text-[13px]">
                Cuenta: <span className="font-semibold text-foreground">{pago.sesion.email}</span>
              </span>
            </>
          )}
        </span>
      </h1>

      <div className="mb-2 flex items-center justify-between gap-3">
        <span className="text-[13px] font-semibold text-foreground">Cobro</span>
        <SelectorIntervalo valor={intervalo} onCambio={cambiarIntervalo} />
      </div>
      <p className="mb-4 text-xs leading-relaxed text-muted-foreground">
        Precios con IVA. Con el anual pagas 8 meses y lo usas 12.
      </p>

      {promo && intervalo === 'anual' && (
        <div className="mb-4 rounded-lg border border-primary/40 bg-primary/5 px-3.5 py-2.5 text-[13px] leading-snug">
          <span className="font-semibold">{promo.porcentaje}% el primer año</span> en el plan anual.
          Sin código: se aplica solo al pagar.
        </div>
      )}

      <div role="radiogroup" aria-label="Plan" className="flex flex-col gap-2">
        {CATALOGO_V3.map((p) => {
          const on = p.codigo === elegido;
          const lista = precioDe(p, intervalo);
          const precio = precioConPromo(lista, pctPromo);
          return (
            <button
              key={p.codigo}
              type="button"
              role="radio"
              aria-checked={on}
              onClick={() => elegir(p.codigo)}
              disabled={cargando === 'tarjeta'}
              className={cn(
                'flex items-start gap-3 rounded-xl border bg-card p-3.5 text-left transition-colors disabled:opacity-60',
                on ? 'border-primary ring-1 ring-primary' : 'hover:border-input hover:bg-secondary',
              )}
            >
              <span
                className={cn(
                  'mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border-2',
                  on ? 'border-primary' : 'border-input',
                )}
              >
                {on && <span className="size-2 rounded-full bg-primary" />}
              </span>
              <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span className="flex items-center gap-2">
                  <span className="text-[15px] font-bold">{p.nombre}</span>
                  {p.codigo === PLAN_DE_LA_PRUEBA && (
                    <EstadoBadge tone="muted">Lo de tu prueba</EstadoBadge>
                  )}
                </span>
                <span className="text-xs text-muted-foreground">
                  Hasta {empresasTexto(p.empresas)} · {usuariosTexto(p.usuarios)}
                </span>
                <span className="text-xs text-muted-foreground/80">{p.lema}</span>
              </span>
              <span className="flex shrink-0 flex-col items-end">
                {pctPromo ? (
                  <s className="text-xs text-muted-foreground tabular-nums">{formatPesosEnteros(lista)}</s>
                ) : null}
                <span className="text-[15px] font-extrabold tabular-nums">{formatPesosEnteros(precio)}</span>
                <span className="text-[11px] text-muted-foreground">
                  {pctPromo ? 'el primer año' : sufijoIntervalo(intervalo)}
                </span>
              </span>
            </button>
          );
        })}
      </div>

      {error && (
        <div
          role="alert"
          className="mt-4 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-[13px] leading-snug text-destructive"
        >
          <p>{error.mensaje}</p>
          {error.vencida && (
            <button
              type="button"
              onClick={onVolver}
              className="mt-1.5 inline-flex items-center gap-1 font-semibold underline underline-offset-2"
            >
              Volver a entrar
            </button>
          )}
        </div>
      )}

      <Button
        size="lg"
        className="mt-5 h-11.5 w-full text-[15px]"
        onClick={pagarConTarjeta}
        disabled={cargando !== null}
      >
        <Icon
          icon={cargando === 'tarjeta' ? 'ph:circle-notch-light' : 'ph:credit-card-light'}
          className={cn('size-4', cargando === 'tarjeta' && 'animate-spin')}
        />
        Pagar {formatPesosEnteros(total)} con tarjeta
      </Button>
      <p className="mt-2 flex items-start justify-center gap-1.5 text-center text-xs text-muted-foreground">
        <Icon icon="ph:lock-light" className="mt-0.5 size-3.5 shrink-0" />
        <span>Pago seguro con Stripe. Al terminar, entra con tu cuenta y listo.</span>
      </p>

      {transfer ? (
        <div className="mt-5">
          <DatosTransferencia
            monto={transfer.amount_mxn}
            transfer={transfer}
            cargando={false}
            onCopiar={copiar}
          />
          <p className="mt-2 text-xs leading-relaxed text-muted-foreground">
            Cuando confirmemos tu depósito, entra con tu cuenta y tu plan ya estará activo.
          </p>
        </div>
      ) : (
        <>
          <Button
            variant="outline"
            className="mt-4 h-10.5 w-full"
            onClick={pedirTransferencia}
            disabled={cargando !== null || intervalo !== 'anual'}
          >
            <Icon
              icon={cargando === 'transferencia' ? 'ph:circle-notch-light' : 'ph:bank-light'}
              className={cn('size-4', cargando === 'transferencia' && 'animate-spin')}
            />
            Pagar por transferencia
          </Button>
          {intervalo !== 'anual' && (
            <p className="mt-1.5 text-center text-xs text-muted-foreground">
              La transferencia es solo para el pago anual.
            </p>
          )}
        </>
      )}

      <div className="mt-6 flex flex-col items-center gap-3 border-t border-border/60 pt-5 text-[13px]">
        <a
          href={URL_DESCARGAR}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 font-medium text-muted-foreground hover:text-foreground"
        >
          Mientras, usa la app de escritorio
          <Icon icon="ph:arrow-up-right-light" className="size-3.5" />
        </a>
        <button
          type="button"
          onClick={onVolver}
          className="font-medium text-primary hover:underline"
        >
          Volver al inicio de sesión
        </button>
      </div>
    </div>
  );
}
