import type {
  AntecedenteImportado,
  EntradaHistorial,
  Documento,
  Infon,
  EstadoSistema,
  ExpedientePaciente,
  Grafo,
  Orden,
  OrdenPropuesta,
  Paciente,
  Problema,
  RecetaEmitida,
  RespuestaChat,
  ResultadoTic,
  ResumenOrigen,
  Skill,
} from './types';

// En desarrollo Vite hace de proxy, así que basta con rutas relativas.
const BASE = import.meta.env.VITE_API_URL ?? '';

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

async function pedir<T>(ruta: string, init?: RequestInit): Promise<T> {
  let respuesta: Response;
  try {
    respuesta = await fetch(`${BASE}${ruta}`, {
      headers: { 'Content-Type': 'application/json' },
      ...init,
    });
  } catch {
    throw new ApiError('No se pudo contactar con el servidor', 0);
  }

  if (!respuesta.ok) {
    // FastAPI explica el motivo en `detail`; se prefiere ese texto al
    // genérico porque suele decir exactamente qué falta.
    let detalle = respuesta.statusText;
    try {
      const cuerpo = await respuesta.json();
      if (typeof cuerpo?.detail === 'string') detalle = cuerpo.detail;
    } catch {
      /* la respuesta no era JSON */
    }
    throw new ApiError(detalle, respuesta.status);
  }

  return respuesta.json() as Promise<T>;
}

const q = encodeURIComponent;

