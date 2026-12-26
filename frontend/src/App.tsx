import {
  Activity,
  ClipboardCheck,
  ClipboardList,
  History,
  MessageSquare,
  Network,
  Stethoscope,
} from 'lucide-react';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { AntecedentesImportados } from './components/AntecedentesImportados';
import { ChatPanel } from './components/ChatPanel';
import { CompetitionPanel } from './components/CompetitionPanel';
import { ConceptGraph } from './components/ConceptGraph';
import { CouplingPanel } from './components/CouplingPanel';
import { DoubtPanel } from './components/DoubtPanel';
import { EvidenceText } from './components/EvidenceText';
import { EvolutionNote } from './components/EvolutionNote';
import { HistoryTimeline } from './components/HistoryTimeline';
import { InferencePanel } from './components/InferencePanel';
import { InfonCard } from './components/InfonCard';
import { ModelIndicator } from './components/ModelIndicator';
import { PatientList } from './components/PatientList';
import { PlanOrders } from './components/PlanOrders';
import { ProblemList } from './components/ProblemList';
import { SystemStatus } from './components/SystemStatus';
import { TicComposer } from './components/TicComposer';
import { VerdictPanel } from './components/VerdictPanel';
import { api } from './lib/api';
import { useEstadoSistema } from './lib/useEstadoSistema';
import type {
  ExpedientePaciente,
  Paciente,
  ResultadoTic,
  Skill,
} from './lib/types';

type Vista = 'consulta' | 'plan' | 'problemas' | 'historia' | 'grafo';

// El resultado de la carga pertenece a un paciente incluso si falló.
interface DatosPaciente {
  pacienteId: string;
  expediente: ExpedientePaciente | null;
}

const PESTANAS: { id: Vista; etiqueta: string; Icono: typeof Stethoscope }[] = [
  { id: 'consulta', etiqueta: 'Consulta', Icono: Stethoscope },
  { id: 'plan', etiqueta: 'Plan', Icono: ClipboardCheck },
  { id: 'problemas', etiqueta: 'Problemas', Icono: ClipboardList },
  { id: 'historia', etiqueta: 'Historia', Icono: History },
  { id: 'grafo', etiqueta: 'Grafo', Icono: Network },
];

