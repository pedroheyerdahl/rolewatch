import type { Locale } from '../../lib/locale';

type DemoCopy = {
  title: string;
  steps: [heading: string, detail: string][];
  label: string;
  posterAlt: string;
  videoLabel: string;
};

type LandingCopy = {
  socialLocale: string;
  title: string;
  description: string;
  previewAlt: string;
  requestInvite: string;
  findMatches: string;
  analyticsChoice: { off: string; on: string };
  inviteNote: string;
  hero: string;
  intro: string;
  orbit: { pause: string; resume: string };
  playback: { blocked: string; paused: string; playing: string };
  demoNote?: string;
  setup: DemoCopy;
  management: DemoCopy;
  stats: DemoCopy;
  search: {
    title: string;
    paragraphs: string[];
    index: [string, string];
    match: [string, string];
    inbox: [string, string];
    decisions: [string, string];
    caption: string;
  };
  closing: string;
};

export const landingCopy: Record<Locale, LandingCopy> = {
  en: {
    socialLocale: 'en_US',
    title: 'Rolewatch | AI job search and matching',
    description:
      'Rolewatch checks employer postings and uses AI to assess how they fit your profile. Review your best matches and track applications in one inbox.',
    previewAlt: 'The Rolewatch job inbox and a selected role’s fit assessment',
    requestInvite: 'Request an invite',
    findMatches: 'Start my search',
    analyticsChoice: {
      off: 'Analytics off for this browser.',
      on: 'Analytics on for this browser.',
    },
    inviteNote: 'Invite-only during the pilot.',
    hero: 'Spend less time looking for jobs.',
    intro:
      'Rolewatch finds openings on employer boards and careers sites, then checks them against your experience and preferences. See why a job fits and decide whether to apply, all in one inbox.',
    orbit: { pause: 'Pause background animation', resume: 'Resume background animation' },
    playback: {
      blocked: 'Play walkthrough',
      paused: 'Resume walkthrough',
      playing: 'Pause walkthrough',
    },
    setup: {
      title: 'From résumé to first matches',
      steps: [
        ['Import your résumé', 'Review the profile Rolewatch drafts.'],
        [
          'Set your preferences',
          'Choose your target roles, where you live, and how you want to work.',
        ],
        ['Save your preferences', 'Your first matches appear in your inbox.'],
      ],
      label: 'Rolewatch setup and first search recording',
      posterAlt: 'The Rolewatch résumé import screen',
      videoLabel:
        'Résumé autofill, suggested roles, and remote work preferences. Saving preferences starts matching and brings customer success and support roles into the inbox.',
    },
    management: {
      title: 'Manage matches and applications',
      steps: [
        ['Review your matches', 'See why a role fits and what to confirm.'],
        ['Apply or skip', 'Mark applications and save optional skip reasons.'],
        ['Track every stage', 'Update the role as the hiring process moves forward.'],
      ],
      label: 'Rolewatch match and application management recording',
      posterAlt:
        'The Rolewatch job inbox with Backend Engineer, DevOps Engineer, and Platform Engineer examples',
      videoLabel:
        'Skipping a DevOps Engineer role with a reason, marking a Backend Engineer role as applied, and updating the application to Recruiter screen',
    },
    stats: {
      title: 'Strengthen your profile for the roles you want',
      steps: [
        [
          'Follow application outcomes',
          'See how many applications reached an interview or offer and where they closed.',
        ],
        [
          'Compare skills by role',
          'See what the jobs you apply to ask for and which skills your profile shows.',
        ],
        [
          'Improve your résumé and skills',
          'Get suggestions for what to document and what to practice, with examples from job postings.',
        ],
      ],
      label: 'Rolewatch Stats & Trends recording',
      posterAlt:
        'Application flow chart showing the recorded stages and outcomes of 24 example applications',
      videoLabel:
        'Application outcomes and daily application counts, a comparison of Data Analyst and Analytics Engineer postings, and tips for building and documenting dbt and dimensional modeling skills',
    },
    search: {
      title: 'How openings reach your inbox',
      paragraphs: [
        'Rolewatch looks for employer boards and careers sites to add to a shared index of openings. It also reads public employment feeds.',
        'When you save new search preferences, Rolewatch checks the boards you watch and matches indexed openings to the work you want. For active accounts, it checks again after each of the shared index’s two daily board refreshes.',
        'Each match shows evidence from the posting. If a remote role leaves the hiring country unclear or omits pay, you can still review it and see what to ask the employer.',
      ],
      index: ['Shared job index', 'Openings from employers and public feeds'],
      match: ['Match to your profile', 'Target work, experience, and preferences'],
      inbox: ['Your inbox', 'Reasons for the match and details to confirm'],
      decisions: ['Apply or skip', 'Track applications and save skip reasons'],
      caption: 'When matches refresh, your applications and skipped roles stay where you put them.',
    },
    closing: 'Ready to find your next role?',
  },
  'pt-BR': {
    socialLocale: 'pt_BR',
    title: 'Rolewatch | Vagas no Brasil e remotas para empresas de fora',
    description:
      'O Rolewatch usa IA para encontrar vagas no Brasil e remotas em empresas de fora que contratam quem mora aqui. Veja quais combinam com você e acompanhe suas candidaturas.',
    previewAlt: 'Lista de vagas do Rolewatch e análise de compatibilidade de uma vaga',
    requestInvite: 'Pedir um convite',
    findMatches: 'Começar minha busca',
    analyticsChoice: {
      off: 'Análises desativadas neste navegador.',
      on: 'Análises ativadas neste navegador.',
    },
    inviteNote: 'Acesso por convite durante o piloto.',
    hero: 'Encontre as vagas certas, aqui ou lá fora.',
    intro:
      'O Rolewatch reúne vagas publicadas pelas empresas e compara os requisitos com a sua experiência e preferências. Veja quais combinam com você e o que o anúncio diz sobre trabalhar do Brasil.',
    orbit: { pause: 'Pausar animação de fundo', resume: 'Retomar animação de fundo' },
    playback: {
      blocked: 'Reproduzir demonstração',
      paused: 'Retomar demonstração',
      playing: 'Pausar demonstração',
    },
    demoNote: 'Demonstração da interface em inglês.',
    setup: {
      title: 'Do currículo às primeiras vagas',
      steps: [
        ['Importe seu currículo', 'Revise o perfil que o Rolewatch preenche para você.'],
        [
          'Defina suas preferências',
          'Indique quais cargos você procura, onde mora e como quer trabalhar.',
        ],
        ['Salve suas preferências', 'As primeiras vagas aparecem no seu painel.'],
      ],
      label: 'Demonstração da configuração e da primeira busca no Rolewatch',
      posterAlt: 'Tela de importação de currículo no Rolewatch',
      videoLabel:
        'Preenchimento do perfil a partir do currículo, sugestões de cargos e preferências de trabalho remoto. Ao salvar as preferências, o Rolewatch começa a comparar as vagas com seu perfil e mostra no painel exemplos de sucesso do cliente e atendimento.',
    },
    management: {
      title: 'Organize suas vagas e candidaturas',
      steps: [
        [
          'Revise as vagas encontradas',
          'Veja por que cada vaga combina com você e o que ainda precisa confirmar.',
        ],
        [
          'Candidate-se ou pule a vaga',
          'Registre suas candidaturas e, se quiser, informe por que pulou uma vaga.',
        ],
        ['Acompanhe cada etapa', 'Atualize suas candidaturas conforme o processo seletivo avança.'],
      ],
      label: 'Demonstração da organização de vagas e candidaturas no Rolewatch',
      posterAlt:
        'Lista de vagas do Rolewatch com exemplos de engenharia de backend, DevOps e plataforma',
      videoLabel:
        'Como pular uma vaga de DevOps e registrar o motivo, marcar uma vaga de backend como candidatura enviada e atualizar a etapa para triagem com recrutamento',
    },
    stats: {
      title: 'Prepare seu perfil para as vagas que você quer',
      steps: [
        [
          'Acompanhe os resultados',
          'Veja quantas candidaturas chegaram a uma entrevista ou proposta e em que etapa terminaram.',
        ],
        [
          'Compare as competências por cargo',
          'Veja o que as vagas pedem e quais dessas competências aparecem no seu perfil.',
        ],
        [
          'Melhore seu currículo e suas competências',
          'Receba sugestões do que incluir no currículo e do que praticar, com exemplos de anúncios de vagas.',
        ],
      ],
      label: 'Demonstração das estatísticas e tendências no Rolewatch',
      posterAlt: 'Gráfico com as etapas e os resultados de 24 candidaturas de exemplo',
      videoLabel:
        'Resultados e contagens diárias de candidaturas, comparação entre vagas de análise e engenharia de dados analíticos e sugestões para desenvolver e demonstrar conhecimentos de dbt e modelagem dimensional',
    },
    search: {
      title: 'Como as vagas chegam ao seu painel',
      paragraphs: [
        'O Rolewatch procura páginas de carreiras e plataformas onde as empresas anunciam vagas. Essas fontes e os serviços públicos de emprego alimentam uma base de vagas compartilhada.',
        'Quando você salva novas preferências, o Rolewatch consulta as páginas de vagas que você acompanha e compara as vagas da base com o trabalho que você procura. Para contas ativas, o Rolewatch compara as vagas novamente após cada uma das duas atualizações diárias das plataformas na base compartilhada.',
        'Cada vaga vem com trechos do anúncio que explicam por que ela combina com você. Se uma vaga remota não especifica de quais países aceita candidaturas ou não informa o salário, você ainda pode avaliá-la e ver o que perguntar à empresa.',
      ],
      index: ['Base de vagas', 'Anúncios de empresas e serviços públicos de emprego'],
      match: ['Análise de perfil', 'O que você procura, sua experiência e suas preferências'],
      inbox: ['Seu painel', 'Por que a vaga combina com você e o que confirmar'],
      decisions: [
        'Candidate-se ou pule',
        'Acompanhe candidaturas e registre por que pulou uma vaga',
      ],
      caption: 'Suas candidaturas e as vagas que você pulou ficam salvas a cada atualização.',
    },
    closing: 'Encontre sua próxima vaga',
  },
  es: {
    socialLocale: 'es_ES',
    title: 'Rolewatch | Búsqueda de empleo con IA',
    description:
      'Rolewatch busca vacantes con IA más allá de los portales de empleo. Revisa las ofertas que encajan con tu perfil y sigue tus postulaciones en un solo lugar.',
    previewAlt: 'Bandeja de vacantes de Rolewatch y análisis de compatibilidad de una oferta',
    requestInvite: 'Solicitar una invitación',
    findMatches: 'Empezar mi búsqueda',
    analyticsChoice: {
      off: 'Analíticas desactivadas en este navegador.',
      on: 'Analíticas activadas en este navegador.',
    },
    inviteNote: 'Acceso por invitación durante la fase piloto.',
    hero: 'Dedica menos tiempo a buscar empleo.',
    intro:
      'Rolewatch reúne vacantes publicadas por las empresas y compara sus requisitos con tu experiencia y tus preferencias. En tu bandeja puedes ver por qué encaja cada oferta y decidir a cuáles postularte.',
    orbit: { pause: 'Pausar la animación de fondo', resume: 'Reanudar la animación de fondo' },
    playback: {
      blocked: 'Reproducir la demostración',
      paused: 'Reanudar la demostración',
      playing: 'Pausar la demostración',
    },
    demoNote: 'Demostración de la interfaz en inglés.',
    setup: {
      title: 'Del currículum a tus primeras vacantes',
      steps: [
        ['Importa tu currículum', 'Revisa el perfil que Rolewatch prepara para ti.'],
        [
          'Define tus preferencias',
          'Indica qué puestos buscas, dónde vives y cómo quieres trabajar.',
        ],
        ['Guarda tus preferencias', 'Las primeras vacantes aparecen en tu bandeja de entrada.'],
      ],
      label: 'Demostración de la configuración y la primera búsqueda en Rolewatch',
      posterAlt: 'Pantalla para importar el currículum en Rolewatch',
      videoLabel:
        'Creación del perfil a partir del currículum, sugerencias de puestos y preferencias de trabajo remoto. Al guardar las preferencias, Rolewatch empieza a buscar coincidencias y muestra en la bandeja vacantes de éxito y atención al cliente.',
    },
    management: {
      title: 'Organiza tus vacantes y postulaciones',
      steps: [
        [
          'Revisa las vacantes',
          'Descubre por qué encajan con tu perfil y qué falta por confirmar.',
        ],
        [
          'Postúlate o descarta la vacante',
          'Registra tu postulación o guarda el motivo por el que descartaste una vacante.',
        ],
        [
          'Sigue cada etapa',
          'Actualiza tus postulaciones conforme avanza el proceso de selección.',
        ],
      ],
      label: 'Demostración de la gestión de vacantes y postulaciones en Rolewatch',
      posterAlt:
        'Bandeja de vacantes de Rolewatch con ejemplos de ingeniería backend, DevOps y plataformas',
      videoLabel:
        'Cómo descartar una vacante de DevOps y anotar el motivo, registrar una postulación a un puesto de backend y actualizar la etapa a entrevista inicial con el equipo de selección',
    },
    stats: {
      title: 'Prepara tu perfil para los puestos que quieres',
      steps: [
        [
          'Revisa los resultados',
          'Mira cuántas postulaciones llegaron a una entrevista o una oferta y en qué etapa terminaron.',
        ],
        [
          'Compara las habilidades por puesto',
          'Consulta qué piden las vacantes y cuáles de esas habilidades figuran en tu perfil.',
        ],
        [
          'Mejora tu currículum y tus habilidades',
          'Recibe sugerencias sobre qué incluir en tu currículum y qué practicar, con ejemplos de ofertas reales.',
        ],
      ],
      label: 'Demostración de estadísticas y tendencias en Rolewatch',
      posterAlt: 'Gráfico con las etapas y los resultados de 24 postulaciones de ejemplo',
      videoLabel:
        'Resultados y recuentos diarios de postulaciones, comparación de vacantes de análisis e ingeniería de datos analíticos y sugerencias para desarrollar y demostrar conocimientos de dbt y modelado dimensional',
    },
    search: {
      title: 'Cómo llegan las vacantes a tu bandeja',
      paragraphs: [
        'Rolewatch busca páginas de empleo y plataformas donde las empresas publican vacantes. Estas fuentes y los servicios públicos de empleo alimentan un índice compartido de ofertas.',
        'Cuando guardas nuevas preferencias, Rolewatch revisa las páginas de empleo que sigues y compara las ofertas del índice con el trabajo que buscas. Para las cuentas activas, repite la comparación después de cada una de las dos actualizaciones diarias de las plataformas en el índice compartido.',
        'Cada oferta incluye detalles del anuncio que explican por qué encaja con tu perfil. Si una vacante remota no indica desde qué países se puede trabajar o cuánto paga, puedes revisarla y ver qué conviene preguntar a la empresa.',
      ],
      index: ['Índice de vacantes', 'Ofertas de empresas y servicios públicos de empleo'],
      match: [
        'Comparación con tu perfil',
        'El trabajo que buscas, tu experiencia y tus preferencias',
      ],
      inbox: ['Tu bandeja', 'Por qué encaja la oferta y qué falta por confirmar'],
      decisions: [
        'Postúlate o descarta',
        'Sigue tus postulaciones y guarda el motivo de un descarte',
      ],
      caption:
        'Tus postulaciones y las ofertas que descartaste se conservan con cada actualización.',
    },
    closing: '¿Listo para encontrar tu próximo puesto?',
  },
};