export const api = {
  estado: (signal?: AbortSignal) => pedir<EstadoSistema>('/health', { signal }),
  skills: () => pedir<Skill[]>('/api/skills'),

  cristalizar: (texto: string, pacienteId: string, skill?: string) =>
    pedir<ResultadoTic>('/api/crystallize', {
      method: 'POST',
      body: JSON.stringify({ texto, paciente_id: pacienteId, skill: skill ?? null }),
    }),

  chat: (mensaje: string, pacienteId: string) =>
    pedir<RespuestaChat>('/api/chat', {
      method: 'POST',
      body: JSON.stringify({ mensaje, paciente_id: pacienteId }),
    }),

  // Sólo propone: el original no cambia y no se guarda nada.
  corregirRedaccion: (respuestaId: string, pacienteId: string, instruccion: string) =>
    pedir<{ respuesta_id: string; original: string; corregido: string }>(
      '/api/chat/corregir-redaccion',
      {
        method: 'POST',
        body: JSON.stringify({
          respuesta_id: respuestaId,
          paciente_id: pacienteId,
          instruccion,
        }),
      },
    ),

  // El chat sólo propone la receta; emitirla exige el nombre de quien aprueba.
  confirmarReceta: (propuestaId: string, pacienteId: string, confirmadoPor: string) =>
    pedir<RecetaEmitida>('/api/recetas/confirmar', {
      method: 'POST',
      body: JSON.stringify({
        propuesta_id: propuestaId,
        paciente_id: pacienteId,
        confirmado_por: confirmadoPor,
      }),
    }),

  confirmarCita: (propuestaId: string, pacienteId: string, confirmadoPor: string) =>
    pedir<{ id: string; confirmado_por: string }>('/api/citas/confirmar', {
      method: 'POST',
      body: JSON.stringify({
        propuesta_id: propuestaId,
        paciente_id: pacienteId,
        confirmado_por: confirmadoPor,
      }),
    }),

  // Sin paciente: es el que todavía no existe.
  confirmarAlta: (propuestaId: string, confirmadoPor: string) =>
    pedir<{ id: string; nombre: string; confirmado_por: string }>('/api/pacientes/confirmar', {
      method: 'POST',
      body: JSON.stringify({ propuesta_id: propuestaId, confirmado_por: confirmadoPor }),
    }),

  confirmarTic: (propuestaId: string, pacienteId: string, confirmadoPor: string) =>
    pedir<{ tic_id: string; confirmado_por: string }>('/api/tics/confirmar', {
      method: 'POST',
      body: JSON.stringify({
        propuesta_id: propuestaId,
        paciente_id: pacienteId,
        confirmado_por: confirmadoPor,
      }),
    }),

  pacientes: () => pedir<Paciente[]>('/api/pacientes'),

  expediente: (pacienteId: string) =>
    pedir<ExpedientePaciente>(`/api/pacientes/expediente.json?id=${q(pacienteId)}`),

  antecedentesImportados: (pacienteId: string) =>
    pedir<AntecedenteImportado[]>(`/api/pacientes/${q(pacienteId)}/antecedentes-importados`),

  crearPaciente: (datos: {
    nombre: string;
    edad?: number | null;
    sexo?: string | null;
    antecedentes?: string;
  }) =>
    pedir<Paciente>('/api/pacientes', {
      method: 'POST',
      body: JSON.stringify(datos),
    }),

  historial: (pacienteId: string, origen?: string) =>
    pedir<EntradaHistorial[]>(
      `/api/pacientes/${q(pacienteId)}/historial${origen ? `?origen=${q(origen)}` : ''}`,
    ),

  origenes: (pacienteId: string) =>
    pedir<ResumenOrigen[]>(`/api/pacientes/${q(pacienteId)}/origenes`),

  documentos: (pacienteId: string) =>
    pedir<Documento[]>(`/api/pacientes/${q(pacienteId)}/documentos`),

  problemas: (pacienteId: string) =>
    pedir<Problema[]>(`/api/pacientes/${q(pacienteId)}/problemas`),

  grafoPaciente: (pacienteId: string) => pedir<Grafo>(`/api/grafo/paciente/${q(pacienteId)}`),

  tic: (ticId: string) =>
    pedir<{ texto_original: string; infones: Infon[] }>(`/api/tics/${q(ticId)}`),

  cohorte: (codigo: string, sistema = 'holonmed') =>
    pedir<{ pacientes: { id: string; nombre: string; hallazgos: number }[]; total: number }>(
      `/api/grafo/cohorte?codigo=${q(codigo)}&sistema=${q(sistema)}`,
    ),

  // --- Órdenes: proponer no es autorizar ---------------------------------
  // Son dos llamadas y no una a propósito. Entre ambas está la firma del
  // médico, que es lo único que convierte un texto sugerido por un modelo
  // en algo que obliga a otros a actuar.

  proponerOrdenes: (pacienteId: string, texto: string) =>
    pedir<{ propuestas: OrdenPropuesta[]; aviso: string }>(
      '/api/facturacion/ordenes/proponer',
      {
        method: 'POST',
        body: JSON.stringify({ paciente_id: pacienteId, texto }),
      },
    ),

  autorizarOrdenes: (pacienteId: string, propuestas: OrdenPropuesta[], prescriptor?: string) =>
    pedir<{ creadas: number; ordenes: Orden[] }>('/api/facturacion/ordenes/autorizar', {
      method: 'POST',
      body: JSON.stringify({
        paciente_id: pacienteId,
        propuestas,
        prescriptor: prescriptor ?? null,
      }),
    }),

  ordenes: (pacienteId: string) =>
    pedir<Orden[]>(`/api/facturacion/ordenes/${q(pacienteId)}`),

  subirLaboratorio: async (pacienteId: string, archivo: File) => {
    const cuerpo = new FormData();
    cuerpo.append('archivo', archivo);
    const respuesta = await fetch(`${BASE}/api/labs/upload?paciente_id=${q(pacienteId)}`, {
      method: 'POST',
      body: cuerpo,
    });
    if (!respuesta.ok) {
      const error = await respuesta.json().catch(() => null);
      throw new ApiError(error?.detail ?? 'Error subiendo el archivo', respuesta.status);
    }
    return respuesta.json() as Promise<{ resultado: ResultadoTic }>;
  },
};
