'use client';

// Piezas visuales de /suscripcion, compartidas por la vista de antes
// (app/suscripcion/page.tsx), la de planes v3 (suscripcion-v3.tsx) y el panel
// "Activa tu plan" del login web (components/auth/activar-plan.tsx).

import type { ReactNode } from 'react';

import type { IntervaloPlan, TransferIntentResponse } from '@/lib/api-client';
import { formatPesosEnteros } from '@/lib/formatting';
import { cn } from '@/lib/utils';
import { Card } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/ui/icon';

const INCLUYE_IA = [
  'Abacus: tu asistente fiscal por WhatsApp',
  'Documentos SAT por chat (CSF, 32-D, CFDIs)',
  'Conecta Claude/ChatGPT a tus datos (API + MCP)',
  'Reportes y cálculos fiscales conversacionales',
];

export function IaUpsellCard({
  precio,
  precioLista,
  esFundador,
  busy,
  onPagar,
}: {
  precio: number;
  precioLista: number;
  esFundador?: boolean;
  busy: boolean;
  onPagar: () => void;
}) {
  const conDescuento = esFundador && precio < precioLista;
  return (
    <PlanCard
      markClass="bg-accent text-accent-ai"
      icon="ph:sparkle-light"
      titulo="Anual con IA"
      badge={
        conDescuento ? (
          <EstadoBadge tone="amber">Precio Fundador · de por vida</EstadoBadge>
        ) : (
          <EstadoBadge tone="primary">Nuevo</EstadoBadge>
        )
      }
    >
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="text-3xl font-extrabold tracking-tight tabular-nums">
          {formatPesosEnteros(precio)}
        </span>
        <span className="text-sm font-medium text-muted-foreground">/ año</span>
        {conDescuento && (
          <span className="text-base text-muted-foreground/70 line-through tabular-nums">
            {formatPesosEnteros(precioLista)}
          </span>
        )}
      </div>
      <ul className="flex flex-col gap-2.5">
        {INCLUYE_IA.map((t) => (
          <li key={t} className="flex items-center gap-2.5 text-sm text-foreground/90">
            <Icon icon="ph:check-circle-light" className="size-4 shrink-0 text-success" />
            {t}
          </li>
        ))}
      </ul>
      <p className="text-xs leading-relaxed text-muted-foreground">
        Incluye todo lo del plan Anual. Tu precio se respeta en cada renovación mientras no
        canceles.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <Button size="lg" onClick={onPagar} disabled={busy}>
          <Icon
            icon={busy ? 'ph:circle-notch-light' : 'ph:sparkle-light'}
            className={cn('size-4', busy && 'animate-spin')}
          />
          Pagar {formatPesosEnteros(precio)} con tarjeta
        </Button>
        <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
          <Icon icon="ph:lock-light" className="size-3.5" />
          Pago seguro con Stripe.
        </span>
      </div>
    </PlanCard>
  );
}

export function PlanCard({
  className,
  markClass,
  icon,
  titulo,
  badge,
  children,
}: {
  className?: string;
  markClass: string;
  icon: string;
  titulo: string;
  badge?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Card className={cn('gap-0 py-0', className)}>
      <div className="flex flex-col gap-5 p-6">
        <div className="flex items-center gap-2.5">
          <span
            className={cn(
              'flex size-8 shrink-0 items-center justify-center rounded-lg',
              markClass,
            )}
          >
            <Icon icon={icon} className="size-5" />
          </span>
          <h2 className="text-lg font-extrabold tracking-tight">{titulo}</h2>
          {badge && <span className="ml-auto">{badge}</span>}
        </div>
        {children}
      </div>
    </Card>
  );
}

export function EstadoBadge({
  tone,
  children,
}: {
  tone: 'primary' | 'success' | 'amber' | 'muted';
  children: ReactNode;
}) {
  const tones: Record<string, string> = {
    primary: 'bg-accent text-primary',
    success: 'bg-success/10 text-success',
    amber: 'bg-amber-100 text-amber-700 dark:bg-amber-500/15 dark:text-amber-400',
    muted: 'bg-secondary text-muted-foreground',
  };
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-bold',
        tones[tone],
      )}
    >
      {children}
    </span>
  );
}

export function MetodoTile({
  on,
  onClick,
  icon,
  titulo,
  sub,
}: {
  on: boolean;
  onClick: () => void;
  icon: string;
  titulo: string;
  sub: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        'flex items-center gap-3 rounded-xl border bg-card p-3.5 text-left transition-colors',
        on ? 'border-primary bg-accent' : 'hover:border-input hover:bg-secondary',
      )}
    >
      <span
        className={cn(
          'flex size-4 shrink-0 items-center justify-center rounded-full border-2',
          on ? 'border-primary' : 'border-input',
        )}
      >
        {on && <span className="size-2 rounded-full bg-primary" />}
      </span>
      <Icon icon={icon} className={cn('size-5 shrink-0', on ? 'text-primary' : 'text-muted-foreground')} />
      <span className="flex min-w-0 flex-col">
        <span className="text-[13px] font-bold">{titulo}</span>
        <span className="truncate text-[11px] text-muted-foreground">{sub}</span>
      </span>
    </button>
  );
}

