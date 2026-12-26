import { useEffect, useState } from 'react';
import { api } from '../lib/api';
import type { AntecedenteImportado, Paciente } from '../lib/types';

const VERIFICACION: Record<string, string | null> = {
  confirmed: null,
  refuted: 'descartado',
  unconfirmed: 'no confirmado',
  provisional: 'provisional',
  differential: 'diferencial',
};

function marcas(a: AntecedenteImportado): string[] {
  const salida: string[] = [];
  if (a.verificacion !== null) {
    // Un código que no se conoce se enseña tal cual, no se calla.
    const marca = a.verificacion in VERIFICACION ? VERIFICACION[a.verificacion] : a.verificacion;
    if (marca) salida.push(marca);
  }
  // Un descartado también se guarda ausente; no por eso está resuelto.
  if (a.polaridad === 'ausente' && a.verificacion !== 'refuted') {
    salida.push('resuelto o inactivo');
  }
  if (a.criterio === 'antecedente-sin-estado') salida.push('sin estado');
  return salida;
}

/**
 * Lo que trajo la bitácora de censo, aparte de la ficha.
 *
 * La ficha la escribe una persona y cuenta en la probabilidad; esto no lo
 * validó nadie y no cuenta.
 */
export function AntecedentesImportados({ paciente }: { paciente: Paciente }) {
  const [lista, setLista] = useState<AntecedenteImportado[]>([]);
  const [fallo, setFallo] = useState(false);

  // Depende del objeto y no del id: volver a pulsar al paciente recarga.
  useEffect(() => {
    let vigente = true;
    api
      .antecedentesImportados(paciente.id)
      .then((datos) => {
        if (!vigente) return;
        setLista(datos);
        setFallo(false);
      })
      .catch(() => {
        if (!vigente) return;
        setLista([]);
        setFallo(true);
      });
    return () => {
      vigente = false;
    };
  }, [paciente]);

  if (fallo) {
    return (
      <p role="alert" className="text-xs text-rose-700 mt-1">
        No se pudieron cargar los antecedentes de la bitácora. Esto no significa que no haya.
      </p>
    );
  }
  if (lista.length === 0) return null;

  return (
    <section
      aria-label="Antecedentes de la bitácora, sin validar"
      className="mt-2 border border-amber-200 bg-amber-50 rounded px-2 py-1.5 text-xs"
    >
      <h2 className="inline font-semibold text-amber-900">De la bitácora, sin validar</h2>
      <span className="ml-2 text-amber-800">No cuentan en la probabilidad.</span>
      <ul className="flex flex-wrap gap-x-3 gap-y-1 mt-1 max-h-24 overflow-y-auto text-slate-700">
        {lista.map((a) => (
          <li key={a.id}>
            {a.termino}
            {marcas(a).map((marca) => (
              <span
                key={marca}
                className="ml-1 px-1 rounded border border-amber-300 text-[10px] text-amber-900"
              >
                {marca}
              </span>
            ))}
          </li>
        ))}
      </ul>
    </section>
  );
}
