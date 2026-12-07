import type { LandingLocale } from '../../lib/public-site';

type DemoCopy = {
  title: string;
  steps: [heading: string, detail: string][];
  label: string;
  posterAlt: string;
  videoLabel: string;
};

type LandingCopy = {
  languageName: string;
  languageMenu: string;
  socialLocale: string;
  title: string;
  description: string;
  previewAlt: string;
  skipLink: string;
  account: string;
  workspace: string;
  signIn: string;
  signUp: string;
  requestInvite: string;
  findMatches: string;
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
    diagramLabel: string;
    brief: [string, string];
    adaptive: string;
    process: string[];
    inbox: [string, string];
    decisions: [string, string];
    feedback: string;
  };
  closing: string;
};

export const landingCopy: Record<LandingLocale, LandingCopy> = {
  en: {
    languageName: 'English',
    languageMenu: 'Language',
    socialLocale: 'en_US',
    title: 'Rolewatch | AI job search and matching',
    description:
      'Rolewatch’s AI searches beyond job boards and screens openings for fit. Review your best matches and track applications in one inbox.',
    previewAlt: 'The Rolewatch job inbox and a selected role’s fit assessment',
    skipLink: 'Skip to content',
    account: 'Account',
    workspace: 'Open workspace',
    signIn: 'Sign in',
    signUp: 'Sign up',
    requestInvite: 'Request an invite',
    findMatches: 'Start my search',
    inviteNote: 'Invite-only during the pilot.',
    hero: 'Spend less time looking for jobs.',
    intro:
      'Rolewatch’s AI searches the web for you, well beyond job boards. It filters listings based on your profile and brings them into one inbox, so you can decide which ones are worth applying to.',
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
        ['Run your first search', 'See the results in your inbox.'],
      ],
      label: 'Rolewatch setup and first search recording',
      posterAlt: 'The Rolewatch résumé import screen',
      videoLabel:
        'PDF résumé autofill, suggested search targets, country of residence, remote work preferences, and matches in customer success and customer support',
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
      title: 'A deep search built around you',
      paragraphs: [
        'Rolewatch starts with your résumé and search brief, then uses multi-step deep research to find the work you want.',
        'It checks all known hiring platforms and follows hidden leads to company career pages. It searches by keyword and meaning, so it finds good matches under titles you’d never think to type.',
        'Rolewatch verifies openings at the source, then uses AI to screen and rank them against your preferences. The best matches rise to the top of your inbox.',
      ],
      diagramLabel:
        'Your résumé and search brief guide adaptive search. Verified matches go to your inbox, where you can decide which roles to pursue and track your applications. Recent applications and skip reasons help guide future searches.',
      brief: ['Your résumé and search brief', 'Experience, location, pay'],
      adaptive: 'Adaptive search',
      process: ['Expand queries', 'Follow leads', 'Verify'],
      inbox: ['Verified matches', 'Screened and ranked by AI'],
      decisions: ['Apply or skip', 'Pick roles and track applications'],
      feedback: 'Recent decisions help guide future searches',
    },
    closing: 'Ready to find your next role?',
  },
  'pt-BR': {
    languageName: 'Português',
    languageMenu: 'Idioma',
    socialLocale: 'pt_BR',
    title: 'Rolewatch | Vagas remotas de tecnologia que aceitam o Brasil',
    description:
      'O Rolewatch usa IA para encontrar vagas remotas de tecnologia em empresas de outros países que aceitam candidatos no Brasil. Veja quais combinam com seu perfil e acompanhe suas candidaturas em um só lugar.',
    previewAlt: 'Lista de vagas do Rolewatch e análise de compatibilidade de uma vaga',
    skipLink: 'Ir para o conteúdo',
    account: 'Conta',
    workspace: 'Ver minhas vagas',
    signIn: 'Entrar',
    signUp: 'Criar conta',
    requestInvite: 'Pedir um convite',
    findMatches: 'Começar minha busca',
    inviteNote: 'Acesso por convite durante o piloto.',
    hero: 'Encontre vagas remotas de tecnologia que aceitam candidatos no Brasil.',
    intro:
      'A IA do Rolewatch procura vagas de desenvolvimento, dados e outras áreas de tecnologia em empresas do mundo todo, muito além dos sites de emprego. Ela confere no anúncio de onde a empresa aceita contratar, filtra as vagas pelo seu perfil e reúne os resultados numa única caixa de entrada, pra você decidir onde vale a pena se candidatar.',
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
        ['Faça sua primeira busca', 'Veja as vagas encontradas no seu painel.'],
      ],
      label: 'Demonstração da configuração e da primeira busca no Rolewatch',
      posterAlt: 'Tela de importação de currículo no Rolewatch',
      videoLabel:
        'Preenchimento do perfil a partir de um currículo em PDF, sugestões de cargos, país de residência, preferências de trabalho remoto e vagas de sucesso do cliente e atendimento',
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
      title: 'Uma busca aprofundada, feita para você',
      paragraphs: [
        'O Rolewatch parte do seu currículo e dos seus critérios para buscar, em várias etapas, o tipo de trabalho que você procura. Por exemplo: uma vaga sênior de engenharia de dados, 100% remota, em uma empresa de fora que contrate quem mora no Brasil.',
        'Ele consulta plataformas de recrutamento e segue pistas até as páginas de carreira das empresas. A busca considera tanto as palavras-chave quanto o significado delas e encontra vagas como “Data Engineer, Remote (LATAM)” ou “Analytics Engineer, Remote (Worldwide)”, com títulos que talvez você nem pensasse em pesquisar.',
        'O Rolewatch confirma as vagas na fonte e usa IA para avaliar e ordenar os resultados de acordo com suas preferências. As vagas mais compatíveis aparecem no topo da lista. Quando o anúncio não deixa claro se a empresa contrata no Brasil, a vaga continua na lista, marcada para você conferir.',
      ],
      diagramLabel:
        'Seu currículo e seus critérios orientam a busca adaptativa. As vagas verificadas aparecem no seu painel, onde você decide a quais se candidatar e acompanha suas candidaturas. As candidaturas recentes e os motivos para pular vagas ajudam a orientar as próximas buscas.',
      brief: ['Seu currículo e seus critérios', 'Experiência, trabalho remoto do Brasil e salário'],
      adaptive: 'Busca adaptativa',
      process: ['Ampliar a busca', 'Seguir pistas', 'Verificar'],
      inbox: ['Vagas verificadas', 'Avaliadas e ordenadas por IA'],
      decisions: ['Vale se candidatar?', 'Escolha vagas e acompanhe candidaturas'],
      feedback: 'Suas decisões ajudam a orientar as próximas buscas',
    },
    closing: 'Vamos encontrar sua próxima vaga?',
  },
  es: {
    languageName: 'Español',
    languageMenu: 'Idioma',
    socialLocale: 'es_ES',
    title: 'Rolewatch | Búsqueda de empleo con IA',
    description:
      'Rolewatch busca vacantes con IA más allá de los portales de empleo. Revisa las ofertas que encajan con tu perfil y sigue tus postulaciones en un solo lugar.',
    previewAlt: 'Bandeja de vacantes de Rolewatch y análisis de compatibilidad de una oferta',
    skipLink: 'Ir al contenido',
    account: 'Cuenta',
    workspace: 'Ver mis vacantes',
    signIn: 'Entrar',
    signUp: 'Crear cuenta',
    requestInvite: 'Solicitar una invitación',
    findMatches: 'Empezar mi búsqueda',
    inviteNote: 'Acceso por invitación durante la fase piloto.',
    hero: 'Dedica menos tiempo a buscar empleo.',
    intro:
      'La IA de Rolewatch busca por ti en internet, mucho más allá de los portales de empleo. Filtra las vacantes según tu perfil y reúne los resultados en una sola bandeja de entrada, para que decidas a cuáles vale la pena postularte.',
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
        ['Haz tu primera búsqueda', 'Consulta las vacantes en tu bandeja de entrada.'],
      ],
      label: 'Demostración de la configuración y la primera búsqueda en Rolewatch',
      posterAlt: 'Pantalla para importar el currículum en Rolewatch',
      videoLabel:
        'Creación de un perfil a partir de un currículum en PDF, sugerencias de puestos, país de residencia, preferencias de trabajo remoto y vacantes de atención al cliente y customer success',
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
      title: 'Una búsqueda a fondo, hecha para ti',
      paragraphs: [
        'Rolewatch parte de tu currículum y de tus criterios para buscar, en varias etapas, el tipo de trabajo que quieres.',
        'Consulta plataformas de contratación y sigue pistas hasta las páginas de empleo de las empresas. Busca por palabras clave y por significado para encontrar vacantes con títulos que quizá ni pensarías en buscar.',
        'Rolewatch confirma las vacantes en la fuente y usa IA para evaluar y ordenar los resultados según tus preferencias. Las ofertas que mejor encajan aparecen primero.',
      ],
      diagramLabel:
        'Tu currículum y tus criterios orientan la búsqueda adaptativa. Las vacantes verificadas aparecen en tu bandeja, donde puedes decidir a cuáles postularte y seguir tus postulaciones. Las postulaciones recientes y los motivos para descartar vacantes ayudan a orientar las próximas búsquedas.',
      brief: ['Tu currículum y tus criterios', 'Experiencia, ubicación y salario'],
      adaptive: 'Búsqueda adaptativa',
      process: ['Ampliar la búsqueda', 'Seguir pistas', 'Verificar'],
      inbox: ['Vacantes verificadas', 'Evaluadas y ordenadas por IA'],
      decisions: ['Postúlate o descarta', 'Elige vacantes y sigue tus postulaciones'],
      feedback: 'Tus decisiones orientan las próximas búsquedas',
    },
    closing: '¿Listo para encontrar tu próximo puesto?',
  },
};