export default function App() {
  const salud = useEstadoSistema();
  const [skills, setSkills] = useState<Skill[]>([]);
  const [pacientes, setPacientes] = useState<Paciente[]>([]);
  const [paciente, setPaciente] = useState<Paciente | null>(null);

  const [vista, setVista] = useState<Vista>('consulta');
  const [resultadoTic, setTic] = useState<ResultadoTic | null>(null);
  const [seleccionado, setSeleccionado] = useState<number | null>(null);

  const [datos, setDatos] = useState<DatosPaciente | null>(null);
  const [chatAbierto, setChatAbierto] = useState(false);

  const datosDelPaciente = datos?.pacienteId === paciente?.id ? datos : null;
  const propios = datosDelPaciente?.expediente;
  const ticEnVivo = resultadoTic?.paciente_id === paciente?.id ? resultadoTic : null;
  const tic = ticEnVivo ?? propios?.consulta;
  const detalle = ticEnVivo ?? propios?.consulta?.detalle;

  // Un veto retira la hipótesis, así que todo lo que se diga después sobre
  // ella sobra. Se calcula aquí para que la vista no tenga que preguntarlo
  // dos veces.
  const vetada = Boolean(tic?.veredicto_declarado?.veto);
  const tieneInferencia = Boolean(tic?.inferencia && !vetada);
  const protocoloActivo = skills.find((skill) => skill.nombre === tic?.skill_activa);

  const problemas = propios?.problemas ?? [];

  // Quién está en pantalla cuando llega una respuesta, que puede no ser quien
  // la pidió.
  const enPantalla = useRef<string | null>(null);
  useLayoutEffect(() => {
    enPantalla.current = paciente?.id ?? null;
  }, [paciente]);
  const ultimaCarga = useRef(0);

  const cargarPacientes = useCallback(async () => {
    try {
      const lista = await api.pacientes();
      setPacientes(lista);
      setPaciente((actual) => actual ?? lista[0] ?? null);
    } catch {
      setPacientes([]);
    }
  }, []);

  useEffect(() => {
    // Ninguna de estas llamadas debe poder dejar la app en blanco: el
    // aviso de estado ya explica qué falta si algo no responde.
    api.skills().then(setSkills).catch(() => setSkills([]));
    void cargarPacientes();
  }, [cargarPacientes]);

  // Los datos derivados del paciente se recargan al cambiar de paciente o
  // al terminar un tic, que son los dos momentos en que pueden variar.
  const refrescarPaciente = useCallback(async (id: string) => {
    const carga = ++ultimaCarga.current;
    const expediente = await api.expediente(id).catch(() => null);
    // Si después se pidió otra carga, esta respuesta se descarta entera.
    if (carga !== ultimaCarga.current || enPantalla.current !== id) return;
    setDatos({
      pacienteId: id,
      expediente: expediente?.paciente_id === id ? expediente : null,
    });
  }, []);

  useEffect(() => {
    if (paciente) void refrescarPaciente(paciente.id);
  }, [paciente, refrescarPaciente]);

  function seleccionarPaciente(p: Paciente) {
    // Copia nueva: volver a pulsar el mismo paciente también recarga.
    ++ultimaCarga.current;
    setPaciente({ ...p });
    setDatos(null);
    setTic(null); // no arrastrar resultados de un paciente a otro
    setSeleccionado(null);
  }

  function alCrearPaciente(creado: Paciente) {
    seleccionarPaciente(creado);
    setVista('consulta');
    void cargarPacientes();
  }

  function alTerminarTic(resultado: ResultadoTic) {
    void cargarPacientes();
    // Un tic tarda; si entretanto se cambió de paciente, no se enseña aquí.
    if (resultado.paciente_id !== enPantalla.current) return;
    setTic(resultado);
    setSeleccionado(null);
    void refrescarPaciente(resultado.paciente_id);
  }

  // El chat guarda un tic al confirmarlo, y la confirmación también puede
  // llegar con otro paciente ya en pantalla.
  function alGuardarTicDelChat(pacienteId: string) {
    void cargarPacientes();
    if (pacienteId === enPantalla.current) void refrescarPaciente(pacienteId);
  }

  const validados = tic?.infones.filter((i) => i.estado === 'VALIDADO').length ?? 0;
  const alertas = tic?.infones.filter((i) => i.estado === 'ALERTA').length ?? 0;
  const descartados = tic?.infones.filter((i) => i.estado === 'RUIDO').length ?? 0;

  return (
    <div className="flex flex-col h-screen bg-slate-100">
      <SystemStatus salud={salud} />

      <div className="flex flex-1 min-h-0">
        <aside className="w-[260px] shrink-0 border-r border-slate-700 bg-slate-800 flex flex-col">
          <header className="px-3 py-3 border-b border-slate-700 flex items-center gap-2">
            <Activity size={17} className="text-emerald-400" aria-hidden />
            <span className="font-bold text-slate-100 text-sm">HolonMed</span>
            <span className="text-[10px] text-slate-500 ml-auto font-mono">v{__APP_VERSION__}</span>
          </header>

          <ModelIndicator salud={salud} />

          <PatientList
            pacientes={pacientes}
            activo={paciente?.id ?? null}
            onSeleccionar={seleccionarPaciente}
            onCreado={alCrearPaciente}
          />

          <button
            type="button"
            onClick={() => setChatAbierto((v) => !v)}
            className="border-t border-slate-700 px-3 py-2 text-xs text-slate-300
                       hover:bg-slate-700/50 flex items-center gap-2 shrink-0"
            aria-expanded={chatAbierto}
          >
            <MessageSquare size={13} aria-hidden />
            Asistente
            <span className="ml-auto text-slate-500">{chatAbierto ? '▾' : '▸'}</span>
          </button>

          {chatAbierto && paciente && (
            <div className="h-[300px] border-t border-slate-700 shrink-0">
              {/* La `key` descarta conversación, propuestas y respuestas en
                  vuelo al cambiar de paciente. */}
              <ChatPanel
                key={paciente.id}
                pacienteId={paciente.id}
                onTicGuardado={alGuardarTicDelChat}
              />
            </div>
          )}
        </aside>

        <main className="flex-1 flex flex-col min-w-0">
          <header className="bg-white border-b border-slate-200 px-6 pt-3 shrink-0">
            <div className="flex items-start justify-between gap-4">
              <div className="min-w-0">
                <h1 className="font-semibold text-slate-800 text-lg truncate">
                  {paciente?.nombre ?? 'Sin paciente seleccionado'}
                </h1>
                <p className="text-xs text-slate-500 flex flex-wrap gap-x-3">
                  {paciente && (
                    <>
                      <span className="font-mono">{paciente.id}</span>
                      {paciente.edad != null && <span>{paciente.edad} años</span>}
                      {paciente.sexo && <span>{paciente.sexo}</span>}
                      {paciente.antecedentes && (
                        <span className="italic truncate max-w-lg">
                          {paciente.antecedentes}
                        </span>
                      )}
                    </>
                  )}
                </p>
                {paciente && (
                  <AntecedentesImportados key={paciente.id} paciente={paciente} />
                )}
              </div>

              {tic && vista === 'consulta' && (
                <div className="flex items-center gap-3 text-xs shrink-0 pt-1">
                  <Contador n={validados} etiqueta="validados" color="text-emerald-600" />
                  <Contador n={alertas} etiqueta="en alerta" color="text-amber-600" />
                  <Contador n={descartados} etiqueta="descartados" color="text-rose-500" />
                </div>
              )}
            </div>

            <nav className="flex gap-1 mt-3" aria-label="Vistas del paciente">
              {PESTANAS.map(({ id, etiqueta, Icono }) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setVista(id)}
                  aria-current={vista === id}
                  className={`px-3 py-1.5 text-sm rounded-t-md border-b-2 flex items-center gap-1.5
                    ${
                      vista === id
                        ? 'border-indigo-600 text-indigo-700 font-medium'
                        : 'border-transparent text-slate-500 hover:text-slate-700'
                    }`}
                >
                  <Icono size={14} aria-hidden />
                  {etiqueta}
                  {id === 'problemas' && problemas.length > 0 && (
                    <span className="text-[10px] bg-slate-200 text-slate-600 rounded-full px-1.5">
                      {problemas.length}
                    </span>
                  )}
                </button>
              ))}
            </nav>
          </header>

          {/* La `key` por paciente desmonta todo lo de dentro al cambiar:
              borradores, errores, filtros y peticiones de los paneles. */}
          <div key={paciente?.id ?? ''} className="flex-1 overflow-y-auto p-6 min-h-0">
            {!paciente ? (
              <p className="text-sm text-slate-500 text-center mt-12">
                Crea o selecciona un paciente para empezar.
              </p>
            ) : vista === 'consulta' ? (
              <div className="space-y-4">
                <TicComposer
                  pacienteId={paciente.id}
                  skills={skills}
                  onResultado={alTerminarTic}
                />

                {!ticEnVivo && datosDelPaciente && !propios && <CargaFallida que="el expediente" />}

                {tic && (
                  <>
                    <div className="flex flex-wrap items-baseline gap-2 text-xs text-slate-500">
                      <span>
                        Protocolo: <code className="text-slate-700">{tic.skill_activa}</code>
                      </span>
                      {tic.tic_id ? (
                        <span className="font-mono">
                          · {ticEnVivo ? 'tic' : 'última consulta guardada · tic'} {tic.tic_id}
                        </span>
                      ) : (
                        <span className="text-amber-600">· no persistido</span>
                      )}
                      {tieneInferencia && (
                        <a href="#inferencia-abductiva" className="font-medium text-indigo-700 underline">
                          Ver hipótesis y LR
                        </a>
                      )}
                    </div>

                    {detalle && detalle.instrucciones_detectadas.length > 0 && (
                      <section
                        role="alert"
                        className="border-2 border-amber-300 rounded-lg bg-amber-50 p-4 shadow-sm"
                      >
                        <h3 className="font-semibold text-amber-900 text-sm mb-2">
                          La narrativa contiene texto dirigido al sistema
                        </h3>
                        <p className="text-sm text-amber-900">
                          Ningún hallazgo queda validado y no se calcula inferencia.
                          Revisa el texto original.
                        </p>
                        <ul className="text-xs text-amber-900 mt-2 list-disc pl-5">
                          {detalle.instrucciones_detectadas.map((s) => (
                            <li key={`${s.categoria}:${s.fragmento}`}>
                              {s.categoria}: «{s.fragmento}»
                            </li>
                          ))}
                        </ul>
                      </section>
                    )}

                    <section className="bg-white border border-slate-200 rounded-lg p-4">
                      <h3 className="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-2">
                        Narrativa y evidencia
                      </h3>
                      <EvidenceText
                        texto={tic.texto_original}
                        infones={tic.infones}
                        seleccionado={seleccionado}
                        onSeleccionar={setSeleccionado}
                      />
                      {tic.resumen && (
                        <p className="text-sm text-slate-600 italic mt-3 pt-3 border-t border-slate-100">
                          {!detalle?.instrucciones_detectadas.length && (
                            <span className="not-italic text-xs text-slate-400">
                              Resumen del modelo, sin validar:{' '}
                            </span>
                          )}
                          {tic.resumen}
                        </p>
                      )}
                    </section>

                    {detalle?.evolucion && (
                      <EvolutionNote
                        nota={detalle.evolucion}
                        fecha={tic.timestamp}
                        origen={tic.origen}
                      />
                    )}

                    {/* El orden es el de la lectura, y no es arbitrario.
                        Un veto retira el diagnóstico, así que va antes que
                        cualquier número sobre él. Después los dos ejes que
                        se leen JUNTOS —probabilidad y acoplamiento— y nunca
                        uno en lugar del otro. La duda cierra, porque es lo
                        que queda por hacer. */}
                    {/* Ninguna hipótesis en pie. No es «no encontré
                        nada»: es que todo lo que el grafo propone para
                        este paciente es imposible, y eso o pide ampliar
                        el ámbito o dice que los antecedentes están mal. */}
                    {tic.aviso_triaje && (
                      <section className="border-2 border-amber-300 rounded-lg bg-amber-50 p-4 mb-4 shadow-sm">
                        <h3 className="font-semibold text-amber-900 text-sm mb-2">
                          Triaje detenido
                        </h3>
                        <p className="text-sm text-amber-900">{tic.aviso_triaje}</p>
                      </section>
                    )}

                    {tic.aviso_protocolo && (
                      <section className="border-2 border-amber-300 rounded-lg bg-amber-50 p-4 mb-4 shadow-sm">
                        <h3 className="font-semibold text-amber-900 text-sm mb-2">
                          Protocolo sin calcular
                        </h3>
                        <p className="text-sm text-amber-900">{tic.aviso_protocolo}</p>
                      </section>
                    )}

                    <h3 className="text-xs font-semibold text-slate-500 uppercase tracking-wide pt-2">
                      Anexo, fuera de la nota: cálculo del protocolo y detalle
                    </h3>

                    {detalle && !vetada && !tic.inferencia && !detalle.todas_vetadas &&
                      !tic.aviso_protocolo && detalle.instrucciones_detectadas.length === 0 && (
                        <section className="border border-slate-200 rounded-lg bg-white p-4 text-sm text-slate-600">
                          <h4 className="font-semibold text-slate-800 mb-1">Inferencia no calculada</h4>
                          <p>
                            {protocoloActivo?.tiene_modelo_bayesiano === false
                              ? 'El protocolo activo carece de modelo bayesiano. Puedes seleccionar un protocolo con cálculo bayesiano para volver a procesar la narrativa.'
                              : tic.infones.length === 0
                                ? 'La extracción terminó sin hallazgos para evaluar.'
                                : 'El procesamiento no produjo una estimación para el protocolo activo.'}
                          </p>
                        </section>
                      )}

                    {detalle?.todas_vetadas && (
                      <section className="border-2 border-amber-300 rounded-lg bg-amber-50 p-4 mb-4 shadow-sm">
                        <h3 className="font-semibold text-amber-900 text-sm mb-2">
                          Ninguna hipótesis en pie
                        </h3>
                        <p className="text-sm text-amber-900">{detalle.todas_vetadas}</p>
                      </section>
                    )}

                    {tic.veredicto_declarado && (
                      <VerdictPanel veredicto={tic.veredicto_declarado} />
                    )}

                    {/* Con un veto no se pinta nada más sobre esa hipótesis.
                        El pipeline termina el tic antes de medir Φ, así que
                        normalmente no habría nada que pintar; pero si
                        llegara, diría «la hipótesis es operable» debajo de
                        «hipótesis retirada», que es la misma contradicción
                        que Φ existe para delatar. La guarda va aquí y no en
                        cada panel: es una decisión de lectura, no de
                        cálculo. */}
                    {!vetada && (
                      <>
                        {tic.inferencia && (
                          <InferencePanel inferencia={tic.inferencia} id="inferencia-abductiva" />
                        )}

                        {tic.acoplamiento && (
                          <CouplingPanel acoplamiento={tic.acoplamiento} />
                        )}

                        {tic.reapertura && <DoubtPanel reapertura={tic.reapertura} />}

                        <CompetitionPanel tic={tic} />
                      </>
                    )}

                    {tic.infones.length > 0 ? (
                      <section>
                        <h3 className="text-sm font-semibold text-slate-700 mb-2">
                          Infones extraídos ({tic.infones.length})
                        </h3>
                        {tic.infones.map((infon, i) => (
                          <InfonCard
                            key={`${infon.termino}-${i}`}
                            infon={infon}
                            resaltado={seleccionado === i}
                            onSeleccionar={() =>
                              setSeleccionado(seleccionado === i ? null : i)
                            }
                          />
                        ))}
                      </section>
                    ) : (
                      <p className="text-sm text-slate-500 bg-white border border-slate-200 rounded-lg p-4">
                        No se extrajo ningún hallazgo de este texto.
                      </p>
                    )}
                  </>
                )}
              </div>
            ) : vista === 'plan' ? (
              <PlanOrders pacienteId={paciente.id} />
            ) : !datosDelPaciente ? (
              <p role="status" className="text-sm text-slate-500 text-center mt-12">
                {vista === 'grafo' ? 'Cargando el grafo del paciente…' : 'Cargando los datos de este paciente…'}
              </p>
            ) : !propios ? (
              <CargaFallida que="el expediente" />
            ) : vista === 'problemas' ? (
              <ProblemList problemas={propios.problemas} />
            ) : vista === 'historia' ? (
              <HistoryTimeline historial={propios.historia} />
            ) : (
              <ConceptGraph grafo={propios.grafo} pacienteNombre={paciente.nombre} />
            )}
          </div>

          <footer className="border-t border-slate-200 bg-white px-6 py-2 shrink-0">
            <p className="text-[11px] text-slate-400">
              Herramienta de apoyo a la decisión clínica. No es un dispositivo
              médico y no sustituye el juicio de un profesional sanitario.
            </p>
          </footer>
        </main>
      </div>
    </div>
  );
}

function CargaFallida({ que }: { que: string }) {
  return (
    <p
      role="alert"
      className="text-sm text-rose-700 bg-rose-50 border border-rose-200 rounded-lg p-4"
    >
      No se pudo cargar {que} de este paciente. Esto no significa que no haya registros.
      Vuelve a seleccionarlo en la lista para reintentarlo.
    </p>
  );
}

function Contador({ n, etiqueta, color }: { n: number; etiqueta: string; color: string }) {
  return (
    <span className={n > 0 ? color : 'text-slate-300'}>
      <span className="font-bold tabular-nums">{n}</span>{' '}
      <span className="text-slate-500">{etiqueta}</span>
    </span>
  );
}
