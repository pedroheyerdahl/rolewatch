import type { Messages } from './locale';

export const runsMessages = {
  'Recent runs': ['Buscas recentes', 'Búsquedas recientes'],
  'Search runs': ['Histórico de buscas', 'Historial de búsquedas'],
  'Search queued': ['Busca na fila', 'Búsqueda en cola'],
  'Run search again': ['Buscar novamente', 'Volver a buscar'],
  'Run search': ['Iniciar busca', 'Iniciar búsqueda'],
  Refresh: ['Atualizar', 'Actualizar'],
  Active: ['Em andamento', 'En curso'],
  'Manage schedule': ['Gerenciar agendamento', 'Gestionar programación'],
  'Loading search runs…': ['Carregando histórico de buscas…', 'Cargando historial de búsquedas…'],
  'No active runs.': ['Nenhuma busca em andamento.', 'No hay búsquedas en curso.'],
  'No recent runs.': ['Nenhuma busca recente.', 'No hay búsquedas recientes.'],
  'No searches yet.': ['Você ainda não fez nenhuma busca.', 'Aún no has hecho ninguna búsqueda.'],
  Queued: ['Na fila', 'En cola'],
  'Collecting openings': ['Coletando vagas', 'Recopilando ofertas'],
  Screening: ['Triagem', 'Filtrado'],
  'Screening paused': ['Triagem pausada', 'Filtrado en pausa'],
  'Search complete': ['Busca concluída', 'Búsqueda completada'],
  'Completed with issues': ['Concluída com problemas', 'Completada con problemas'],
  'Search failed': ['A busca falhou', 'La búsqueda falló'],
  Cancelled: ['Cancelada', 'Cancelada'],
  'Rate limited': ['Limite de requisições atingido', 'Límite de solicitudes alcanzado'],
  Blocked: ['Bloqueado', 'Bloqueado'],
  'No longer available': ['Não está mais disponível', 'Ya no está disponible'],
  'Temporarily unavailable': ['Indisponível temporariamente', 'No disponible temporalmente'],
  Failed: ['Falhou', 'Falló'],
  'Exa billing needs attention': ['Verifique a cobrança da Exa', 'Revisa la facturación de Exa'],
  'OpenAI billing needs attention': [
    'Verifique a cobrança da OpenAI',
    'Revisa la facturación de OpenAI',
  ],
  'Jev billing needs attention': ['Verifique a cobrança do Jev', 'Revisa la facturación de Jev'],
  'Daily screening limit reached': [
    'Limite diário de triagem atingido',
    'Límite diario de filtrado alcanzado',
  ],
  'Your OpenAI allowance is used up': [
    'Sua cota da OpenAI se esgotou',
    'Has agotado tu cuota de OpenAI',
  ],
  'Shared OpenAI limit reached': [
    'Limite compartilhado da OpenAI atingido',
    'Límite compartido de OpenAI alcanzado',
  ],
  'Your Jev allowance is used up': ['Sua cota do Jev se esgotou', 'Has agotado tu cuota de Jev'],
  'Shared Jev limit reached': [
    'Limite compartilhado do Jev atingido',
    'Límite compartido de Jev alcanzado',
  ],
  'Daily recheck limit reached for this run': [
    'Limite diário de reverificação desta busca atingido',
    'Límite diario de revisiones para esta búsqueda alcanzado',
  ],
  'Daily limit reached': ['Limite diário atingido', 'Límite diario alcanzado'],
  'Multiple daily limits reached': [
    'Vários limites diários atingidos',
    'Se alcanzaron varios límites diarios',
  ],
  'Screening blocked': ['Triagem bloqueada', 'Filtrado bloqueado'],
  'Preparing inbox update': [
    'Preparando atualização da caixa de entrada',
    'Preparando la actualización de la bandeja',
  ],
  'Inbox update failed': [
    'Não foi possível atualizar a caixa de entrada',
    'Falló la actualización de la bandeja',
  ],
  'Update complete': ['Atualização concluída', 'Actualización completada'],
  'No matches': ['Nenhuma vaga compatível', 'No hay ofertas compatibles'],
  'Lifetime provider budget reached': [
    'Orçamento total do provedor atingido',
    'Presupuesto total del proveedor alcanzado',
  ],
  'Search progress': ['Progresso da busca', 'Progreso de la búsqueda'],
  'Full search': ['Busca completa', 'Búsqueda completa'],
  'Inbox update': ['Atualização da caixa de entrada', 'Actualización de la bandeja'],
  'Background update': ['Atualização em segundo plano', 'Actualización en segundo plano'],
  'Some jobs could not be screened.': [
    'Não foi possível fazer a triagem de algumas vagas.',
    'No se pudieron filtrar algunas ofertas.',
  ],
  'Some sources or jobs could not be checked.': [
    'Não foi possível verificar algumas fontes ou vagas.',
    'No se pudieron verificar algunas fuentes u ofertas.',
  ],
  'Some job boards were busy. They will be rechecked on your next search.': [
    'Alguns sites de vagas estavam ocupados. Eles serão verificados de novo na próxima busca.',
    'Algunos portales de empleo estaban ocupados. Se volverán a revisar en tu próxima búsqueda.',
  ],
  'Run a new search once provider billing is restored.': [
    'Inicie uma nova busca quando a cobrança do provedor for regularizada.',
    'Inicia una nueva búsqueda cuando se resuelva la facturación del proveedor.',
  ],
  'Screened jobs were saved. Some pay or eligibility checks could not finish because of provider billing.':
    [
      'As vagas avaliadas foram salvas. Algumas verificações de remuneração ou elegibilidade ficaram pendentes devido à cobrança do provedor.',
      'Se guardaron las ofertas filtradas. Algunas comprobaciones de sueldo o elegibilidad quedaron pendientes por la facturación del proveedor.',
    ],
  'Screening continued through Luna while Jev was unavailable.': [
    'A triagem continuou com Luna enquanto Jev estava indisponível.',
    'El filtrado continuó con Luna mientras Jev no estaba disponible.',
  ],
  'New titles will be checked on the next board refresh after the daily limit resets.': [
    'Novos títulos serão verificados na próxima atualização do mural após a renovação do limite diário.',
    'Los títulos nuevos se verificarán en la siguiente actualización del portal cuando se restablezca el límite diario.',
  ],
  'Pending jobs are saved. Select Resume screening once {provider} billing is restored.': [
    'As vagas pendentes foram salvas. Selecione Retomar triagem quando a cobrança de {provider} for regularizada.',
    'Se guardaron las ofertas pendientes. Selecciona Reanudar filtrado cuando se resuelva la facturación de {provider}.',
  ],
  '{count} job waiting. Rolewatch will retry automatically after': [
    '{count} vaga pendente. O Rolewatch tentará novamente após',
    '{count} oferta pendiente. Rolewatch lo intentará de nuevo después de',
  ],
  '{count} jobs waiting. Rolewatch will retry automatically after': [
    '{count} vagas pendentes. O Rolewatch tentará novamente após',
    '{count} ofertas pendientes. Rolewatch lo intentará de nuevo después de',
  ],
  'Your account can make {count} screening calls a day. Some jobs use more than one call.': [
    'Sua conta pode fazer {count} chamadas de triagem por dia. Algumas vagas exigem mais de uma chamada.',
    'Tu cuenta puede hacer {count} llamadas de filtrado al día. Algunas ofertas requieren más de una llamada.',
  ],
  '{processed} of {total} processed': [
    '{processed} de {total} processadas',
    '{processed} de {total} procesadas',
  ],
  'newly screened match': [
    'nova vaga compatível após a triagem',
    'nueva oferta compatible tras el filtrado',
  ],
  'newly screened matches': [
    'novas vagas compatíveis após a triagem',
    'nuevas ofertas compatibles tras el filtrado',
  ],
  'need review': ['para revisar', 'por revisar'],
  'assessment reused': ['avaliação reutilizada', 'evaluación reutilizada'],
  'assessments reused': ['avaliações reutilizadas', 'evaluaciones reutilizadas'],
  'Retry inbox update': [
    'Tentar atualizar a caixa de entrada',
    'Reintentar actualización de la bandeja',
  ],
  'Resume screening': ['Retomar triagem', 'Reanudar filtrado'],
  'Pause screening': ['Pausar triagem', 'Pausar filtrado'],
  'Cancel run': ['Cancelar busca', 'Cancelar búsqueda'],
  'Open job inbox': ['Abrir caixa de entrada', 'Abrir bandeja de entrada'],
  'Review search preferences': [
    'Revisar preferências de busca',
    'Revisar preferencias de búsqueda',
  ],
  Started: ['Início', 'Inicio'],
  'Collection steps': ['Etapas de coleta', 'Pasos de recopilación'],
  'New postings': ['Novas vagas', 'Nuevas ofertas'],
  Rechecks: ['Reverificações', 'Revisiones'],
  'Screening {title} at {company}': [
    'Fazendo a triagem de {title} em {company}',
    'Filtrando {title} en {company}',
  ],
  'Source issues': ['Problemas nas fontes', 'Problemas de las fuentes'],
  'The model could not assess an opening': [
    'O modelo não conseguiu avaliar uma vaga',
    'El modelo no pudo evaluar una vacante',
  ],
  'A mandatory screening check was unavailable': [
    'Uma verificação obrigatória de triagem não pôde ser feita',
    'No se pudo realizar una verificación obligatoria de evaluación',
  ],
  'Pay confirmation was deferred': [
    'A confirmação salarial foi adiada',
    'Se aplazó la confirmación salarial',
  ],
  'Pay confirmation was unavailable': [
    'A confirmação salarial estava indisponível',
    'La confirmación salarial no estaba disponible',
  ],
  'Eligibility follow-up was deferred': [
    'A verificação complementar de elegibilidade foi adiada',
    'Se aplazó la verificación adicional de elegibilidad',
  ],
  'Eligibility follow-up was unavailable': [
    'A verificação complementar de elegibilidade estava indisponível',
    'La verificación adicional de elegibilidad no estaba disponible',
  ],
  'The initial screening check was unavailable': [
    'A verificação inicial de triagem estava indisponível',
    'La verificación inicial de evaluación no estaba disponible',
  ],
  'Employer research was unavailable': [
    'A pesquisa sobre a empresa estava indisponível',
    'La investigación sobre la empresa no estaba disponible',
  ],
} as const satisfies Messages;