export function InfoRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-3 border-b border-border/60 py-2 text-sm last:border-0">
      <span className="text-muted-foreground">{label}</span>
      <span className="truncate font-semibold text-foreground">{value}</span>
    </div>
  );
}

export function CopyRow({
  etiqueta,
  valor,
  mono,
  onCopy,
}: {
  etiqueta: string;
  valor: string;
  mono?: boolean;
  onCopy: (texto: string, etiqueta: string) => void;
}) {
  return (
    <div className="flex items-center justify-between gap-3 border-b border-border/60 py-2 last:border-0">
      <span className="text-xs text-muted-foreground">{etiqueta}</span>
      <button
        type="button"
        onClick={() => onCopy(valor, etiqueta)}
        className="group inline-flex items-center gap-1.5 rounded-md px-1 py-0.5 text-sm font-semibold text-foreground hover:bg-card"
        aria-label={`Copiar ${etiqueta}`}
      >
        <span className={cn(mono && 'font-mono text-[13px]')}>{valor}</span>
        <Icon icon="ph:copy-light" className="size-3.5 text-muted-foreground group-hover:text-primary" />
      </button>
    </div>
  );
}

export function Note({ icon, children }: { icon: string; children: ReactNode }) {
  return (
    <div className="flex gap-2.5 rounded-lg border bg-secondary/50 p-3 text-[13px] leading-relaxed text-muted-foreground">
      <Icon icon={icon} className="mt-0.5 size-4 shrink-0 text-muted-foreground/80" />
      <p>{children}</p>
    </div>
  );
}

/** Anual o mensual (radio de dos botones). */
export function SelectorIntervalo({
  valor,
  onCambio,
}: {
  valor: IntervaloPlan;
  onCambio: (i: IntervaloPlan) => void;
}) {
  const opciones: { valor: IntervaloPlan; etiqueta: string }[] = [
    { valor: 'anual', etiqueta: 'Anual' },
    { valor: 'mensual', etiqueta: 'Mensual' },
  ];
  return (
    <div role="radiogroup" aria-label="Forma de cobro" className="inline-flex rounded-lg border bg-secondary/60 p-0.5">
      {opciones.map((o) => (
        <button
          key={o.valor}
          type="button"
          role="radio"
          aria-checked={valor === o.valor}
          onClick={() => onCambio(o.valor)}
          className={cn(
            'rounded-md px-3.5 py-1.5 text-[13px] font-semibold transition-colors',
            valor === o.valor
              ? 'bg-card text-foreground shadow-sm'
              : 'text-muted-foreground hover:text-foreground',
          )}
        >
          {o.etiqueta}
        </button>
      ))}
    </div>
  );
}

/** Datos bancarios de la transferencia (solo anual), con copiar por renglón. */
export function DatosTransferencia({
  monto,
  transfer,
  cargando,
  onCopiar,
  onSolicitar,
}: {
  monto: number;
  transfer: TransferIntentResponse | null;
  cargando: boolean;
  onCopiar: (texto: string, etiqueta: string) => void;
  /** Pedir los datos de nuevo (cuando cambió el monto, por ejemplo con usuarios adicionales). */
  onSolicitar?: () => void;
}) {
  return (
    <div className="rounded-xl border bg-secondary/50 p-4">
      <div className="mb-3 flex items-center gap-2 text-sm font-bold">
        <Icon icon="ph:bank-light" className="size-4 text-primary" />
        Transfiere {formatPesosEnteros(monto)} a esta cuenta
      </div>
      {cargando && !transfer ? (
        <div className="flex items-center gap-2 py-1.5 text-sm text-muted-foreground">
          <Icon icon="ph:circle-notch-light" className="size-4 animate-spin" />
          Obteniendo datos de la cuenta…
        </div>
      ) : transfer && transfer.banco.clabe ? (
        <>
          <div className="flex flex-col">
            {transfer.banco.beneficiario && (
              <CopyRow etiqueta="Beneficiario" valor={transfer.banco.beneficiario} onCopy={onCopiar} />
            )}
            {transfer.banco.banco && <CopyRow etiqueta="Banco" valor={transfer.banco.banco} onCopy={onCopiar} />}
            <CopyRow etiqueta="CLABE" valor={transfer.banco.clabe} mono onCopy={onCopiar} />
            {transfer.banco.referencia && (
              <CopyRow etiqueta="Referencia" valor={transfer.banco.referencia} mono onCopy={onCopiar} />
            )}
          </div>
          <p className="mt-3 flex items-start gap-1.5 text-xs text-muted-foreground">
            <Icon icon="ph:info-light" className="mt-0.5 size-3.5 shrink-0" />
            <span>
              {transfer.message ?? 'La activación por transferencia puede tardar unas horas.'} Envíanos
              tu comprobante para activar tu cuenta.
            </span>
          </p>
        </>
      ) : !transfer && onSolicitar ? (
        <Button variant="outline" size="sm" onClick={onSolicitar}>
          <Icon icon="ph:bank-light" className="size-4" />
          Ver los datos para transferir
        </Button>
      ) : (
        <p className="text-sm text-muted-foreground">
          Los datos bancarios aún no están configurados. Escríbenos a soporte.
        </p>
      )}
    </div>
  );
}
